"""Strictly stdio MCP server for Janus (stderr/file logging only; UTF-8 safe on Windows).

Exposed narrow tools (no direct external side effects, no direct writes to core/):
  1. janus_get_briefing(project?, max_tokens?)
  2. janus_search_memory(query, kind?, project?, limit?)
  3. janus_get_ledger(statuses?, project?, limit?)
  4. janus_capture_note(text, project?, tags?, priority?)
  5. janus_resolve_loop(item_id, summary?, status?)
  6. janus_propose_core_update(target_path, reason, proposed_patch, source_delta_ids?)
"""

from __future__ import annotations

import contextlib
import logging
import sys
from pathlib import Path
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP

from janus_wake.core.config import PermissionsConfig, load_config, load_permissions
from janus_wake.core.paths import JanusPaths, generate_id, safe_utc_stamp, utc_now
from janus_wake.engine.briefing import compile_briefing
from janus_wake.models.memory import ProposalFrontmatter
from janus_wake.storage.brain_fs import BrainFS
from janus_wake.storage.index_db import IndexDB
from janus_wake.storage.ledger_store import LedgerStore

logger = logging.getLogger("janus_wake.mcp")


def configure_stdio_and_logging(paths: JanusPaths) -> None:
    """Force UTF-8 stdio on Windows and guarantee zero log lines ever touch stdout."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            with contextlib.suppress(OSError, ValueError):
                reconfigure(encoding="utf-8", errors="replace")

    root_logger = logging.getLogger()
    # Strip any stdout StreamHandlers that third-party libs might have attached.
    for handler in list(root_logger.handlers):
        if isinstance(handler, logging.StreamHandler) and handler.stream is sys.stdout:
            root_logger.removeHandler(handler)

    paths.index_dir.mkdir(parents=True, exist_ok=True)
    log_file = paths.index_dir / "janus-mcp.log"
    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))

    logger.handlers.clear()
    logger.addHandler(file_handler)
    logger.addHandler(stderr_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


def _load_perms(paths: JanusPaths) -> PermissionsConfig:
    if paths.permissions_file.exists():
        return load_permissions(paths.permissions_file)
    return PermissionsConfig()


def _require_brain(paths: JanusPaths) -> None:
    if not paths.root.exists():
        raise RuntimeError(
            f"Janus brain not found at {paths.root}. Run `janus init` before starting MCP."
        )


def create_mcp_server(home: Path | str | None = None) -> FastMCP:
    """Build a configured FastMCP server bound to ``home`` (default ``$JANUS_HOME`` / ~/.janus)."""
    paths = JanusPaths.from_env(home)
    mcp = FastMCP("janus")

    @mcp.tool()
    def janus_get_briefing(
        project: str | None = None,
        max_tokens: int | None = None,
    ) -> str:
        """Compile a fresh, token-bounded Janus briefing (optionally filtered by project)."""
        _require_brain(paths)
        cfg = load_config(paths.config_file) if paths.config_file.exists() else None
        briefing = compile_briefing(paths, cfg, project=project, max_tokens=max_tokens)
        return briefing.markdown

    @mcp.tool()
    def janus_search_memory(
        query: str,
        kind: str | None = None,
        project: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        """Search Janus Markdown truth, ledger, and inbox captures via SQLite FTS5."""
        _require_brain(paths)
        db = IndexDB(paths.index_db_file)
        db.ensure_built(paths)
        safe_limit = max(1, min(limit, 50))
        results = db.search(query, kind=kind, project=project, limit=safe_limit)
        rows = [
            {
                "doc_id": r.doc_id,
                "kind": r.kind,
                "title": r.title,
                "project": r.project,
                "snippet": r.snippet,
                "score": r.score,
            }
            for r in results
        ]
        return {"count": len(rows), "results": rows}

    @mcp.tool()
    def janus_get_ledger(
        statuses: list[str] | None = None,
        project: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Query open-loop ledger items (defaults to active, snoozed, and backlog)."""
        _require_brain(paths)
        db = IndexDB(paths.index_db_file)
        db.ensure_built(paths)
        target_statuses = tuple(statuses) if statuses else ("active", "snoozed", "backlog")
        safe_limit = max(1, min(limit, 200))
        rows = db.query_ledger(statuses=target_statuses, project=project, limit=safe_limit)
        return {"count": len(rows), "items": rows}

    @mcp.tool()
    def janus_capture_note(
        text: str,
        project: str | None = None,
        tags: list[str] | None = None,
        priority: int = 3,
    ) -> dict[str, Any]:
        """Capture a quick note delta into state/inbox/ for the next Janus wake cycle."""
        _require_brain(paths)
        perms = _load_perms(paths)
        clamped_priority = max(1, min(priority, 5))
        delta, dest = BrainFS(paths, perms).write_manual_capture(
            text,
            project=project,
            tags=tags,
            priority_hint=clamped_priority,
            actor="mcp_agent",
        )
        IndexDB(paths.index_db_file).rebuild_from_disk(paths)
        return {
            "id": delta.id,
            "path": dest.relative_to(paths.root).as_posix(),
            "title": delta.title,
            "project": delta.project,
            "priority": delta.priority_hint,
        }

    @mcp.tool()
    def janus_resolve_loop(
        item_id: str,
        summary: str | None = None,
        status: Literal["done", "dismissed"] = "done",
    ) -> dict[str, Any]:
        """Close an open-loop ledger item (moves active/ -> archive/) after harness completion."""
        _require_brain(paths)
        perms = _load_perms(paths)
        store = LedgerStore(paths, perms)
        existing = store.get(item_id)
        if existing is None:
            raise ValueError(f"Ledger item not found: {item_id}")

        now = utc_now()
        updated_body = existing.body
        if summary and summary.strip():
            note = f"\n\n## Resolution ({now.isoformat()})\n\n{summary.strip()}"
            updated_body = (existing.body.rstrip() + note).strip()

        closed = existing.model_copy(update={"body": updated_body}).close(status, now=now)
        dest = store.save(closed, actor="mcp_agent")
        IndexDB(paths.index_db_file).rebuild_from_disk(paths)
        return {
            "id": closed.id,
            "status": closed.status,
            "path": dest.relative_to(paths.root).as_posix(),
            "closed_at": closed.closed_at.isoformat() if closed.closed_at else None,
        }

    @mcp.tool()
    def janus_propose_core_update(
        target_path: str,
        reason: str,
        proposed_patch: str,
        source_delta_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Submit a human-reviewable proposal for core/ (never edits core/ directly)."""
        _require_brain(paths)
        perms = _load_perms(paths)
        now = utc_now()
        proposal_id = generate_id()
        fm = ProposalFrontmatter(
            id=proposal_id,
            target_path=target_path,
            status="pending",
            reason=reason,
            source_delta_ids=sorted(set(source_delta_ids or [])),
            created_at=now,
        )
        body = (
            f"# Proposal: Update `{fm.target_path}`\n\n"
            f"**Reason:** {fm.reason}\n\n"
            "## Proposed Patch\n\n"
            f"```diff\n{proposed_patch.strip()}\n```\n"
        )
        fname = f"{safe_utc_stamp(now)}-{proposal_id}.md"
        dest = BrainFS(paths, perms).write_markdown(
            "mcp_agent",
            f"memory/proposals/{fname}",
            fm.model_dump(mode="json"),
            body,
        )
        IndexDB(paths.index_db_file).rebuild_from_disk(paths)
        return {
            "id": proposal_id,
            "target_path": fm.target_path,
            "status": fm.status,
            "path": dest.relative_to(paths.root).as_posix(),
        }

    return mcp


def run_stdio_server(home: Path | str | None = None) -> None:
    """Configure UTF-8 stdio + stderr/file logging and serve Janus MCP over stdio."""
    paths = JanusPaths.from_env(home)
    configure_stdio_and_logging(paths)
    logger.info("Starting Janus MCP stdio server (root=%s)", paths.root)
    server = create_mcp_server(paths.root)
    server.run(transport="stdio")


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Run the Janus stdio MCP server.")
    parser.add_argument(
        "--home",
        type=Path,
        default=None,
        help="Target Janus directory (defaults to $JANUS_HOME or ~/.janus).",
    )
    args = parser.parse_args()
    run_stdio_server(args.home)


if __name__ == "__main__":
    main()
