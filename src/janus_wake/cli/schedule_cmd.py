"""CLI commands for OS scheduling, pause (touch-grass), notifications, and janus:// handler."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from janus_wake.core.config import load_config
from janus_wake.core.paths import JanusPaths
from janus_wake.core.persona import say
from janus_wake.engine.triggers import pause_for, resume
from janus_wake.platform.notify.base import get_notifier, parse_protocol_uri
from janus_wake.platform.scheduler.base import build_task_specs, get_scheduler

schedule_app = typer.Typer(
    name="schedule",
    help="Install, preview, inspect, or remove native OS scheduled jobs.",
    no_args_is_help=True,
)
notify_app = typer.Typer(
    name="notifications",
    help="Test native notifications or toggle opt-in janus://triage click handler.",
    no_args_is_help=True,
)

HomeOpt = Annotated[
    Path | None,
    typer.Option(
        "--home",
        help="Target Janus directory (defaults to $JANUS_HOME or ~/.janus).",
    ),
]


def _require_cfg_paths(home: Path | None) -> JanusPaths:
    paths = JanusPaths.from_env(home)
    if not paths.config_file.exists():
        typer.echo(f"Janus brain not found at {paths.root}. Run `janus init` first.", err=True)
        raise typer.Exit(code=1)
    return paths


def pause_command(
    hours: Annotated[float, typer.Option("--hours", min=0.5, max=720.0)] = 24.0,
    resume_now: Annotated[
        bool, typer.Option("--resume", help="End pause early and resume wakes.")
    ] = False,
    home: HomeOpt = None,
) -> None:
    """Pause scheduled wakes and notifications (alias: ``janus touch-grass``)."""
    paths = _require_cfg_paths(home)
    cfg = load_config(paths.config_file)
    if resume_now:
        resume(paths)
        typer.echo(say("touch_grass_off", cfg.humor))
        return
    until = pause_for(paths, hours=hours)
    typer.echo(say("touch_grass_on", cfg.humor, until=until.isoformat()))


@schedule_app.command("preview")
def schedule_preview(home: HomeOpt = None) -> None:
    """Print the generated OS scheduler definitions without installing them."""
    paths = _require_cfg_paths(home)
    cfg = load_config(paths.config_file)
    collect_spec, wake_spec = build_task_specs(cfg, paths.root)
    files = get_scheduler().preview(collect_spec, wake_spec)
    for fname, content in files.items():
        typer.echo(f"=== {fname} ===")
        typer.echo(content.strip())
        typer.echo("")


@schedule_app.command("install")
def schedule_install(home: HomeOpt = None) -> None:
    """Register native OS scheduled tasks for ``collect`` and ``wake``."""
    paths = _require_cfg_paths(home)
    cfg = load_config(paths.config_file)
    collect_spec, wake_spec = build_task_specs(cfg, paths.root)
    res = get_scheduler().install(collect_spec, wake_spec)
    typer.echo(res.message)
    if not res.ok:
        raise typer.Exit(code=1)


@schedule_app.command("remove")
def schedule_remove() -> None:
    """Remove Janus scheduled tasks from the OS scheduler."""
    res = get_scheduler().remove()
    typer.echo(res.message)
    if not res.ok:
        raise typer.Exit(code=1)


@schedule_app.command("status")
def schedule_status() -> None:
    """Check whether Janus scheduled tasks are currently installed."""
    typer.echo(get_scheduler().status())


@notify_app.command("test")
def notify_test(
    title: Annotated[str, typer.Option("--title")] = "Janus",
    message: Annotated[
        str, typer.Option("--message")
    ] = "Test notification — run `janus look-ahead` to check open loops.",
    click_to_launch: Annotated[bool, typer.Option("--click-to-launch")] = False,
) -> None:
    """Send a single test OS notification."""
    uri = "janus://triage" if click_to_launch else None
    ok = get_notifier().send(title, message, protocol_uri=uri)
    if not ok:
        typer.echo("Notification could not be delivered.", err=True)
        raise typer.Exit(code=1)
    typer.echo("Sent test notification.")


@notify_app.command("register-handler")
def notify_register_handler() -> None:
    """Opt in to click-to-launch ``janus://triage`` via HKCU (Windows, no admin)."""
    from janus_wake.platform.notify.windows import register_protocol_handler

    ok, msg = register_protocol_handler()
    typer.echo(msg)
    if not ok:
        raise typer.Exit(code=1)


@notify_app.command("unregister-handler")
def notify_unregister_handler() -> None:
    """Remove the opt-in ``janus://`` HKCU protocol handler."""
    from janus_wake.platform.notify.windows import unregister_protocol_handler

    ok, msg = unregister_protocol_handler()
    typer.echo(msg)
    if not ok:
        raise typer.Exit(code=1)


def protocol_command(uri: Annotated[str, typer.Argument(help="Allowlisted janus:// URI.")]) -> None:
    """Handle an incoming ``janus://triage`` or ``janus://triage/<ULID>`` protocol launch safely."""
    try:
        verb, item_id = parse_protocol_uri(uri)
    except ValueError as exc:
        typer.echo(f"Blocked unsafe protocol URI: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    from janus_wake.platform.notify.windows import launch_triage_terminal

    if verb == "triage" and not launch_triage_terminal(item_id):
        typer.echo("Could not open terminal for triage.", err=True)
        raise typer.Exit(code=1)
