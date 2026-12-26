"""Root Typer CLI application for Janus."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import typer

from janus_wake import __version__
from janus_wake.cli.collector_cmd import collect_command, collector_app
from janus_wake.cli.gatekeep_cmd import gatekeep_command
from janus_wake.cli.init_cmd import init_command
from janus_wake.cli.mcp_cmd import mcp_command
from janus_wake.cli.memory_cmd import (
    cache_purge_command,
    diff_command,
    look_ahead_command,
    look_back_command,
    note_command,
    reindex_command,
    revert_command,
    search_command,
    status_command,
)
from janus_wake.cli.schedule_cmd import (
    notify_app,
    pause_command,
    protocol_command,
    schedule_app,
)
from janus_wake.cli.triage_cmd import (
    nuke_command,
    procrastinate_command,
    triage_command,
)
from janus_wake.cli.wake_cmd import wake_command

app = typer.Typer(
    name="janus",
    help="Local-first context compiler, memory runtime, and scheduled reasoning engine.",
    no_args_is_help=True,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"janus-wake {__version__}")
        raise typer.Exit()


@app.callback()
def root_callback(
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        help="Show Janus version and exit.",
        callback=_version_callback,
        is_eager=True,
    ),
) -> None:
    """Two-faced local memory runtime: deterministic collectors, scheduled reasoning."""


# Core commands
app.command(name="init", help="Initialize ~/.janus/ with quick onboarding questions.")(init_command)
app.command(name="note", help="Quick-capture a note into state/inbox/ (optional --task).")(
    note_command
)
app.command(name="search", help="Full-text search across brain files via SQLite FTS5.")(
    search_command
)
app.command(name="status", help="Show brain health, counts, and open-loop summary.")(
    status_command
)
app.command(name="diff", help="Show Git diff of the Janus brain repository.")(diff_command)
app.command(name="revert", help="Safely revert a commit in the Janus brain repository.")(
    revert_command
)
app.command(name="reindex", help="Rebuild .index/janus.db cleanly from Markdown truth.")(
    reindex_command
)
app.command(name="cache-purge", help="Purge ephemeral collector cache files in state/cache/.")(
    cache_purge_command
)
app.command(name="collect", help="Run enabled deterministic collectors ($0, zero LLM).")(
    collect_command
)
app.command(name="wake", help="Compile state/BRIEFING.md and run the empty-wake gate.")(
    wake_command
)
app.command(name="triage", help="Launch interactive Textual Triage TUI for open loops.")(
    triage_command
)
app.command(
    name="procrastinate",
    help="Defer an item (backlog/snooze) or report procrastinated loops.",
)(procrastinate_command)
app.command(
    name="nuke",
    help="Dismiss a specific item or purge graveyard candidates to archive.",
)(nuke_command)
app.command(name="pause", help="Pause scheduled wakes and notifications (default 24h).")(
    pause_command
)
app.command(name="mcp", help="Start the stdio MCP server (logs strictly to stderr/file).")(
    mcp_command
)
app.command(name="protocol", hidden=True)(protocol_command)
app.add_typer(collector_app, name="collector")
app.add_typer(schedule_app, name="schedule")
app.add_typer(notify_app, name="notifications")

# Mythology & dry-wit aliases
_FUN = "Aliases & Fun"
app.command(name="look-back", rich_help_panel=_FUN, help="Inspect recent episodic memory logs.")(
    look_back_command
)
app.command(name="look-ahead", rich_help_panel=_FUN, help="Preview active & snoozed open loops.")(
    look_ahead_command
)
app.command(
    name="gatekeep",
    rich_help_panel=_FUN,
    help="Audit permissions, embedded secrets, FTS5, and Git boundaries.",
)(gatekeep_command)
app.command(
    name="gaslight",
    rich_help_panel=_FUN,
    help="Alias for reindex: wipe .index/janus.db and rebuild from disk.",
)(reindex_command)
app.command(
    name="amnesia",
    rich_help_panel=_FUN,
    help="Alias for cache-purge: evict state/cache/ immediately.",
)(cache_purge_command)
app.command(
    name="touch-grass",
    rich_help_panel=_FUN,
    help="Alias for pause: silence wakes & pings for 24h (or --resume).",
)(pause_command)


def _safe_stdio_for_pythonw() -> None:
    """Prevent AttributeError when Windows Task Scheduler runs pythonw.exe (stdout=None)."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    home = Path(os.environ.get("JANUS_HOME") or (Path.home() / ".janus"))
    log_path = home / ".index" / "scheduled.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    stream = log_path.open("a", encoding="utf-8", errors="replace")
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


def main() -> None:
    _safe_stdio_for_pythonw()
    app()


if __name__ == "__main__":
    main()
