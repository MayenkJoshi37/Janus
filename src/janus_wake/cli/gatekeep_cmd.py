"""Permission, secret, FTS5, and Git boundary audit command (``janus gatekeep``)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from janus_wake.core.config import JanusConfig, PermissionsConfig, load_config, load_permissions
from janus_wake.core.paths import JanusPaths
from janus_wake.core.permissions import PermissionGuard
from janus_wake.core.secrets import SecretStore
from janus_wake.storage.git_ops import GitOps
from janus_wake.storage.index_db import check_fts5_support


def gatekeep_command(
    home: Annotated[
        Path | None,
        typer.Option(
            "--home",
            help="Target Janus directory (defaults to $JANUS_HOME or ~/.janus).",
        ),
    ] = None,
) -> None:
    """Audit permissions.yaml, embedded secrets, SQLite FTS5, and Git boundaries."""
    paths = JanusPaths.from_env(home)
    if not paths.root.exists():
        typer.echo(f"Janus brain not found at {paths.root}. Run `janus init` first.", err=True)
        raise typer.Exit(code=1)

    errors = 0
    warnings = 0

    try:
        check_fts5_support()
        typer.echo("[ok] SQLite FTS5 support available.")
    except RuntimeError as exc:
        errors += 1
        typer.echo(f"[error] {exc}")

    config: JanusConfig | None = None
    config_text = ""
    if paths.config_file.exists():
        config_text = paths.config_file.read_text(encoding="utf-8")
        try:
            config = load_config(paths.config_file)
            typer.echo("[ok] janus.yaml passes strict schema validation.")
        except Exception as exc:
            errors += 1
            typer.echo(f"[error] janus.yaml invalid: {exc}")

    perms = PermissionsConfig()
    if paths.permissions_file.exists():
        try:
            perms = load_permissions(paths.permissions_file)
            typer.echo("[ok] permissions.yaml passes strict schema validation.")
        except Exception as exc:
            errors += 1
            typer.echo(f"[error] permissions.yaml invalid: {exc}")

    guard = PermissionGuard(paths.root, perms)
    for finding in guard.audit(config=config, config_text=config_text, env_file=paths.env_file):
        if finding.severity == "error":
            errors += 1
        else:
            warnings += 1
        typer.echo(f"[{finding.severity}] {finding.code}: {finding.message}")

    if config is not None:
        secrets = SecretStore(paths.env_file)
        if config.llm.api_key_ref:
            src = secrets.masked_source(config.llm.api_key_ref)
            typer.echo(f"[info] llm.api_key_ref '{config.llm.api_key_ref}': source={src}")
        for name, collector in config.collectors.items():
            for env_name, secret_key in collector.secret_env.items():
                src = secrets.masked_source(secret_key)
                typer.echo(
                    f"[info] collector '{name}' env '{env_name}' "
                    f"-> key '{secret_key}': source={src}"
                )

    git = GitOps(paths.root)
    typer.echo(f"[info] Git repository: {'initialized' if git.is_repo() else 'not initialized'}")
    typer.echo(f"Audit complete: {errors} error(s), {warnings} warning(s).")
    if errors > 0:
        raise typer.Exit(code=1)
