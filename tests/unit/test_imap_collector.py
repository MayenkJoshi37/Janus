"""Unit tests for universal IMAP collector (UIDVALIDITY reset, BODY.PEEK[], MIME hygiene)."""

from __future__ import annotations

from datetime import UTC, datetime
from email.message import EmailMessage

from janus_wake.collectors.builtin.imap_mail import collect_imap, parse_email_message
from janus_wake.models.delta import CollectorRequest


class _FakeImap:
    def __init__(self, uidvalidity: str, uids: list[int], messages: dict[int, bytes]) -> None:
        self.uidvalidity = uidvalidity
        self.uids = uids
        self.messages = messages
        self.fetch_specs: list[str] = []
        self.search_args: list[tuple[object, ...]] = []
        self.logged_out = False

    def login(self, _user: str, _pw: str) -> tuple[str, list[bytes]]:
        return "OK", [b"logged in"]

    def select(self, _folder: str, readonly: bool = False) -> tuple[str, list[bytes]]:
        assert readonly is True
        return "OK", [f"[UIDVALIDITY {self.uidvalidity}]".encode("ascii")]

    def response(self, code: str) -> tuple[str, list[bytes]]:
        if code == "UIDVALIDITY":
            return code, [self.uidvalidity.encode("ascii")]
        return code, []

    def uid(self, command: str, *args: object) -> tuple[str, list[object]]:
        if command == "SEARCH":
            self.search_args.append(args)
            return "OK", [" ".join(str(u) for u in self.uids).encode("ascii")]
        if command == "FETCH":
            uid_num = int(str(args[0]))
            spec = str(args[1])
            self.fetch_specs.append(spec)
            return "OK", [(b"1 (BODY[] {10})", self.messages[uid_num])]
        raise AssertionError(f"Unexpected IMAP command: {command}")

    def logout(self) -> tuple[str, list[bytes]]:
        self.logged_out = True
        return "BYE", [b"bye"]


def _build_html_mail() -> bytes:
    msg = EmailMessage()
    msg["Subject"] = "Weekly Update"
    msg["From"] = "newsletter@example.com"
    msg["Message-ID"] = "<news-1@example.com>"
    msg["Auto-Submitted"] = "auto-generated"
    msg["Precedence"] = "bulk"
    msg.set_content(
        "<html><head><style>body{color:red}</style></head>"
        "<body><script>alert(1)</script><p>Hello <b>Janus</b>!</p></body></html>",
        subtype="html",
    )
    msg.add_attachment(b"PDFDATA1234", maintype="application", subtype="pdf", filename="report.pdf")
    return msg.as_bytes()


def test_parse_email_strips_html_scripts_records_attachment_meta_and_flags_bulk() -> None:
    raw = _build_html_mail()
    item = parse_email_message(
        raw,
        folder="INBOX",
        uid=10,
        fallback_now=datetime(2026, 12, 26, 12, 0, tzinfo=UTC),
    )
    assert item.kind == "email_bulk"
    assert "bulk" in item.tags
    assert item.priority_hint == 1
    assert "alert(1)" not in item.summary
    assert "color:red" not in item.summary
    assert "Hello Janus!" in item.summary
    assert "report.pdf" in item.summary
    assert "PDFDATA1234" not in item.summary
    assert item.metadata["attachments"][0]["filename"] == "report.pdf"
    assert item.metadata["attachments"][0]["size_bytes"] == len(b"PDFDATA1234")


def test_collect_imap_uses_body_peek_and_handles_uidvalidity_reset() -> None:
    now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    mail = _build_html_mail()
    fake = _FakeImap(uidvalidity="100", uids=[10, 11], messages={10: mail, 11: mail})

    req1 = CollectorRequest(
        collector_id="imap",
        config={"host": "imap.example.com", "username": "me@example.com", "reset_lookback_days": 7},
        now=now,
    )
    resp1 = collect_imap(
        req1,
        env_overrides={"IMAP_PASSWORD": "app-password-secret"},
        imap_factory=lambda _h, _p, _t: fake,
    )
    assert resp1.health == "ok"
    assert fake.logged_out is True
    assert all("BODY.PEEK[]" in spec for spec in fake.fetch_specs)
    # First sync used bounded SINCE window, not ALL.
    assert "SINCE" in fake.search_args[0]
    assert resp1.next_cursor is not None
    assert resp1.next_cursor["folders"]["INBOX"] == {"uidvalidity": "100", "last_uid": 11}

    # Run 2 with same UIDVALIDITY uses incremental UID range and skips already-seen UIDs.
    fake2 = _FakeImap(uidvalidity="100", uids=[11], messages={11: mail})
    req2 = req1.model_copy(update={"cursor": resp1.next_cursor})
    resp2 = collect_imap(
        req2,
        env_overrides={"IMAP_PASSWORD": "app-password-secret"},
        imap_factory=lambda _h, _p, _t: fake2,
    )
    assert resp2.health == "ok"
    assert resp2.items == []
    assert "UID" in fake2.search_args[0]

    # Run 3 with changed UIDVALIDITY falls back to bounded SINCE window (never full dump).
    fake3 = _FakeImap(uidvalidity="200", uids=[1], messages={1: mail})
    resp3 = collect_imap(
        req2,
        env_overrides={"IMAP_PASSWORD": "app-password-secret"},
        imap_factory=lambda _h, _p, _t: fake3,
    )
    assert resp3.health == "ok"
    assert "SINCE" in fake3.search_args[0]
    assert resp3.next_cursor is not None
    assert resp3.next_cursor["folders"]["INBOX"] == {"uidvalidity": "200", "last_uid": 1}
