"""Local Notes / Markdown Vault collector (mtime + normalized content hashing, zero deps)."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from janus_wake.core.paths import normalize_text
from janus_wake.models.delta import CollectorRequest, CollectorResponse, DeltaItem

_DEFAULT_EXTENSIONS = (".md", ".markdown", ".txt")
_DEFAULT_IGNORE_DIRS = frozenset(
    {".git", ".obsidian", ".trash", ".index", "node_modules", "__pycache__", ".venv"}
)


def _extract_title_and_excerpt(text: str, fallback: str, max_summary: int = 800) -> tuple[str, str]:
    title = fallback
    body_lines: list[str] = []
    in_frontmatter = False
    lines = text.splitlines()

    for idx, line in enumerate(lines):
        stripped = line.strip()
        if idx == 0 and stripped == "---":
            in_frontmatter = True
            continue
        if in_frontmatter:
            if stripped == "---":
                in_frontmatter = False
            continue
        if title == fallback and stripped.startswith("#"):
            heading = stripped.lstrip("#").strip()
            if heading:
                title = heading[:200]
                continue
        if stripped:
            body_lines.append(stripped)

    excerpt = " ".join(body_lines)[:max_summary]
    return title, excerpt


def _content_hash(normalized_text: str) -> str:
    return hashlib.sha256(normalized_text.encode("utf-8")).hexdigest()


def collect_notes(request: CollectorRequest) -> CollectorResponse:
    """Scan opted-in folders for created, updated, or deleted Markdown/text notes.

    Options (in ``request.config``):
      - ``folders``: list[str] of absolute folder paths to watch (strict opt-in; empty = no-op).
      - ``extensions``: list[str], default ``[".md", ".markdown", ".txt"]``.
      - ``ignore_dirs``: list[str] extra directory names to skip.
      - ``project``: optional project tag applied to emitted deltas.
      - ``max_file_bytes``: int, default 200_000.
      - ``emit_existing_on_first_run``: bool, default False (baselines large vaults silently).
    """
    raw_folders = request.config.get("folders") or []
    if not raw_folders:
        return CollectorResponse(
            collector_id=request.collector_id,
            emitted_at=request.now,
            health="ok",
            next_cursor=request.cursor,
            items=[],
        )

    extensions = {
        str(ext).lower() if str(ext).startswith(".") else f".{str(ext).lower()}"
        for ext in (request.config.get("extensions") or _DEFAULT_EXTENSIONS)
    }
    extra_ignores = {str(d) for d in (request.config.get("ignore_dirs") or [])}
    ignore_dirs = _DEFAULT_IGNORE_DIRS | extra_ignores
    default_project = str(request.config["project"]) if request.config.get("project") else None
    max_file_bytes = int(request.config.get("max_file_bytes", 200_000))
    emit_first_run = bool(request.config.get("emit_existing_on_first_run", False))

    previous_files_raw = request.cursor.get("files")
    is_first_run = not isinstance(previous_files_raw, dict)
    previous_files: dict[str, dict[str, Any]] = previous_files_raw if not is_first_run else {}

    current_files: dict[str, dict[str, Any]] = {}
    items: list[DeltaItem] = []
    missing_folders: list[str] = []

    for raw_folder in raw_folders:
        folder = Path(str(raw_folder)).expanduser()
        if not folder.exists() or not folder.is_dir():
            missing_folders.append(str(folder))
            continue

        root_resolved = folder.resolve()
        for path in sorted(root_resolved.rglob("*")):
            if not path.is_file():
                continue
            rel_parts = path.relative_to(root_resolved).parts
            if any(part in ignore_dirs for part in rel_parts):
                continue
            if path.suffix.lower() not in extensions:
                continue

            try:
                stat = path.stat()
            except OSError:
                continue
            if stat.st_size > max_file_bytes:
                continue

            file_key = path.as_posix()
            prev = previous_files.get(file_key)

            # Fast path: unchanged mtime & size avoids re-reading large vaults.
            if (
                prev is not None
                and prev.get("mtime_ns") == stat.st_mtime_ns
                and prev.get("size") == stat.st_size
            ):
                current_files[file_key] = prev
                continue

            try:
                raw_text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            normalized = normalize_text(raw_text)
            digest = _content_hash(normalized)
            title, excerpt = _extract_title_and_excerpt(normalized, path.stem)

            current_files[file_key] = {
                "hash": digest,
                "mtime_ns": stat.st_mtime_ns,
                "size": stat.st_size,
                "title": title,
            }

            if is_first_run and not emit_first_run:
                continue

            if prev is not None and prev.get("hash") == digest:
                # Touched/CRLF-converted without semantic content change -> skip delta.
                continue

            kind = "note_created" if prev is None else "note_updated"
            items.append(
                DeltaItem(
                    id=f"note:{hashlib.sha256(file_key.encode('utf-8')).hexdigest()[:16]}",
                    op="upsert",
                    kind=kind,
                    title=title,
                    summary=excerpt,
                    timestamp=request.now,
                    project=default_project,
                    tags=["notes", kind],
                    priority_hint=2,
                    metadata={"path": file_key},
                )
            )

    # Emit delete deltas for files present in cursor that disappeared (only if folder existed).
    if not is_first_run and not missing_folders:
        for old_key, old_meta in sorted(previous_files.items()):
            if old_key not in current_files:
                items.append(
                    DeltaItem(
                        id=f"note:{hashlib.sha256(old_key.encode('utf-8')).hexdigest()[:16]}",
                        op="delete",
                        kind="note_deleted",
                        title=str(old_meta.get("title") or Path(old_key).stem),
                        summary=f"File removed: {old_key}",
                        timestamp=request.now,
                        project=default_project,
                        tags=["notes", "note_deleted"],
                        priority_hint=1,
                        metadata={"path": old_key},
                    )
                )

    bounded_items = items[: request.max_items]
    health = "partial" if missing_folders else "ok"
    error_msg = (
        f"Missing note folder(s): {', '.join(missing_folders)}" if missing_folders else None
    )

    return CollectorResponse(
        collector_id=request.collector_id,
        emitted_at=request.now,
        health=health,
        next_cursor={"files": current_files},
        items=bounded_items,
        error=error_msg,
    )
