"""CLI commands for managing and running deterministic collectors."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from janus_wake.collectors.runner import CollectorRunner
from janus_wake.core.config import (
    CollectorConfig,
    load_config,
    load_permissions,
    save_config,
)
from janus_wake.core.paths import JanusPaths, validate_filename_component
from janus_wake.storage.cursor_store import CursorStore
from janus_wake.storage.index_db import IndexDB

collector_app = typer.Typer(
    name="collector",
    help="Register, enable, inspect, and run deterministic collectors ($0, zero LLM).",
    no_args_is_help=True,
)

HomeOpt = Annotated[
    Path | None,
    typer.Option(
        "--home",
        help="Target Janus directory (defaults to $JANUS_HOME or ~/.janus).",
    ),
]


def _load_brain(home: Path | None) -> JanusPaths:
    paths = JanusPaths.from_env(home)
    if not paths.config_file.exists():
        typer.echo(f"Janus brain not found at {paths.root}. Run `janus init` first.", err=True)
        raise typer.Exit(code=1)
    return paths


@collector_app.command("list")
def list_collectors(home: HomeOpt = None) -> None:
    """List configured collectors and their enabled state."""
    paths = _load_brain(home)
    cfg = load_config(paths.config_file)
    if not cfg.collectors:
        typer.echo("No collectors configured yet (strict opt-in). Add one with `collector add-*`.")
        return
    for cid, c in sorted(cfg.collectors.items()):
        state = "enabled" if c.enabled else "disabled"
        typer.echo(f"- {cid} ({c.type}, {state}, every {c.interval_minutes}m)")


@collector_app.command("add-external")
def add_external(
    collector_id: Annotated[str, typer.Argument(help="Unique collector ID (e.g. rss-feed).")],
    command: Annotated[
        list[str],
        typer.Option("--cmd", help="Command argv part (repeat --cmd per argument)."),
    ],
    interval_minutes: Annotated[int, typer.Option("--interval", min=1, max=1440)] = 15,
    timeout_seconds: Annotated[int, typer.Option("--timeout", min=1, max=300)] = 30,
    enable: Annotated[bool, typer.Option("--enable/--no-enable")] = True,
    home: HomeOpt = None,
) -> None:
    """Register any executable speaking the Collector JSON v1 stdin/stdout contract."""
    validate_filename_component(collector_id, max_length=64)
    paths = _load_brain(home)
    cfg = load_config(paths.config_file)
    cfg.collectors[collector_id] = CollectorConfig(
        enabled=enable,
        type="external",
        command=list(command),
        interval_minutes=interval_minutes,
        timeout_seconds=timeout_seconds,
    )
    save_config(paths.config_file, cfg)
    typer.echo(f"Registered external collector '{collector_id}' (enabled={enable}).")


@collector_app.command("enable")
def enable_collector(
    collector_id: Annotated[str, typer.Argument(help="Collector ID to enable.")],
    home: HomeOpt = None,
) -> None:
    """Enable a configured collector (or scaffold built-in notes/github)."""
    validate_filename_component(collector_id, max_length=64)
    paths = _load_brain(home)
    cfg = load_config(paths.config_file)
    if collector_id not in cfg.collectors:
        if collector_id in {"notes", "github", "ics", "imap"}:
            cfg.collectors[collector_id] = CollectorConfig(enabled=True, type="builtin")
        else:
            typer.echo(f"Collector '{collector_id}' not found in janus.yaml.", err=True)
            raise typer.Exit(code=1)
    else:
        cfg.collectors[collector_id].enabled = True
    save_config(paths.config_file, cfg)
    typer.echo(f"Enabled collector '{collector_id}'.")


@collector_app.command("disable")
def disable_collector(
    collector_id: Annotated[str, typer.Argument(help="Collector ID to disable.")],
    home: HomeOpt = None,
) -> None:
    """Disable a configured collector."""
    paths = _load_brain(home)
    cfg = load_config(paths.config_file)
    if collector_id not in cfg.collectors:
        typer.echo(f"Collector '{collector_id}' not found in janus.yaml.", err=True)
        raise typer.Exit(code=1)
    cfg.collectors[collector_id].enabled = False
    save_config(paths.config_file, cfg)
    typer.echo(f"Disabled collector '{collector_id}'.")


@collector_app.command("health")
def collector_health(home: HomeOpt = None) -> None:
    """Show last run health, error status, and dedup cursor sizes."""
    paths = _load_brain(home)
    cfg = load_config(paths.config_file)
    cursors = CursorStore(paths.cursors_dir)
    if not cfg.collectors:
        typer.echo("No collectors configured.")
        return
    for cid, c in sorted(cfg.collectors.items()):
        meta = cursors.load_meta(cid)
        health = meta.get("last_health", "never-run")
        last_run = meta.get("last_run_at", "-")
        seen = meta.get("seen_hashes")
        seen_count = len(seen) if isinstance(seen, list) else 0
        line = (
            f"[{health}] {cid} (enabled={c.enabled}) — last={last_run}, seen_hashes={seen_count}"
        )
        if meta.get("last_error"):
            line += f" | error: {meta['last_error']}"
        typer.echo(line)


def collect_command(
    collector_id: Annotated[
        str | None,
        typer.Argument(help="Optional single collector ID (runs all enabled if omitted)."),
    ] = None,
    home: HomeOpt = None,
    force: Annotated[
        bool,
        typer.Option("--force", help="Run even if collector is disabled (single ID only)."),
    ] = False,
) -> None:
    """Run deterministic collectors ($0, zero LLM) and refresh search index."""
    paths = _load_brain(home)
    cfg = load_config(paths.config_file)
    perms = load_permissions(paths.permissions_file)
    runner = CollectorRunner(paths, cfg, perms)

    if collector_id:
        results = [runner.run_one(collector_id, force=force)]
    else:
        results = runner.run_all_enabled()

    if not results:
        typer.echo("No enabled collectors. Enable one with `janus collector enable notes|github`.")
        return

    had_error = False
    for res in results:
        if res.health == "error":
            had_error = True
        summary = (
            f"[{res.health}] {res.collector_id}: "
            f"+{res.accepted} accepted, {res.filtered_noise} noise, {res.duplicates} dup"
        )
        if res.error:
            summary += f" | {res.error}"
        typer.echo(summary)

    IndexDB(paths.index_db_file).rebuild_from_disk(paths)
    if had_error:
        raise typer.Exit(code=1)


collector_app.command("run")(collect_command)
