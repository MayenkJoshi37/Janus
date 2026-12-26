"""Root Typer CLI application for Janus."""

from __future__ import annotations

import typer

from janus_wake import __version__
from janus_wake.cli.init_cmd import init_command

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


app.command(name="init", help="Initialize ~/.janus/ with 5 quick questions and optional doc seed.")(
    init_command
)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
