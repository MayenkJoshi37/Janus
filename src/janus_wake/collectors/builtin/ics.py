"""Read-only private .ics calendar collector with ETag caching and RRULE/DST expansion."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import httpx
import recurring_ical_events
from icalendar import Calendar

from janus_wake.core.secrets import redact
from janus_wake.models.delta import CollectorRequest, CollectorResponse, DeltaItem


@dataclass(frozen=True)
class HttpFetchResult:
    status_code: int
    headers: dict[str, str]
    body: bytes
    error: str | None = None


IcsFetcher = Callable[[str, dict[str, str], int], HttpFetchResult]


def default_ics_fetcher(url: str, headers: dict[str, str], timeout_seconds: int) -> HttpFetchResult:
    try:
        with httpx.Client(timeout=timeout_seconds, follow_redirects=True) as client:
            resp = client.get(url, headers=headers)
            lower_headers = {k.lower(): v for k, v in resp.headers.items()}
            if resp.status_code == 304:
                return HttpFetchResult(status_code=304, headers=lower_headers, body=b"")
            resp.raise_for_status()
            return HttpFetchResult(
                status_code=resp.status_code,
                headers=lower_headers,
                body=resp.content,
            )
    except httpx.HTTPError as exc:
        return HttpFetchResult(status_code=0, headers={}, body=b"", error=str(exc))


def _coerce_utc(value: date | datetime) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
    return datetime(value.year, value.month, value.day, tzinfo=UTC)


def expand_ics_events(
    raw_ics: bytes,
    *,
    feed_label: str,
    window_start: datetime,
    window_end: datetime,
    project: str | None = None,
) -> list[DeltaItem]:
    """Parse an .ics payload and expand recurring events accurately inside ``[start, end]``."""
    calendar = Calendar.from_ical(raw_ics)
    occurrences = recurring_ical_events.of(calendar).between(window_start, window_end)
    items: list[DeltaItem] = []

    for component in occurrences:
        summary_text = str(component.get("SUMMARY") or "Untitled event").strip()
        uid = str(component.get("UID") or hashlib.sha256(summary_text.encode("utf-8")).hexdigest())
        dtstart_prop = component.get("DTSTART")
        if dtstart_prop is None:
            continue
        start_val = dtstart_prop.dt
        start_utc = _coerce_utc(start_val)
        is_all_day = not isinstance(start_val, datetime)

        dtend_prop = component.get("DTEND")
        end_utc = _coerce_utc(dtend_prop.dt) if dtend_prop is not None else None
        location = str(component.get("LOCATION") or "").strip()
        description = str(component.get("DESCRIPTION") or "").strip()[:500]
        url_prop = str(component.get("URL") or "").strip() or None

        # Occurrence-scoped ID so each recurring meeting instance gets its own stable identity.
        occ_stamp = start_utc.strftime("%Y%m%dT%H%MZ")
        raw_id = f"ics:{feed_label}:{uid}:{occ_stamp}"
        safe_id = f"ics:{hashlib.sha256(raw_id.encode('utf-8')).hexdigest()[:20]}"

        when_str = (
            start_utc.strftime("%Y-%m-%d (all day)")
            if is_all_day
            else start_utc.strftime("%Y-%m-%d %H:%M UTC")
        )
        detail_parts = [f"When: {when_str}"]
        if end_utc and not is_all_day:
            detail_parts.append(f"Ends: {end_utc.strftime('%Y-%m-%d %H:%M UTC')}")
        if location:
            detail_parts.append(f"Location: {location}")
        if description:
            detail_parts.append(description)

        items.append(
            DeltaItem(
                id=safe_id,
                op="upsert",
                kind="ics_event",
                title=summary_text[:200],
                summary=" | ".join(detail_parts)[:4000],
                timestamp=start_utc,
                url=url_prop,
                project=project,
                tags=["calendar", "ics", feed_label],
                priority_hint=3,
                metadata={
                    "feed": feed_label,
                    "start": start_utc.isoformat(),
                    "end": end_utc.isoformat() if end_utc else None,
                    "all_day": is_all_day,
                    "location": location,
                },
            )
        )

    items.sort(key=lambda d: (d.timestamp, d.id))
    return items


def collect_ics(
    request: CollectorRequest,
    *,
    env_overrides: dict[str, str] | None = None,
    timeout_seconds: int = 30,
    fetcher: IcsFetcher = default_ics_fetcher,
) -> CollectorResponse:
    """Fetch private .ics feed URLs provided exclusively via ``secret_env`` bindings.

    Expected config in ``janus.yaml``:
      - ``collectors.ics.secret_env``: e.g. ``{"CAL_PERSONAL": "CAL_PERSONAL_ICS_URL"}``
      - ``collectors.ics.options.lookahead_days``: int (default 14)
      - ``collectors.ics.options.project``: optional project tag
    """
    feeds = dict(env_overrides or {})
    if not feeds:
        return CollectorResponse(
            collector_id=request.collector_id,
            emitted_at=request.now,
            health="ok",
            next_cursor=request.cursor,
            items=[],
        )

    secret_values = list(feeds.values())
    lookahead_days = int(request.config.get("lookahead_days", 14))
    project = str(request.config["project"]) if request.config.get("project") else None

    window_start = request.now - timedelta(days=1)
    window_end = request.now + timedelta(days=max(1, lookahead_days))

    cursor = dict(request.cursor)
    feed_state_raw = cursor.get("feeds")
    feed_state: dict[str, dict[str, str]] = (
        dict(feed_state_raw) if isinstance(feed_state_raw, dict) else {}
    )

    items: list[DeltaItem] = []
    errors: list[str] = []

    for feed_label, feed_url in sorted(feeds.items()):
        state = dict(feed_state.get(feed_label) or {})
        headers: dict[str, str] = {}
        if state.get("etag"):
            headers["If-None-Match"] = state["etag"]
        if state.get("last_modified"):
            headers["If-Modified-Since"] = state["last_modified"]

        res = fetcher(feed_url, headers, timeout_seconds)
        if res.error:
            errors.append(f"{feed_label}: {redact(res.error, secret_values)}")
            continue
        if res.status_code == 304:
            continue

        if res.headers.get("etag"):
            state["etag"] = res.headers["etag"]
        if res.headers.get("last-modified"):
            state["last_modified"] = res.headers["last-modified"]

        try:
            expanded = expand_ics_events(
                res.body,
                feed_label=feed_label.lower(),
                window_start=window_start,
                window_end=window_end,
                project=project,
            )
        except Exception as exc:
            errors.append(f"{feed_label}: invalid ICS ({redact(str(exc), secret_values)})")
            continue

        feed_state[feed_label] = state
        items.extend(expanded)

    cursor["feeds"] = feed_state

    if errors and len(errors) >= len(feeds):
        return CollectorResponse(
            collector_id=request.collector_id,
            emitted_at=request.now,
            health="error",
            next_cursor=None,
            items=[],
            error="; ".join(errors),
        )

    return CollectorResponse(
        collector_id=request.collector_id,
        emitted_at=request.now,
        health="partial" if errors else "ok",
        next_cursor=cursor,
        items=items[: request.max_items],
        error="; ".join(errors) if errors else None,
    )
