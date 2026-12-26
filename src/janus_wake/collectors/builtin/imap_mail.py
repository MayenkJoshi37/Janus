"""Universal read-only IMAP collector (UIDVALIDITY, BODY.PEEK[], MIME hygiene).

Note: Gmail and iCloud work with App Passwords. Microsoft Outlook/365 disabled
Basic Auth IMAP for consumer and most org accounts (requires OAuth2).
"""

from __future__ import annotations

import contextlib
import email
import email.header
import email.policy
import email.utils
import hashlib
import imaplib
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from typing import Any

from janus_wake.core.paths import normalize_text
from janus_wake.core.secrets import redact
from janus_wake.models.delta import CollectorRequest, CollectorResponse, DeltaItem

_WHITESPACE_RE = re.compile(r"\s+")
_MAX_BODY_CHARS = 2500

ImapFactory = Callable[[str, int, int], Any]


_BLOCK_TAGS = frozenset(
    {"p", "div", "br", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6"}
)


class _TextExtractor(HTMLParser):
    """Minimal stdlib HTML-to-text stripper that drops script/style blocks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        low = tag.lower()
        if low in {"script", "style", "head"}:
            self._skip_depth += 1
        elif low in _BLOCK_TAGS and self._skip_depth == 0:
            self._chunks.append(" ")

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        if low in {"script", "style", "head"} and self._skip_depth > 0:
            self._skip_depth -= 1
        elif low in _BLOCK_TAGS and self._skip_depth == 0:
            self._chunks.append(" ")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self._chunks.append(data)

    def get_text(self) -> str:
        return _WHITESPACE_RE.sub(" ", "".join(self._chunks)).strip()


def html_to_plain_text(html: str, *, max_chars: int = _MAX_BODY_CHARS) -> str:
    parser = _TextExtractor()
    parser.feed(html[:200_000])
    parser.close()
    return parser.get_text()[:max_chars]


def _decode_header(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(email.header.make_header(email.header.decode_header(value))).strip()
    except (ValueError, LookupError):
        return value.strip()


def _parse_uidvalidity(select_data: list[Any], conn: Any) -> str | None:
    resp_val = conn.response("UIDVALIDITY")
    if isinstance(resp_val, tuple) and len(resp_val) == 2 and resp_val[1]:
        first = resp_val[1][0]
        if isinstance(first, bytes):
            return first.decode("ascii", errors="ignore").strip()
        if isinstance(first, str):
            return first.strip()
    for entry in select_data or []:
        if isinstance(entry, bytes):
            match = re.search(rb"UIDVALIDITY\s+(\d+)", entry)
            if match:
                return match.group(1).decode("ascii")
    return None


def _is_bulk_mail(msg: email.message.Message) -> bool:
    auto_submitted = (msg.get("Auto-Submitted") or "").strip().lower()
    if auto_submitted and auto_submitted != "no":
        return True
    precedence = (msg.get("Precedence") or "").strip().lower()
    if precedence in {"bulk", "list", "junk", "auto_reply"}:
        return True
    return bool(msg.get("List-Unsubscribe") or msg.get("List-Id"))


def parse_email_message(
    raw_bytes: bytes,
    *,
    folder: str,
    uid: int,
    fallback_now: datetime,
    project: str | None = None,
) -> DeltaItem:
    """Convert raw RFC822 bytes into a bounded, attachment-free ``DeltaItem``."""
    msg = email.message_from_bytes(raw_bytes, policy=email.policy.default)
    subject = _decode_header(msg.get("Subject")) or "(no subject)"
    sender = _decode_header(msg.get("From"))
    message_id = (msg.get("Message-ID") or "").strip()

    parsed_date = fallback_now
    raw_date = msg.get("Date")
    if raw_date:
        try:
            dt = email.utils.parsedate_to_datetime(str(raw_date))
            parsed_date = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
        except (TypeError, ValueError):
            pass

    plain_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[dict[str, Any]] = []

    for part in msg.walk():
        if part.is_multipart():
            continue
        disp = (part.get_content_disposition() or "").lower()
        filename = part.get_filename()
        ctype = (part.get_content_type() or "").lower()

        if disp == "attachment" or filename:
            payload = part.get_payload(decode=True) or b""
            attachments.append(
                {
                    "filename": _decode_header(filename) or "attachment",
                    "content_type": ctype,
                    "size_bytes": len(payload),
                }
            )
            continue

        payload_bytes = part.get_payload(decode=True)
        if not payload_bytes:
            continue
        charset = part.get_content_charset() or "utf-8"
        try:
            decoded = payload_bytes.decode(charset, errors="replace")
        except LookupError:
            decoded = payload_bytes.decode("utf-8", errors="replace")

        if ctype == "text/plain":
            plain_parts.append(normalize_text(decoded))
        elif ctype == "text/html":
            html_parts.append(decoded)

    if plain_parts:
        summary = _WHITESPACE_RE.sub(" ", "\n".join(plain_parts)).strip()[:_MAX_BODY_CHARS]
    elif html_parts:
        summary = html_to_plain_text("\n".join(html_parts), max_chars=_MAX_BODY_CHARS)
    else:
        summary = ""

    if attachments:
        names = ", ".join(a["filename"] for a in attachments[:5])
        suffix = f" [Attachments ({len(attachments)}): {names}]"
        summary = (summary[: _MAX_BODY_CHARS - len(suffix)] + suffix).strip()

    is_bulk = _is_bulk_mail(msg)
    tags = ["email", "bulk"] if is_bulk else ["email"]
    priority = 1 if is_bulk else 3

    stable_key = message_id or f"{folder}:{uid}"
    delta_id = f"mail:{hashlib.sha256(stable_key.encode('utf-8')).hexdigest()[:20]}"

    return DeltaItem(
        id=delta_id,
        op="upsert",
        kind="email_bulk" if is_bulk else "email",
        title=subject[:250],
        summary=summary,
        timestamp=parsed_date,
        author=sender[:200] or None,
        project=project,
        tags=tags,
        priority_hint=priority,
        metadata={
            "folder": folder,
            "uid": uid,
            "attachments": attachments,
            "is_bulk": is_bulk,
        },
    )


def _default_imap_factory(host: str, port: int, timeout: int) -> imaplib.IMAP4_SSL:
    return imaplib.IMAP4_SSL(host, port=port, timeout=timeout)


def _extract_raw_bytes(fetch_data: Any) -> bytes | None:
    if not isinstance(fetch_data, list):
        return None
    for part in fetch_data:
        if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], bytes):
            return part[1]
    return None


def collect_imap(
    request: CollectorRequest,
    *,
    env_overrides: dict[str, str] | None = None,
    timeout_seconds: int = 30,
    imap_factory: ImapFactory = _default_imap_factory,
) -> CollectorResponse:
    """Sync unread/new emails read-only via ``BODY.PEEK[]`` and UIDVALIDITY tracking.

    Config options:
      - ``host`` (required), ``port`` (default 993), ``username`` (required)
      - ``folder`` (default ``"INBOX"`` — avoids Gmail All Mail duplicates)
      - ``reset_lookback_days`` (default 7 — caps flood if UIDVALIDITY resets)
      - ``project`` (optional project tag)
    Credentials via ``secret_env``: ``{"IMAP_PASSWORD": "<keyring-key>"}``.
    """
    host = str(request.config.get("host") or "").strip()
    username = str(request.config.get("username") or "").strip()
    port = int(request.config.get("port", 993))
    folder = str(request.config.get("folder") or "INBOX")
    lookback_days = int(request.config.get("reset_lookback_days", 7))
    project = str(request.config["project"]) if request.config.get("project") else None
    password = (env_overrides or {}).get("IMAP_PASSWORD") or ""

    if not host or not username or not password:
        return CollectorResponse(
            collector_id=request.collector_id,
            emitted_at=request.now,
            health="error",
            next_cursor=None,
            items=[],
            error=(
                "IMAP collector requires options.host, options.username, and "
                "secret_env.IMAP_PASSWORD (stored in keyring or gitignored .env)."
            ),
        )

    cursor = dict(request.cursor)
    folders_raw = cursor.get("folders")
    folders_state: dict[str, dict[str, Any]] = (
        dict(folders_raw) if isinstance(folders_raw, dict) else {}
    )
    prev_state = dict(folders_state.get(folder) or {})
    conn: Any = None
    items: list[DeltaItem] = []

    try:
        conn = imap_factory(host, port, timeout_seconds)
        conn.login(username, password)
        sel_status, sel_data = conn.select(folder, readonly=True)
        if sel_status != "OK":
            raise RuntimeError(f"IMAP SELECT '{folder}' failed: {sel_status}")

        uidvalidity = _parse_uidvalidity(sel_data, conn)
        prev_validity = prev_state.get("uidvalidity")
        prev_uid = int(prev_state.get("last_uid") or 0)

        # If first sync or UIDVALIDITY changed, use a bounded SINCE window instead of full dump.
        if prev_validity is None or (uidvalidity and prev_validity != uidvalidity):
            since_date = (request.now - timedelta(days=max(1, lookback_days))).strftime("%d-%b-%Y")
            search_args = ("SINCE", since_date)
        else:
            search_args = ("UID", f"{prev_uid + 1}:*")

        st, data = conn.uid("SEARCH", None, *search_args)
        if st != "OK":
            raise RuntimeError(f"IMAP UID SEARCH failed: {st}")

        raw_uids = data[0].split() if data and data[0] else []
        uids = sorted(int(u) for u in raw_uids if u.isdigit())
        # Filter out prev_uid (IMAP "N:*" always returns at least the highest UID).
        if prev_validity is not None and (not uidvalidity or prev_validity == uidvalidity):
            uids = [u for u in uids if u > prev_uid]

        max_seen_uid = prev_uid if (uidvalidity == prev_validity) else 0
        for uid in uids[: request.max_items]:
            fst, fdata = conn.uid("FETCH", str(uid), "(BODY.PEEK[])")
            if fst != "OK":
                continue
            raw_bytes = _extract_raw_bytes(fdata)
            if not raw_bytes:
                continue
            items.append(
                parse_email_message(
                    raw_bytes,
                    folder=folder,
                    uid=uid,
                    fallback_now=request.now,
                    project=project,
                )
            )
            if uid > max_seen_uid:
                max_seen_uid = uid

        folders_state[folder] = {
            "uidvalidity": uidvalidity,
            "last_uid": max_seen_uid,
        }
        cursor["folders"] = folders_state

        return CollectorResponse(
            collector_id=request.collector_id,
            emitted_at=request.now,
            health="ok",
            next_cursor=cursor,
            items=items,
        )
    except Exception as exc:
        return CollectorResponse(
            collector_id=request.collector_id,
            emitted_at=request.now,
            health="error",
            next_cursor=None,
            items=[],
            error=redact(f"IMAP sync failed: {exc}", [password]),
        )
    finally:
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.logout()
