"""Tier 2 non-secret context handoff bundle builder and dispatcher."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from janus_wake.core.config import JanusConfig, load_config
from janus_wake.core.paths import (
    JanusPaths,
    normalize_text,
    safe_slug,
    safe_utc_stamp,
    utc_now,
    validate_filename_component,
)
from janus_wake.models.ledger import LedgerItem
from janus_wake.storage.brain_fs import BrainFS
from janus_wake.storage.index_db import IndexDB

ClipboardWriter = Callable[[str], bool]
HandoffCommandRunner = Callable[[list[str], Path, str], tuple[bool, str]]


class HandoffBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str
    title: str
    markdown: str
    payload: dict[str, Any] = Field(default_factory=dict)
    suggested_filename: str


class HandoffDispatchResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool
    handoff_ref: str
    bundle_path: Path
    clipboard_copied: bool = False
    command_ran: bool = False
    message: str


def _truncate_excerpt(text: str, max_chars: int) -> str:
    cleaned = normalize_text(text).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[:max_chars].rstrip() + "\n... [truncated]"


def _read_bounded_file(path: Path, max_chars: int) -> str | None:
    if not path.exists() or not path.is_file():
        return None
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    cleaned = _truncate_excerpt(raw, max_chars)
    return cleaned or None


def _latest_episodic_excerpt(paths: JanusPaths, max_chars: int = 1500) -> tuple[str, str] | None:
    if not paths.episodic_dir.exists():
        return None
    files = sorted(paths.episodic_dir.glob("*.md"), key=lambda p: p.name, reverse=True)
    for ep_path in files:
        excerpt = _read_bounded_file(ep_path, max_chars)
        if excerpt:
            return ep_path.relative_to(paths.root).as_posix(), excerpt
    return None


def build_handoff_bundle(
    paths: JanusPaths,
    item: LedgerItem,
    *,
    extra_context: str | None = None,
    max_memory_hits: int = 5,
    now: datetime | None = None,
) -> HandoffBundle:
    """Build a strictly non-secret local context bundle for Tier 2 handoff."""
    ts = now or utc_now()
    stamp = safe_utc_stamp(ts)
    max_slug_len = max(8, min(32, 110 - len(stamp) - len(item.id)))
    title_slug = safe_slug(item.title, fallback="task", max_length=max_slug_len)
    suggested_filename = validate_filename_component(f"{stamp}-{title_slug}-{item.id}.md")

    project_rel: str | None = None
    project_excerpt: str | None = None
    if item.project:
        proj_slug = safe_slug(item.project, fallback="project")
        proj_path = paths.projects_dir / f"{proj_slug}.md"
        project_excerpt = _read_bounded_file(proj_path, 2500)
        if project_excerpt:
            project_rel = f"projects/{proj_slug}.md"

    memory_hits: list[dict[str, Any]] = []
    search_query = (item.project or item.title).strip()
    if search_query:
        try:
            index_db = IndexDB(paths.index_db_file)
            index_db.ensure_built(paths)
            hits = index_db.search(search_query, limit=max(1, max_memory_hits))
            for hit in hits:
                memory_hits.append(
                    {
                        "doc_id": hit.doc_id,
                        "kind": hit.kind,
                        "title": hit.title,
                        "project": hit.project,
                        "snippet": _truncate_excerpt(hit.snippet, 300),
                    }
                )
        except Exception:
            memory_hits = []

    briefing_excerpt = _read_bounded_file(paths.briefing_file, 1500)
    episodic = _latest_episodic_excerpt(paths, 1500)

    item_meta = {
        "id": item.id,
        "title": item.title,
        "priority": item.priority,
        "status": item.status,
        "tier": item.tier,
        "action_type": item.action_type,
        "project": item.project,
        "source": item.source,
        "source_id": item.source_id,
        "tags": list(item.tags),
        "body": item.body,
    }

    lines = [
        f"# Handoff Bundle: {item.title}",
        "",
        "## Task Metadata",
        f"- **ID:** `{item.id}`",
        f"- **Priority:** P{item.priority}",
        f"- **Status:** `{item.status}`",
        f"- **Tier:** `{item.tier}`",
        f"- **Action Type:** `{item.action_type or 'none'}`",
        f"- **Project:** `{item.project or 'none'}`",
        f"- **Source:** `{item.source}`" + (f" (`{item.source_id}`)" if item.source_id else ""),
        f"- **Tags:** {', '.join(f'`{t}`' for t in item.tags) if item.tags else '_none_'}",
        "",
        "## Task Body",
        item.body.strip() or "_No body provided._",
    ]

    if extra_context and extra_context.strip():
        lines.extend(["", "## Extra Context", normalize_text(extra_context).strip()])

    if project_excerpt:
        lines.extend(["", f"## Project Context (`{project_rel}`)", project_excerpt])

    if memory_hits:
        lines.extend(["", "## Related Memory Hits"])
        for hit in memory_hits:
            snippet = hit["snippet"] or "_no snippet_"
            lines.append(f"- **`{hit['doc_id']}`** ({hit['kind']}) — {hit['title']}: {snippet}")

    if briefing_excerpt:
        lines.extend(["", "## Latest Briefing Excerpt (`state/BRIEFING.md`)", briefing_excerpt])

    if episodic:
        ep_rel, ep_excerpt = episodic
        lines.extend(["", f"## Latest Episodic Memory (`{ep_rel}`)", ep_excerpt])

    markdown = "\n".join(lines).rstrip() + "\n"
    payload = {
        "generated_at": ts.isoformat(),
        "item": item_meta,
        "extra_context": extra_context,
        "project_rel": project_rel,
        "project_excerpt": project_excerpt,
        "memory_hits": memory_hits,
        "briefing_excerpt": briefing_excerpt,
        "episodic_rel": episodic[0] if episodic else None,
        "episodic_excerpt": episodic[1] if episodic else None,
    }
    return HandoffBundle(
        item_id=item.id,
        title=item.title,
        markdown=markdown,
        payload=payload,
        suggested_filename=suggested_filename,
    )


def write_handoff_bundle(
    paths: JanusPaths,
    bundle: HandoffBundle,
    *,
    now: datetime | None = None,
) -> tuple[Path, str]:
    """Write ``bundle.markdown`` under ``state/handoffs/`` via ``BrainFS``."""
    _ = now
    filename = validate_filename_component(bundle.suggested_filename)
    rel_path = f"state/handoffs/{filename}"
    abs_path = BrainFS(paths).write_text("system", rel_path, bundle.markdown)
    return abs_path, rel_path


def _clipboard_commands() -> list[list[str]]:
    if os.name == "nt" or sys.platform == "win32":
        return [["clip"]]
    if sys.platform == "darwin":
        return [["pbcopy"]]
    return [
        ["wl-copy"],
        ["xclip", "-selection", "clipboard"],
        ["xsel", "--clipboard", "--input"],
    ]


def copy_to_clipboard(text: str, *, clipboard_fn: ClipboardWriter | None = None) -> bool:
    """Copy ``text`` to the OS clipboard gracefully (never raises on headless systems)."""
    if clipboard_fn is not None:
        return bool(clipboard_fn(text))

    for cmd in _clipboard_commands():
        if shutil.which(cmd[0]) is None:
            continue
        try:
            proc = subprocess.run(
                cmd,
                input=text,
                text=True,
                encoding="utf-8",
                errors="replace",
                capture_output=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


def dispatch_handoff(
    paths: JanusPaths,
    item: LedgerItem,
    *,
    config: JanusConfig | None = None,
    extra_context: str | None = None,
    clipboard_fn: ClipboardWriter | None = None,
    command_runner: HandoffCommandRunner | None = None,
    copy_clipboard: bool | None = None,
    invoke_command: bool = True,
    now: datetime | None = None,
) -> HandoffDispatchResult:
    """Build, write, copy, and optionally invoke a configured Tier 2 handoff command."""
    cfg = (
        config
        or (load_config(paths.config_file) if paths.config_file.exists() else JanusConfig())
    )
    bundle = build_handoff_bundle(paths, item, extra_context=extra_context, now=now)
    abs_path, rel_path = write_handoff_bundle(paths, bundle, now=now)

    should_copy = cfg.actions.handoff_clipboard if copy_clipboard is None else copy_clipboard
    clipboard_copied = (
        copy_to_clipboard(bundle.markdown, clipboard_fn=clipboard_fn) if should_copy else False
    )

    command_ran = False
    if invoke_command and cfg.actions.handoff_command:
        if command_runner is not None:
            cmd_ok, cmd_msg = command_runner(
                list(cfg.actions.handoff_command),
                abs_path,
                bundle.markdown,
            )
            if not cmd_ok:
                return HandoffDispatchResult(
                    ok=False,
                    handoff_ref=rel_path,
                    bundle_path=abs_path,
                    clipboard_copied=clipboard_copied,
                    command_ran=False,
                    message=f"Handoff saved to {rel_path}, but command failed: {cmd_msg}",
                )
            command_ran = True
        else:
            cmd = [*cfg.actions.handoff_command, str(abs_path)]
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=paths.root,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                return HandoffDispatchResult(
                    ok=False,
                    handoff_ref=rel_path,
                    bundle_path=abs_path,
                    clipboard_copied=clipboard_copied,
                    command_ran=False,
                    message=f"Handoff saved to {rel_path}, but command failed: {exc}",
                )
            if proc.returncode != 0:
                detail = proc.stderr.strip() or f"exit code {proc.returncode}"
                return HandoffDispatchResult(
                    ok=False,
                    handoff_ref=rel_path,
                    bundle_path=abs_path,
                    clipboard_copied=clipboard_copied,
                    command_ran=False,
                    message=f"Handoff saved to {rel_path}, but command failed: {detail}",
                )
            command_ran = True

    parts = [f"Handoff bundle written to {rel_path}"]
    if clipboard_copied:
        parts.append("copied to clipboard")
    if command_ran:
        parts.append("dispatched to handoff_command")
    return HandoffDispatchResult(
        ok=True,
        handoff_ref=rel_path,
        bundle_path=abs_path,
        clipboard_copied=clipboard_copied,
        command_ran=command_ran,
        message="; ".join(parts) + ".",
    )
