"""Cross-platform advisory file locking and Windows-safe atomic file writes."""

from __future__ import annotations

import json
import os
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from janus_wake.core.paths import normalize_text

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class LockTimeoutError(TimeoutError):
    """Raised when an advisory file lock cannot be acquired within the timeout."""


@contextmanager
def file_lock(
    lock_path: Path,
    *,
    timeout: float = 5.0,
    poll_interval: float = 0.02,
) -> Iterator[None]:
    """Acquire an exclusive cross-platform advisory lock on ``lock_path``."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout

    with lock_path.open("a+b") as fh:
        if os.name == "nt":
            # msvcrt.locking requires locking a concrete byte region (avoid 0-byte edge cases).
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write(b"\0")
                fh.flush()
            fh.seek(0)

        acquired = False
        while not acquired:
            try:
                if os.name == "nt":
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise LockTimeoutError(
                        f"Timed out acquiring lock {lock_path} after {timeout:.2f}s"
                    ) from exc
                time.sleep(poll_interval)

        try:
            yield
        finally:
            if os.name == "nt":
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def atomic_write_text(
    path: Path,
    content: str,
    *,
    encoding: str = "utf-8",
    normalize_newlines: bool = True,
    max_retries: int = 8,
    base_delay: float = 0.02,
) -> None:
    """Atomically write UTF-8 text via temp file + fsync + os.replace with Windows retry."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = normalize_text(content) if normalize_newlines else content

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding=encoding,
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(payload)
            tmp.flush()
            os.fsync(tmp.fileno())

        delay = base_delay
        for attempt in range(max_retries):
            try:
                os.replace(tmp_path, path)
                tmp_path = None
                return
            except PermissionError:
                # Windows raises PermissionError briefly when AV/indexers/editors hold handles.
                if os.name != "nt" or attempt >= max_retries - 1:
                    raise
                time.sleep(delay)
                delay = min(delay * 1.8, 0.5)
    finally:
        if tmp_path is not None:
            with suppress(OSError):
                tmp_path.unlink(missing_ok=True)


def atomic_write_json(path: Path, data: Any, *, indent: int = 2) -> None:
    """Atomically write formatted UTF-8 JSON with trailing newline."""
    serialized = json.dumps(data, indent=indent, ensure_ascii=False, sort_keys=False) + "\n"
    atomic_write_text(path, serialized)
