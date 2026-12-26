"""Canonical per-item Markdown+YAML ledger store with rendered state/ledger.md overview."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from typing import Literal

from janus_wake.core.config import PermissionsConfig, load_permissions
from janus_wake.core.locking import file_lock
from janus_wake.core.paths import JanusPaths, validate_filename_component
from janus_wake.core.permissions import WriteActor
from janus_wake.models.ledger import CLOSED_STATUSES, LedgerItem
from janus_wake.storage.brain_fs import BrainFS, parse_frontmatter


def _item_sort_key(item: LedgerItem) -> tuple[int, float, str]:
    return (-item.priority, -item.updated_at.timestamp(), item.id)


def _format_overview_line(item: LedgerItem) -> str:
    parts = [f"- `[{item.id}]` (P{item.priority}) **{item.title}**"]
    meta_bits: list[str] = []
    if item.project:
        meta_bits.append(f"project:{item.project}")
    if item.source and item.source != "manual":
        meta_bits.append(f"src:{item.source}")
    if item.status == "snoozed" and item.snoozed_until:
        meta_bits.append(f"until:{item.snoozed_until.isoformat()}")
    if item.backlog_count > 0:
        meta_bits.append(f"backlog:{item.backlog_count}x")
    if item.graveyard_candidate:
        meta_bits.append("graveyard-candidate")
    if meta_bits:
        parts.append(f"— {', '.join(meta_bits)}")
    return " ".join(parts)


class LedgerStore:
    """Persists open-loop items under ``state/ledger/{active,archive}/<id>.md``."""

    def __init__(self, paths: JanusPaths, permissions: PermissionsConfig | None = None) -> None:
        self.paths = paths
        if permissions is None:
            permissions = (
                load_permissions(paths.permissions_file)
                if paths.permissions_file.exists()
                else PermissionsConfig()
            )
        self.fs = BrainFS(paths, permissions)

    def _rel_path_for(self, item: LedgerItem) -> str:
        safe_id = validate_filename_component(item.id, max_length=64)
        bucket = "archive" if item.status in CLOSED_STATUSES else "active"
        return f"state/ledger/{bucket}/{safe_id}.md"

    def _find_path(self, item_id: str) -> Path | None:
        safe_id = validate_filename_component(item_id, max_length=64)
        for directory in (self.paths.ledger_active_dir, self.paths.ledger_archive_dir):
            candidate = directory / f"{safe_id}.md"
            if candidate.exists():
                return candidate
        return None

    @staticmethod
    def _load_file(path: Path) -> LedgerItem:
        meta, body = parse_frontmatter(path.read_text(encoding="utf-8"))
        return LedgerItem.model_validate({**meta, "body": body})

    def get(self, item_id: str) -> LedgerItem | None:
        path = self._find_path(item_id)
        if path is None:
            return None
        return self._load_file(path)

    def _list_dir(self, directory: Path) -> list[LedgerItem]:
        if not directory.exists():
            return []
        items = [self._load_file(path) for path in sorted(directory.glob("*.md"))]
        return sorted(items, key=_item_sort_key)

    def list_active(self) -> list[LedgerItem]:
        return self._list_dir(self.paths.ledger_active_dir)

    def list_archive(self) -> list[LedgerItem]:
        return self._list_dir(self.paths.ledger_archive_dir)

    def list_all(self) -> list[LedgerItem]:
        return sorted(self.list_active() + self.list_archive(), key=_item_sort_key)

    def save(
        self,
        item: LedgerItem,
        *,
        actor: WriteActor = "system",
        render_view: bool = True,
        acquire_lock: bool = True,
    ) -> Path:
        """Persist ``item`` atomically (moving between active/archive safely) and update view."""
        rel_path = self._rel_path_for(item)
        meta = item.model_dump(mode="json", exclude={"body"})
        lock_ctx = file_lock(self.paths.lock_file) if acquire_lock else nullcontext()
        with lock_ctx:
            old_path = self._find_path(item.id)
            dest = self.fs.write_markdown(actor, rel_path, meta, item.body)
            if old_path is not None and old_path.resolve() != dest.resolve():
                old_path.unlink(missing_ok=True)
            if render_view:
                self._render_overview_unlocked()
        return dest

    def move_to_backlog(self, item_id: str, *, actor: WriteActor = "human") -> LedgerItem:
        item = self.get(item_id)
        if item is None:
            raise KeyError(f"Ledger item not found: {item_id}")
        updated = item.move_to_backlog()
        self.save(updated, actor=actor)
        return updated

    def snooze(
        self,
        item_id: str,
        wake_at: datetime,
        *,
        actor: WriteActor = "human",
    ) -> LedgerItem:
        item = self.get(item_id)
        if item is None:
            raise KeyError(f"Ledger item not found: {item_id}")
        updated = item.snooze_until(wake_at)
        self.save(updated, actor=actor)
        return updated

    def close(
        self,
        item_id: str,
        status: Literal["done", "dismissed"] = "done",
        *,
        actor: WriteActor = "human",
    ) -> LedgerItem:
        item = self.get(item_id)
        if item is None:
            raise KeyError(f"Ledger item not found: {item_id}")
        updated = item.close(status)
        self.save(updated, actor=actor)
        return updated

    def _render_overview_unlocked(self) -> Path:
        active_bucket = self.list_active()
        archive_bucket = self.list_archive()

        active_items = [i for i in active_bucket if i.status == "active"]
        snoozed_items = [i for i in active_bucket if i.status == "snoozed"]
        backlog_items = [
            i for i in active_bucket if i.status == "backlog" and not i.graveyard_candidate
        ]
        graveyard_items = [i for i in active_bucket if i.graveyard_candidate]
        recent_closed = sorted(
            archive_bucket,
            key=lambda i: (i.closed_at or i.updated_at).timestamp(),
            reverse=True,
        )[:20]

        lines = [
            "# Open-Loop Ledger",
            "",
            "<!-- Auto-generated from state/ledger/{active,archive}/*.md. "
            "Do not edit directly. -->",
            "",
        ]

        sections = (
            ("Active", active_items),
            ("Snoozed", snoozed_items),
            ("Backlog", backlog_items),
            ("Graveyard Candidates (3x+ Backlog)", graveyard_items),
            ("Recently Closed", recent_closed),
        )
        for heading, items in sections:
            lines.append(f"## {heading} ({len(items)})")
            lines.append("")
            if not items:
                lines.append("_None._")
            else:
                lines.extend(_format_overview_line(item) for item in items)
            lines.append("")

        return self.fs.write_text("system", "state/ledger.md", "\n".join(lines))

    def render_overview(self) -> Path:
        with file_lock(self.paths.lock_file):
            return self._render_overview_unlocked()
