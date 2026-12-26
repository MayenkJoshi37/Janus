"""Quiet-hours evaluation, protocol URI validation, and notifier factory."""

from __future__ import annotations

import os
import re
import sys
from datetime import datetime, time
from typing import Protocol

_RANGE_RE = re.compile(r"^(\d{2}):(\d{2})-(\d{2}):(\d{2})$")
_ULID_RE = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")


def is_within_quiet_hours(quiet_hours: str | None, now: datetime) -> bool:
    """Return True if ``now``'s local time falls inside ``HH:MM-HH:MM`` (supports overnight)."""
    if not quiet_hours:
        return False
    match = _RANGE_RE.match(quiet_hours.strip())
    if not match:
        return False
    sh, sm, eh, em = (int(g) for g in match.groups())
    start = time(sh, sm)
    end = time(eh, em)
    current = now.timetz().replace(tzinfo=None)
    if start == end:
        return False
    if start < end:
        return start <= current < end
    # Overnight window (e.g., 23:00-07:30)
    return current >= start or current < end


def parse_protocol_uri(uri: str) -> tuple[str, str | None]:
    """Strictly allowlist ``janus://triage`` and ``janus://triage/<ULID>`` URIs."""
    cleaned = uri.strip()
    if not cleaned.lower().startswith("janus://"):
        raise ValueError(f"Unsupported URI scheme: {uri!r}")
    rest = cleaned[8:].strip("/")
    if not rest:
        raise ValueError("Missing verb in janus:// URI")
    parts = rest.split("/")
    verb = parts[0].lower()
    if verb != "triage":
        raise ValueError(f"Disallowed janus:// verb: {verb!r}")
    if len(parts) == 1:
        return "triage", None
    if len(parts) == 2 and _ULID_RE.match(parts[1]):
        return "triage", parts[1]
    raise ValueError(f"Invalid or disallowed janus:// URI target: {uri!r}")


class Notifier(Protocol):
    def send(self, title: str, message: str, *, protocol_uri: str | None = None) -> bool: ...


def get_notifier() -> Notifier:
    if os.name == "nt":
        from janus_wake.platform.notify.windows import WindowsNotifier

        return WindowsNotifier()
    if sys.platform == "darwin":
        from janus_wake.platform.notify.macos import MacOSNotifier

        return MacOSNotifier()
    from janus_wake.platform.notify.linux import LinuxNotifier

    return LinuxNotifier()
