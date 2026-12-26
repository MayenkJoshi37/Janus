"""CLI commands for interactive triage, procrastination tracking, and nuking loops."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Annotated

import typer

from janus_wake.core.config import HumorMode, JanusConfig, load_config
from janus_wake.core.paths import JanusPaths, utc_now
from janus_wake.core.persona import say
from janus_wake.models.ledger import CLOSED_STATUSES
from janus_wake.storage.index_db import IndexDB
from janus_wake.storage.ledger_store import LedgerStore

HomeOpt = Annotated[
    Path | None,
    typer.Option("--home", help="Target Janus directory (defaults to $JANUS_HOME or ~/.janus)."),
]


def _require_paths(home: Path | None) -> JanusPaths:
    paths = JanusPaths.from_env(home)
    if not paths.root.exists():
        typer.echo(
            f"Janus brain not found at {paths.root}. Run `janus init` first.",
            err=True,
        )
        raise typer.Exit(code=1)
    return paths


def _load_cfg(paths: JanusPaths) -> JanusConfig:
    if paths.config_file.exists():
        return load_config(paths.config_file)
    return JanusConfig()


def _humor_mode(cfg: JanusConfig) -> HumorMode:
    return cfg.humor


def triage_command(
    home: HomeOpt = None,
    item: Annotated[
        str | None,
        typer.Option("--item", help="Optional ledger item ID to select first."),
    ] = None,
) -> None:
    """Launch the interactive Textual Triage TUI for open loops."""
    paths = _require_paths(home)
    if item is not None:
        found = LedgerStore(paths).get(item)
        if found is None:
            typer.echo(f"Ledger item not found: {item}", err=True)
            raise typer.Exit(code=1)
        if found.status in CLOSED_STATUSES:
            typer.echo(
                f"Ledger item {item} is already closed ({found.status}) in archive.",
                err=True,
            )
            raise typer.Exit(code=1)

    from janus_wake.tui.triage import TriageApp

    TriageApp(paths, initial_item_id=item).run()


def procrastinate_command(
    item_id: Annotated[
        str | None,
        typer.Argument(help="Ledger item ID to defer (omit for procrastination report)."),
    ] = None,
    home: HomeOpt = None,
    hours: Annotated[
        float | None,
        typer.Option("--hours", min=0.25, max=720.0, help="Snooze duration in hours."),
    ] = None,
    snooze: Annotated[
        bool,
        typer.Option("--snooze", help="Snooze item instead of moving it to backlog."),
    ] = False,
) -> None:
    """Defer an item (backlog or snooze), or report on deferred/snoozed open loops."""
    paths = _require_paths(home)
    cfg = _load_cfg(paths)
    mode = _humor_mode(cfg)
    store = LedgerStore(paths)

    if item_id is not None:
        if snooze or hours is not None:
            duration = hours if hours is not None else float(cfg.actions.snooze_default_hours)
            wake_at = utc_now() + timedelta(hours=duration)
            try:
                updated = store.snooze(item_id, wake_at, actor="human")
            except KeyError as exc:
                typer.echo(f"Ledger item not found: {item_id}", err=True)
                raise typer.Exit(code=1) from exc
            IndexDB(paths.index_db_file).rebuild_from_disk(paths)
            until_str = updated.snoozed_until.isoformat() if updated.snoozed_until else "?"
            typer.echo(f"Snoozed [{updated.id}] {updated.title} until {until_str}")
            return

        try:
            updated = store.move_to_backlog(item_id, actor="human")
        except KeyError as exc:
            typer.echo(f"Ledger item not found: {item_id}", err=True)
            raise typer.Exit(code=1) from exc
        IndexDB(paths.index_db_file).rebuild_from_disk(paths)
        typer.echo(
            f"Moved [{updated.id}] {updated.title} to backlog ({updated.backlog_count}x)."
        )
        if updated.graveyard_candidate:
            typer.echo(say("graveyard_prompt", mode, count=updated.backlog_count))
        return

    # Report mode when item_id is omitted.
    active_bucket = store.list_active()
    snoozed_items = [i for i in active_bucket if i.status == "snoozed"]
    backlog_items = [
        i for i in active_bucket if i.status == "backlog" and not i.graveyard_candidate
    ]
    graveyard_items = [i for i in active_bucket if i.graveyard_candidate]

    if not snoozed_items and not backlog_items and not graveyard_items:
        typer.echo(say("honest_clean", mode))
        return

    now = utc_now()
    if snoozed_items:
        typer.echo(f"Snoozed items ({len(snoozed_items)}):")
        for entry in snoozed_items:
            due_flag = (
                " [DUE]" if entry.snoozed_until is not None and entry.snoozed_until <= now else ""
            )
            when = entry.snoozed_until.isoformat() if entry.snoozed_until else "?"
            typer.echo(
                f"  [{entry.id}] P{entry.priority} {entry.title} (until {when}){due_flag}"
            )

    if backlog_items:
        typer.echo(f"Backlog items ({len(backlog_items)}):")
        for entry in backlog_items:
            typer.echo(
                f"  [{entry.id}] P{entry.priority} {entry.title} ({entry.backlog_count}x)"
            )

    if graveyard_items:
        typer.echo(f"Graveyard candidates ({len(graveyard_items)}):")
        for entry in graveyard_items:
            prompt = say("graveyard_prompt", mode, count=entry.backlog_count)
            typer.echo(f"  [{entry.id}] P{entry.priority} {entry.title} — {prompt}")

    typer.echo("Next: run `janus triage` to resolve items or `janus nuke` to clear graveyard.")


def nuke_command(
    item_id: Annotated[
        str | None,
        typer.Argument(help="Specific item ID to dismiss (omit to target graveyard candidates)."),
    ] = None,
    home: HomeOpt = None,
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="Dismiss without confirmation prompt."),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Preview items to dismiss without modifying disk."),
    ] = False,
    all_backlog: Annotated[
        bool,
        typer.Option("--all-backlog", help="Target all backlog items, not only graveyard."),
    ] = False,
) -> None:
    """Dismiss a specific item or purge graveyard candidates permanently to archive."""
    paths = _require_paths(home)
    store = LedgerStore(paths)

    if item_id is not None:
        target = store.get(item_id)
        if target is None:
            typer.echo(f"Ledger item not found: {item_id}", err=True)
            raise typer.Exit(code=1)
        if target.status in CLOSED_STATUSES:
            typer.echo(
                f"Item {target.id} is already closed ({target.status}); nothing to nuke."
            )
            return
        targets = [target]
    else:
        active_bucket = store.list_active()
        if all_backlog:
            targets = [
                i for i in active_bucket if i.status == "backlog" or i.graveyard_candidate
            ]
        else:
            targets = [i for i in active_bucket if i.graveyard_candidate]
        if not targets:
            label = "backlog or graveyard" if all_backlog else "graveyard candidate"
            typer.echo(f"No {label} items to nuke.")
            return

    if dry_run:
        typer.echo(f"Dry run: would dismiss {len(targets)} item(s):")
        for entry in targets:
            typer.echo(f"  [{entry.id}] P{entry.priority} {entry.title}")
        return

    if not yes and not typer.confirm(f"Dismiss {len(targets)} item(s) permanently to archive?"):
        typer.echo("Aborted.")
        raise typer.Exit()

    for entry in targets:
        store.close(entry.id, status="dismissed", actor="human")
    IndexDB(paths.index_db_file).rebuild_from_disk(paths)
    typer.echo(f"Nuked (dismissed) {len(targets)} item(s) to archive.")
