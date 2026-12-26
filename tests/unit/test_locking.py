"""Unit tests for cross-platform advisory locking and atomic UTF-8 writes."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from janus_wake.core.locking import (
    LockTimeoutError,
    atomic_write_json,
    atomic_write_text,
    file_lock,
)


def test_atomic_write_text_utf8_and_lf_normalization(tmp_path: Path) -> None:
    target = tmp_path / "note.md"
    atomic_write_text(target, "Hello Janus 🚪\r\nLine 2\r\n")
    raw = target.read_bytes()
    assert b"\r" not in raw
    assert raw.decode("utf-8") == "Hello Janus 🚪\nLine 2\n"
    # Ensure no leftover temp files.
    assert list(tmp_path.glob("*.tmp")) == []


def test_atomic_write_json_round_trip(tmp_path: Path) -> None:
    target = tmp_path / "data.json"
    atomic_write_json(target, {"emoji": "🔑", "count": 42})
    text = target.read_text(encoding="utf-8")
    assert "🔑" in text
    assert text.endswith("\n")


def test_file_lock_serializes_concurrent_writers(tmp_path: Path) -> None:
    lock_path = tmp_path / "janus.lock"
    counter_file = tmp_path / "counter.txt"
    counter_file.write_text("0", encoding="utf-8")

    def worker() -> None:
        for _ in range(10):
            with file_lock(lock_path, timeout=5.0):
                val = int(counter_file.read_text(encoding="utf-8"))
                atomic_write_text(counter_file, str(val + 1))

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert int(counter_file.read_text(encoding="utf-8")) == 40


def test_file_lock_times_out_when_already_held(tmp_path: Path) -> None:
    lock_path = tmp_path / "busy.lock"
    with (
        file_lock(lock_path, timeout=1.0),
        pytest.raises(LockTimeoutError),
        file_lock(lock_path, timeout=0.1, poll_interval=0.02),
    ):
        pass
