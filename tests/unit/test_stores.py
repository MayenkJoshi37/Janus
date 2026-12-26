"""Unit tests for durable CursorStore and TTL CacheStore."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from janus_wake.core.paths import JanusPaths
from janus_wake.storage.cache_store import CacheStore
from janus_wake.storage.cursor_store import CursorStore


def test_cursor_store_survives_index_deletion(tmp_path: Path) -> None:
    paths = JanusPaths(root=tmp_path / ".janus")
    paths.ensure_layout()
    cursors = CursorStore(paths.cursors_dir)

    cursors.save("github", {"etag": "W/\"123\"", "last_seen": "2026-12-26T00:00:00Z"})
    paths.index_db_file.write_text("fake index", encoding="utf-8")

    # Simulate `janus gaslight` wiping .index/
    paths.index_db_file.unlink()
    assert cursors.load("github") == {"etag": "W/\"123\"", "last_seen": "2026-12-26T00:00:00Z"}
    assert cursors.list_collectors() == ["github"]


def test_cursor_store_rejects_unsafe_collector_id(tmp_path: Path) -> None:
    cursors = CursorStore(tmp_path / "cursors")
    with pytest.raises(ValueError):
        cursors.save("../escape", {"a": 1})


def test_cache_store_ttl_prune_and_purge(tmp_path: Path) -> None:
    cache = CacheStore(tmp_path / "cache")
    t0 = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)

    cache.set("short", {"x": 1}, ttl_seconds=60, now=t0)
    cache.set("long", {"x": 2}, ttl_seconds=3600, now=t0)

    assert cache.get("short", now=t0 + timedelta(seconds=30)) == {"x": 1}
    assert cache.get("short", now=t0 + timedelta(seconds=61)) is None
    assert cache.get("long", now=t0 + timedelta(seconds=61)) == {"x": 2}

    cache.set("stale", {"x": 3}, ttl_seconds=10, now=t0)
    assert cache.prune_expired(now=t0 + timedelta(seconds=60)) == 1
    assert cache.purge() == 1
    assert cache.get("long", now=t0 + timedelta(seconds=10)) is None
