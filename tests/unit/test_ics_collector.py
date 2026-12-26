"""Unit tests for the .ics calendar collector (RRULE, EXDATE, DST, ETag, secret redaction)."""

from __future__ import annotations

from datetime import UTC, datetime

from janus_wake.collectors.builtin.ics import HttpFetchResult, collect_ics, expand_ics_events
from janus_wake.models.delta import CollectorRequest

_SAMPLE_ICS = b"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Janus Test//EN
BEGIN:VEVENT
UID:standup-1
DTSTAMP:20261226T000000Z
DTSTART;TZID=Europe/Berlin:20260328T090000
DTEND;TZID=Europe/Berlin:20260328T093000
RRULE:FREQ=DAILY;COUNT=4
EXDATE;TZID=Europe/Berlin:20260330T090000
SUMMARY:Morning Standup
LOCATION:Meet
END:VEVENT
END:VCALENDAR
"""


def test_ics_rrule_exdate_and_dst_transition_europe_berlin() -> None:
    # Europe/Berlin springs forward from CET (+01:00) to CEST (+02:00) on 2026-03-29!
    # 09:00 local = 08:00 UTC on Mar 28, then 07:00 UTC on Mar 29 & Mar 31 (Mar 30 excluded).
    events = expand_ics_events(
        _SAMPLE_ICS,
        feed_label="work",
        window_start=datetime(2026, 3, 27, 0, 0, tzinfo=UTC),
        window_end=datetime(2026, 4, 2, 0, 0, tzinfo=UTC),
        project="Janus",
    )
    assert len(events) == 3
    utc_starts = [(e.timestamp.month, e.timestamp.day, e.timestamp.hour) for e in events]
    assert utc_starts == [(3, 28, 8), (3, 29, 7), (3, 31, 7)]
    assert all(e.project == "Janus" for e in events)


def test_ics_collector_uses_etag_304_and_redacts_secret_url() -> None:
    secret_url = "https://cal.example.com/private-secret-token-999/basic.ics"
    now = datetime(2026, 3, 27, 12, 0, tzinfo=UTC)

    def fetch_ok(url: str, headers: dict[str, str], _timeout: int) -> HttpFetchResult:
        assert url == secret_url
        assert headers == {}
        return HttpFetchResult(200, {"etag": '"e1"'}, _SAMPLE_ICS)

    req1 = CollectorRequest(collector_id="ics", config={"lookahead_days": 7}, now=now)
    resp1 = collect_ics(req1, env_overrides={"PERSONAL": secret_url}, fetcher=fetch_ok)
    assert resp1.health == "ok"
    assert len(resp1.items) == 3
    assert resp1.next_cursor is not None
    assert resp1.next_cursor["feeds"]["PERSONAL"]["etag"] == '"e1"'
    # Secret feed URL must never leak into emitted delta payload!
    assert secret_url not in resp1.model_dump_json()

    # Run 2: 304 Not Modified -> 0 items.
    def fetch_304(_url: str, headers: dict[str, str], _timeout: int) -> HttpFetchResult:
        assert headers.get("If-None-Match") == '"e1"'
        return HttpFetchResult(304, {"etag": '"e1"'}, b"")

    req2 = req1.model_copy(update={"cursor": resp1.next_cursor})
    resp2 = collect_ics(req2, env_overrides={"PERSONAL": secret_url}, fetcher=fetch_304)
    assert resp2.health == "ok"
    assert resp2.items == []

    # Error redacts private URL.
    def fetch_err(_url: str, _headers: dict[str, str], _timeout: int) -> HttpFetchResult:
        return HttpFetchResult(0, {}, b"", error=f"failed fetching {secret_url}")

    resp_err = collect_ics(req1, env_overrides={"PERSONAL": secret_url}, fetcher=fetch_err)
    assert resp_err.health == "error"
    assert secret_url not in (resp_err.error or "")
    assert "***REDACTED***" in (resp_err.error or "")
