"""CLI command for the briefing compiler and Loop 2 wake engine (``janus wake``)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from janus_wake.core.config import load_config
from janus_wake.core.paths import JanusPaths
from janus_wake.core.persona import say
from janus_wake.engine.briefing import compile_briefing
from janus_wake.engine.wake import run_wake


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
    provider: Annotated[
        str | None,
        typer.Option("--provider", help="Override LLM provider (ollama|openai|anthropic|gemini)."),
    ] = None,
    model: Annotated[
        str | None,
        typer.Option("--model", help="Override LLM model name for this wake."),
    ] = None,
    scheduled: Annotated[
        bool,
        typer.Option(
            "--scheduled",
            help="Respect touch-grass pause, quiet hours, cooldown, and send digest toast.",
        ),
    ] = False,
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
    """Compile state/BRIEFING.md, gate empty wakes, and run Loop 2 consolidation."""
    paths = JanusPaths.from_env(home)
    if not paths.config_file.exists():
        typer.echo(f"Janus brain not found at {paths.root}. Run `janus init` first.", err=True)
        raise typer.Exit(code=1)

    cfg = load_config(paths.config_file)
    if provider is not None:
        cfg = cfg.model_copy(update={"llm": cfg.llm.model_copy(update={"provider": provider})})
    if model is not None:
        cfg = cfg.model_copy(update={"llm": cfg.llm.model_copy(update={"model": model})})

    if dry_run:
        briefing = compile_briefing(paths, cfg, project=project, max_tokens=max_tokens)
        if not briefing.should_wake:
            msg = say("empty_wake", cfg.humor, window=_window_label(cfg.wake.every_hours))
            typer.echo(f"[SKIP] {msg}")
            typer.echo(f"Estimated tokens saved: ~{briefing.estimated_saved_tokens}")
        else:
            typer.echo(
                f"[WAKE] reason={briefing.reason} | "
                f"tokens=~{briefing.estimated_tokens}/{briefing.max_tokens} | "
                f"included={len(briefing.included_delta_ids)} delta(s), "
                f"omitted={len(briefing.omitted_delta_ids)}, "
                f"due_snoozed={len(briefing.due_snoozed_ids)}"
            )
            typer.echo("Dry run only: no LLM called and no state files written.")
            typer.echo("")
            typer.echo(briefing.markdown)
        if show_markdown and not briefing.should_wake:
            typer.echo("")
            typer.echo(briefing.markdown)
        return

    outcome = run_wake(
        paths,
        config=cfg,
        project=project,
        max_tokens=max_tokens,
        respect_guards=scheduled,
        notify=scheduled,
    )
    summary = outcome.summary

    if summary.short_circuited and outcome.error is None:
        msg = say("empty_wake", cfg.humor, window=_window_label(cfg.wake.every_hours))
        typer.echo(f"[SKIP] {msg}")
        typer.echo(f"Estimated tokens saved: ~{summary.usage.estimated_saved_tokens}")
        if show_markdown:
            typer.echo("")
            typer.echo(outcome.briefing.markdown)
        return

    if outcome.error:
        typer.echo(f"[ERROR] {outcome.error}", err=True)
        for note in summary.notes:
            typer.echo(f"  {note}", err=True)
        raise typer.Exit(code=1)

    commit_info = f" | commit={outcome.commit_sha}" if outcome.commit_sha else ""
    typer.echo(
        f"[WAKE] {cfg.llm.provider}/{cfg.llm.model} | "
        f"deltas={summary.deltas_considered} | "
        f"applied={summary.operations_applied} rejected={summary.operations_rejected} | "
        f"tokens={summary.usage.input_tokens}+{summary.usage.output_tokens}{commit_info}"
    )
    for note in summary.notes:
        typer.echo(f"  - {note}")
    if show_markdown:
        typer.echo("")
        typer.echo(outcome.briefing.markdown)
