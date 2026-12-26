"""Ephemeral TTL cache under state/cache/ with prune and full purge support."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from janus_wake.core.locking import atomic_write_json, file_lock
from janus_wake.core.paths import utc_now


class CacheStore:
    """Stores ephemeral collector caches with strict UTC TTL expiry."""

    def __init__(self, cache_dir: Path, lock_path: Path | None = None) -> None:
        self.cache_dir = cache_dir
        self.lock_path = lock_path or (cache_dir / ".cache.lock")

    def _entry_path(self, key: str) -> Path:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return self.cache_dir / f"{digest}.json"

    def get(self, key: str, *, now: datetime | None = None) -> Any | None:
        path = self._entry_path(key)
        if not path.exists():
            return None
        current = now or utc_now()
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            expires_at = datetime.fromisoformat(payload["expires_at"])
        except (OSError, ValueError, KeyError, TypeError):
            path.unlink(missing_ok=True)
            return None

        if current >= expires_at:
            path.unlink(missing_ok=True)
            return None
        return payload.get("value")

    def set(
        self,
        key: str,
        value: Any,
        *,
        ttl_seconds: int = 3600,
        now: datetime | None = None,
    ) -> Path:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        current = now or utc_now()
        expires_at = current + timedelta(seconds=ttl_seconds)
        path = self._entry_path(key)
        payload = {
            "key": key,
            "stored_at": current.isoformat(),
            "expires_at": expires_at.isoformat(),
            "value": value,
        }
        with file_lock(self.lock_path):
            atomic_write_json(path, payload)
        return path

    def prune_expired(self, *, now: datetime | None = None) -> int:
        """Delete expired or corrupt cache entries and return the count removed."""
        if not self.cache_dir.exists():
            return 0
        current = now or utc_now()
        removed = 0
        with file_lock(self.lock_path):
            for path in self.cache_dir.glob("*.json"):
                try:
                    payload = json.loads(path.read_text(encoding="utf-8"))
                    expires_at = datetime.fromisoformat(payload["expires_at"])
                    expired = current >= expires_at
                except (OSError, ValueError, KeyError, TypeError):
                    expired = True
                if expired:
                    path.unlink(missing_ok=True)
                    removed += 1
        return removed

    def purge(self) -> int:
        """Remove all cache entries immediately (used by ``janus amnesia``)."""
        if not self.cache_dir.exists():
            return 0
        removed = 0
        with file_lock(self.lock_path):
            for path in self.cache_dir.glob("*.json"):
                path.unlink(missing_ok=True)
                removed += 1
        return removed
