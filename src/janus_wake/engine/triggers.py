"""Pause (touch-grass), quiet-hours, and cooldown guards for scheduled wakes."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

from janus_wake.core.config import JanusConfig
from janus_wake.core.locking import atomic_write_json
from janus_wake.core.paths import JanusPaths, utc_now
from janus_wake.engine.tokens import TokenLedger
from janus_wake.platform.notify.base import is_within_quiet_hours


def pause_for(paths: JanusPaths, *, hours: float = 24.0, now: datetime | None = None) -> datetime:
    """Pause scheduled wakes and notifications for ``hours`` (default 24h)."""
    if hours <= 0:
        raise ValueError("hours must be positive")
    current = now or utc_now()
    until = current + timedelta(hours=hours)
    atomic_write_json(
        paths.pause_file,
        {"paused_at": current.isoformat(), "paused_until": until.isoformat()},
    )
    return until


def resume(paths: JanusPaths) -> bool:
    """Clear an active touch-grass pause."""
    if paths.pause_file.exists():
        paths.pause_file.unlink(missing_ok=True)
        return True
    return False


def get_pause_until(paths: JanusPaths, *, now: datetime | None = None) -> datetime | None:
    """Return pause expiry datetime if currently paused, else ``None``."""
    if not paths.pause_file.exists():
        return None
    current = now or utc_now()
    try:
        data = json.loads(paths.pause_file.read_text(encoding="utf-8"))
        until = datetime.fromisoformat(data["paused_until"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if current >= until:
        paths.pause_file.unlink(missing_ok=True)
        return None
    return until


def check_scheduled_wake_guard(
    paths: JanusPaths,
    config: JanusConfig,
    *,
    now: datetime | None = None,
) -> str | None:
    """Return a skip reason if a scheduled wake should stand down, else ``None``."""
    current = now or utc_now()
    paused_until = get_pause_until(paths, now=current)
    if paused_until is not None:
        return f"paused_until:{paused_until.isoformat()}"

    local_now = current.astimezone()
    if is_within_quiet_hours(config.wake.quiet_hours, local_now):
        return "quiet_hours"

    cooldown = timedelta(minutes=config.wake.cooldown_minutes)
    entries = TokenLedger(paths.usage_ledger_file).read_all()
    recent_llm = [e for e in entries if not e.short_circuited]
    if recent_llm:
        last_ts = recent_llm[-1].timestamp
        if last_ts.tzinfo is None:
            last_ts = last_ts.replace(tzinfo=current.tzinfo)
        if (current - last_ts) < cooldown:
            return "cooldown_active"

    return None
