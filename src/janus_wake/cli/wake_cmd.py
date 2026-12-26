"""CLI command for the briefing compiler and empty-wake gate (``janus wake``)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from janus_wake.core.config import load_config
from janus_wake.core.paths import JanusPaths
from janus_wake.core.persona import say
from janus_wake.engine.briefing import compile_briefing, write_briefing
from janus_wake.engine.tokens import TokenLedger
from janus_wake.models.wake import TokenUsageRecord


def _window_label(every_hours: float) -> str:
    if every_hours.is_integer():
        hrs = int(every_hours)
        return f"{hrs} hour{'s' if hrs != 1 else ''}"
    return f"{every_hours:g} hours"


def wake_command(
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Compile briefing and evaluate empty-wake gate without calling an LLM or logging.",
        ),
    ] = False,
    project: Annotated[
        str | None,
        typer.Option("--project", "-p", help="Filter briefing to a single project."),
    ] = None,
    max_tokens: Annotated[
        int | None,
        typer.Option("--max-tokens", min=200, max=200_000, help="Override max_wake_tokens."),
    ] = None,
    show_markdown: Annotated[
        bool,
        typer.Option("--print", help="Print the compiled BRIEFING.md to stdout."),
    ] = False,
    home: Annotated[
        Path | None,
        typer.Option(
            "--home",
            help="Target Janus directory (defaults to $JANUS_HOME or ~/.janus).",
        ),
    ] = None,
) -> None:
    """Compile state/BRIEFING.md and run the empty-wake short-circuit gate."""
    paths = JanusPaths.from_env(home)
    if not paths.config_file.exists():
        typer.echo(f"Janus brain not found at {paths.root}. Run `janus init` first.", err=True)
        raise typer.Exit(code=1)

    cfg = load_config(paths.config_file)
    briefing = compile_briefing(paths, cfg, project=project, max_tokens=max_tokens)

    if not dry_run:
        write_briefing(paths, briefing)

    if not briefing.should_wake:
        if not dry_run:
            TokenLedger(paths.usage_ledger_file).record(
                TokenUsageRecord(
                    provider=cfg.llm.provider,
                    model=cfg.llm.model,
                    estimated_saved_tokens=briefing.estimated_saved_tokens,
                    short_circuited=True,
                )
            )
        msg = say("empty_wake", cfg.humor, window=_window_label(cfg.wake.every_hours))
        typer.echo(f"[SKIP] {msg}")
        typer.echo(f"Estimated tokens saved: ~{briefing.estimated_saved_tokens}")
        if show_markdown:
            typer.echo("")
            typer.echo(briefing.markdown)
        return

    typer.echo(
        f"[WAKE] reason={briefing.reason} | "
        f"tokens=~{briefing.estimated_tokens}/{briefing.max_tokens} | "
        f"included={len(briefing.included_delta_ids)} delta(s), "
        f"omitted={len(briefing.omitted_delta_ids)}, "
        f"due_snoozed={len(briefing.due_snoozed_ids)}"
    )
    if dry_run:
        typer.echo("Dry run only: no LLM called and no state files written.")
    else:
        typer.echo(
            "Compiled state/BRIEFING.md. "
            "(LLM consolidation executes starting in Milestone 4.)"
        )
    if show_markdown or dry_run:
        typer.echo("")
        typer.echo(briefing.markdown)
