"""Durable collector cursor storage under state/cursors/ (separate from disposable .index/)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from janus_wake.core.locking import atomic_write_json, file_lock
from janus_wake.core.paths import utc_now, validate_filename_component


class CursorStore:
    """Persists collector watermarks and dedup metadata outside ``.index/``."""

    def __init__(self, cursors_dir: Path, lock_path: Path | None = None) -> None:
        self.cursors_dir = cursors_dir
        self.lock_path = lock_path or (cursors_dir / ".cursors.lock")

    def _path_for(self, collector_id: str) -> Path:
        safe_id = validate_filename_component(collector_id, max_length=64)
        return self.cursors_dir / f"{safe_id}.json"

    def _load_envelope(self, collector_id: str) -> dict[str, Any]:
        path = self._path_for(collector_id)
        if not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"Corrupt cursor file {path}: expected JSON object")
        return data

    def load(self, collector_id: str) -> dict[str, Any]:
        """Return stored plugin cursor dict for ``collector_id`` (empty dict if none exists)."""
        cursor = self._load_envelope(collector_id).get("cursor", {})
        return cursor if isinstance(cursor, dict) else {}

    def load_meta(self, collector_id: str) -> dict[str, Any]:
        """Return Janus-owned metadata (dedup hashes, health, last run) for ``collector_id``."""
        meta = self._load_envelope(collector_id).get("meta", {})
        return meta if isinstance(meta, dict) else {}

    def save(
        self,
        collector_id: str,
        cursor: dict[str, Any],
        *,
        meta: dict[str, Any] | None = None,
    ) -> Path:
        """Atomically persist ``cursor`` (and optional Janus ``meta``) under advisory lock."""
        path = self._path_for(collector_id)
        with file_lock(self.lock_path):
            if meta is None and path.exists():
                existing_meta = self._load_envelope(collector_id).get("meta", {})
                resolved_meta = existing_meta if isinstance(existing_meta, dict) else {}
            else:
                resolved_meta = meta or {}
            payload = {
                "schema_version": "1",
                "collector_id": collector_id,
                "updated_at": utc_now().isoformat(),
                "cursor": cursor,
                "meta": resolved_meta,
            }
            atomic_write_json(path, payload)
        return path

    def save_meta(self, collector_id: str, meta: dict[str, Any]) -> Path:
        """Update only Janus-owned metadata while leaving plugin cursor untouched."""
        with file_lock(self.lock_path):
            path = self._path_for(collector_id)
            existing_cursor: dict[str, Any] = {}
            if path.exists():
                raw_cursor = self._load_envelope(collector_id).get("cursor", {})
                if isinstance(raw_cursor, dict):
                    existing_cursor = raw_cursor
            payload = {
                "schema_version": "1",
                "collector_id": collector_id,
                "updated_at": utc_now().isoformat(),
                "cursor": existing_cursor,
                "meta": meta,
            }
            atomic_write_json(path, payload)
        return path

    def reset(self, collector_id: str) -> bool:
        path = self._path_for(collector_id)
        with file_lock(self.lock_path):
            if path.exists():
                path.unlink()
                return True
            return False

    def list_collectors(self) -> list[str]:
        if not self.cursors_dir.exists():
            return []
        return sorted(p.stem for p in self.cursors_dir.glob("*.json"))
