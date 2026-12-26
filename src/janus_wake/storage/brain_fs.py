"""Permission-gated Markdown + YAML frontmatter I/O for ~/.janus/."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import yaml

from janus_wake.core.config import PermissionsConfig, load_permissions
from janus_wake.core.locking import atomic_write_json, atomic_write_text
from janus_wake.core.paths import (
    JanusPaths,
    generate_id,
    normalize_text,
    safe_utc_stamp,
    utc_now,
)
from janus_wake.core.permissions import PermissionGuard, WriteActor
from janus_wake.models.delta import DeltaItem
from janus_wake.models.memory import EpisodicFrontmatter


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Split leading YAML frontmatter from Markdown body (CRLF-safe)."""
    normalized = normalize_text(text)
    if not normalized.startswith("---\n"):
        return {}, normalized

    end_marker = "\n---\n"
    end_idx = normalized.find(end_marker, 4)
    if end_idx == -1:
        # Support frontmatter file ending directly with "\n---" and no trailing newline.
        if normalized.endswith("\n---"):
            raw_yaml = normalized[4:-4]
            body = ""
        else:
            return {}, normalized
    else:
        raw_yaml = normalized[4:end_idx]
        body = normalized[end_idx + len(end_marker) :].lstrip("\n")

    parsed = yaml.safe_load(raw_yaml)
    if parsed is None:
        return {}, body
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected YAML mapping in frontmatter, got {type(parsed).__name__}")
    return parsed, body


def render_frontmatter(metadata: dict[str, Any], body: str) -> str:
    """Serialize frontmatter dict + Markdown body with LF line endings."""
    header = yaml.safe_dump(
        metadata,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    ).strip()
    clean_body = normalize_text(body).strip()
    if clean_body:
        return f"---\n{header}\n---\n\n{clean_body}\n"
    return f"---\n{header}\n---\n"


class BrainFS:
    """Reads and permission-gates writes to files inside a Janus brain root."""

    def __init__(self, paths: JanusPaths, permissions: PermissionsConfig | None = None) -> None:
        self.paths = paths
        if permissions is None:
            permissions = (
                load_permissions(paths.permissions_file)
                if paths.permissions_file.exists()
                else PermissionsConfig()
            )
        self.permissions = permissions
        self.guard = PermissionGuard(paths.root, permissions)

    def write_text(self, actor: WriteActor, target: Path | str, content: str) -> Path:
        normalized = normalize_text(content)
        encoded_len = len(normalized.encode("utf-8"))
        safe_path = self.guard.check_write(actor, target, byte_length=encoded_len)
        atomic_write_text(safe_path, normalized)
        return safe_path

    def write_markdown(
        self,
        actor: WriteActor,
        target: Path | str,
        metadata: dict[str, Any],
        body: str,
    ) -> Path:
        return self.write_text(actor, target, render_frontmatter(metadata, body))

    def read_text(self, target: Path | str) -> str:
        path = Path(target)
        if not path.is_absolute():
            path = self.paths.root / path
        return normalize_text(path.read_text(encoding="utf-8"))

    def read_markdown(self, target: Path | str) -> tuple[dict[str, Any], str]:
        return parse_frontmatter(self.read_text(target))

    def append_episodic(
        self,
        day: date,
        heading: str,
        content: str,
        *,
        sources: list[str] | None = None,
        actor: WriteActor = "wake_agent",
    ) -> Path:
        """Create or append a timestamped section to ``memory/episodic/YYYY-MM-DD.md``."""
        rel_path = f"memory/episodic/{day.isoformat()}.md"
        full_path = self.paths.root / rel_path
        now = utc_now()

        if full_path.exists():
            meta, body = self.read_markdown(full_path)
            existing_sources = meta.get("sources")
            merged_sources = sorted(
                set(existing_sources if isinstance(existing_sources, list) else [])
                | set(sources or [])
            )
            fm = EpisodicFrontmatter(
                date=day,
                compacted=bool(meta.get("compacted", False)),
                sources=merged_sources,
                updated_at=now,
            )
            new_body = f"{body.rstrip()}\n\n## {heading.strip()}\n\n{content.strip()}\n"
        else:
            fm = EpisodicFrontmatter(
                date=day,
                compacted=False,
                sources=sorted(set(sources or [])),
                updated_at=now,
            )
            new_body = f"# {day.isoformat()}\n\n## {heading.strip()}\n\n{content.strip()}\n"

        return self.write_markdown(actor, rel_path, fm.model_dump(mode="json"), new_body)

    def write_manual_capture(
        self,
        text: str,
        *,
        project: str | None = None,
        tags: list[str] | None = None,
        priority_hint: int = 3,
        actor: WriteActor = "human",
    ) -> tuple[DeltaItem, Path]:
        """Record a manual quick-capture delta into ``state/inbox/``."""
        clean = normalize_text(text).strip()
        if not clean:
            raise ValueError("Capture text cannot be empty")
        now = utc_now()
        delta_id = f"manual-{generate_id()}"
        first_line = clean.splitlines()[0][:120]
        item = DeltaItem(
            id=delta_id,
            op="upsert",
            kind="manual_note",
            title=first_line,
            summary=clean[:4000],
            timestamp=now,
            author="user",
            project=project,
            tags=sorted(set(tags or [])),
            priority_hint=priority_hint,
        )
        rel_path = f"state/inbox/{safe_utc_stamp(now)}-{delta_id}.json"
        safe_path = self.guard.check_write(
            actor,
            rel_path,
            byte_length=len(item.model_dump_json().encode("utf-8")),
        )
        atomic_write_json(safe_path, item.model_dump(mode="json"))
        return item, safe_path
