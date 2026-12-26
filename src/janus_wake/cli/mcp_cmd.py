"""CLI wrapper for launching the stdio MCP server (lazy-imports mcp)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer


def mcp_command(
    home: Annotated[
        Path | None,
        typer.Option(
            "--home",
            help="Target Janus directory (defaults to $JANUS_HOME or ~/.janus).",
        ),
    ] = None,
) -> None:
    """Start the Janus stdio MCP server (read + capture/resolve/propose only)."""
    from janus_wake.mcp_server.server import run_stdio_server

    run_stdio_server(home)
