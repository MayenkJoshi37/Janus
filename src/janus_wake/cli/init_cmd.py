"""Progressive 5-question onboarding command (``janus init``)."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import typer
import yaml

from janus_wake.core.config import (
    HumorMode,
    JanusConfig,
    PermissionsConfig,
    UserMeta,
    save_config,
    save_permissions,
)
from janus_wake.core.locking import atomic_write_text
from janus_wake.core.paths import (
    JanusPaths,
    normalize_text,
    safe_slug,
    utc_now,
    validate_filename_component,
)
from janus_wake.core.persona import say
from janus_wake.models.memory import ProjectFrontmatter

_TEXT_SEED_EXTENSIONS = frozenset({".md", ".markdown", ".txt"})
_VALID_HUMOR: frozenset[str] = frozenset({"off", "subtle", "dry"})
_MAX_SEED_BYTES = 200_000


@dataclass(frozen=True)
class InitResult:
    paths: JanusPaths
    created_files: list[Path]
    seeded_files: list[Path]
    skipped_files: list[Path]
    warnings: list[str]
    git_initialized: bool


def _render_identity_md(
    name: str,
    focus: str,
    seeded_names: list[str],
    extra: str = "",
) -> str:
    now_iso = utc_now().isoformat()
    lines = [
        "---",
        "kind: core_identity",
        f"updated_at: {now_iso}",
        "---",
        "",
        "# Identity",
        "",
        f"- **Name:** {name or '(fill me in)'}",
        f"- **Primary Focus / Role:** {focus or '(fill me in)'}",
        "",
        "## Background",
        "",
        "*(Human-only write tier. Janus submits suggested edits to `memory/proposals/`.)*",
        "",
    ]
    if extra:
        lines.extend(["## Additional Context", "", extra, ""])
    if seeded_names:
        lines.extend(["## Seeded Reference Documents", ""])
        for doc in seeded_names:
            lines.append(f"- `core/imports/{doc}`")
        lines.append("")
    return "\n".join(lines)


def _render_preferences_md(working_style: str) -> str:
    now_iso = utc_now().isoformat()
    return "\n".join(
        [
            "---",
            "kind: core_preferences",
            f"updated_at: {now_iso}",
            "---",
            "",
            "# Preferences & Boundaries",
            "",
            "## Working Style & Hard Boundaries",
            "",
            working_style or "*(Add communication rules, focus hours, and hard boundaries here.)*",
            "",
            "## Non-Negotiables",
            "",
            "- Never take external actions without explicit human approval.",
            "- Keep drafts concise and grounded in real local state.",
            "",
        ]
    )


def _render_project_md(project_name: str) -> str:
    fm = ProjectFrontmatter(name=project_name).model_dump(mode="json")
    header = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True).strip()
    return f"---\n{header}\n---\n\n# {project_name}\n\n## Goals\n\n- (Add goals here)\n"


def _maybe_git_init(root: Path) -> tuple[bool, str | None]:
    if (root / ".git").exists():
        return False, None
    if shutil.which("git") is None:
        return False, "git not found on PATH; skipping repository initialization."
    try:
        proc = subprocess.run(
            ["git", "init", str(root)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"git init failed: {exc}"
    if proc.returncode != 0:
        return False, f"git init exited with {proc.returncode}: {proc.stderr.strip()}"
    return True, None


def initialize_brain(
    paths: JanusPaths,
    *,
    name: str = "",
    focus: str = "",
    working_style: str = "",
    projects: list[str] | None = None,
    humor: HumorMode = "subtle",
    extra: str = "",
    seed_files: list[Path] | None = None,
    force: bool = False,
    init_git: bool = True,
) -> InitResult:
    """Create the ~/.janus/ layout, config, core files, starter projects, and Git repo."""
    paths.ensure_layout(write_gitignore=True)
    created: list[Path] = []
    seeded: list[Path] = []
    skipped: list[Path] = []
    warnings: list[str] = []

    # 1. Seed plain-text reference files (resume / CLAUDE.md / README.md) locally.
    seeded_names: list[str] = []
    for raw_seed in seed_files or []:
        seed_path = raw_seed.expanduser()
        if not seed_path.exists() or not seed_path.is_file():
            warnings.append(f"Seed file not found, skipped: {seed_path}")
            continue
        ext = seed_path.suffix.lower()
        if ext not in _TEXT_SEED_EXTENSIONS:
            exts = ", ".join(sorted(_TEXT_SEED_EXTENSIONS))
            warnings.append(
                f"Skipped '{seed_path.name}': only plain text/Markdown ({exts}) "
                "are imported directly in v1."
            )
            continue
        size = seed_path.stat().st_size
        if size > _MAX_SEED_BYTES:
            warnings.append(
                f"Skipped '{seed_path.name}': exceeds {_MAX_SEED_BYTES // 1000} KB safety limit."
            )
            continue
        safe_name = validate_filename_component(seed_path.name)
        dest = paths.core_imports_dir / safe_name
        if dest.exists() and not force:
            skipped.append(dest)
            seeded_names.append(safe_name)
            continue
        content = normalize_text(seed_path.read_text(encoding="utf-8", errors="replace"))
        atomic_write_text(dest, content)
        seeded.append(dest)
        seeded_names.append(safe_name)

    # 2. Config & permissions (never overwrite unless --force).
    if not paths.config_file.exists() or force:
        cfg = JanusConfig(user=UserMeta(name=name), humor=humor)
        save_config(paths.config_file, cfg)
        created.append(paths.config_file)
    else:
        skipped.append(paths.config_file)

    if not paths.permissions_file.exists() or force:
        save_permissions(paths.permissions_file, PermissionsConfig())
        created.append(paths.permissions_file)
    else:
        skipped.append(paths.permissions_file)

    # 3. Core human-owned identity & preferences.
    if not paths.identity_file.exists() or force:
        atomic_write_text(
            paths.identity_file,
            _render_identity_md(name, focus, seeded_names, extra=extra),
        )
        created.append(paths.identity_file)
    else:
        skipped.append(paths.identity_file)

    if not paths.preferences_file.exists() or force:
        atomic_write_text(paths.preferences_file, _render_preferences_md(working_style))
        created.append(paths.preferences_file)
    else:
        skipped.append(paths.preferences_file)

    # 4. Starter project notes.
    for raw_project in projects or []:
        clean = raw_project.strip()
        if not clean:
            continue
        slug = safe_slug(clean, fallback="project")
        proj_path = paths.projects_dir / f"{slug}.md"
        if not proj_path.exists() or force:
            atomic_write_text(proj_path, _render_project_md(clean))
            created.append(proj_path)
        else:
            skipped.append(proj_path)

    # 5. Optional local Git repo.
    git_initialized = False
    if init_git:
        git_initialized, git_warning = _maybe_git_init(paths.root)
        if git_warning:
            warnings.append(git_warning)

    return InitResult(
        paths=paths,
        created_files=created,
        seeded_files=seeded,
        skipped_files=skipped,
        warnings=warnings,
        git_initialized=git_initialized,
    )


def init_command(
    home: Annotated[
        Path | None,
        typer.Option(
            "--home",
            help="Target Janus directory (defaults to $JANUS_HOME or ~/.janus).",
        ),
    ] = None,
    name: Annotated[str | None, typer.Option("--name", help="Your name or handle.")] = None,
    focus: Annotated[str | None, typer.Option("--focus", help="Current role or main focus.")] = (
        None
    ),
    working_style: Annotated[
        str | None,
        typer.Option(
            "--working-style",
            help="Communication style, working hours, or hard boundaries.",
        ),
    ] = None,
    projects: Annotated[
        str | None,
        typer.Option(
            "--projects",
            help="Comma-separated list of active project names.",
        ),
    ] = None,
    humor: Annotated[
        str | None,
        typer.Option(
            "--humor",
            help="Personality mode: off | subtle | dry.",
        ),
    ] = None,
    extra: Annotated[
        str | None,
        typer.Option(
            "--extra",
            help="Optional free-form notes about you, your work, or how Janus should run.",
        ),
    ] = None,
    from_file: Annotated[
        list[Path] | None,
        typer.Option(
            "--from-file",
            help=(
                "Optional local .md/.txt file (resume, CLAUDE.md, README.md) to seed core/imports/."
            ),
        ),
    ] = None,
    non_interactive: Annotated[
        bool,
        typer.Option(
            "--non-interactive",
            help="Skip prompts and use provided flags/defaults.",
        ),
    ] = False,
    no_git: Annotated[bool, typer.Option("--no-git", help="Skip running `git init`.")] = False,
    force: Annotated[
        bool, typer.Option("--force", help="Overwrite existing scaffold files.")
    ] = False,
) -> None:
    """Scaffold a clean ~/.janus/ brain with quick onboarding questions."""
    if not non_interactive:
        typer.echo("Janus quick setup (press Enter to skip any question):")
        if name is None:
            name = typer.prompt("1/6 What should Janus call you? (name or handle)", default="")
        if focus is None:
            focus = typer.prompt(
                "2/6 What are you mainly working on right now? "
                "(e.g. CS student, backend dev, building an app)",
                default="",
            )
        if working_style is None:
            working_style = typer.prompt(
                "3/6 How do you like to work & any hard boundaries? "
                "(e.g. short bullets, no pings after 10pm)",
                default="",
            )
        if projects is None:
            projects = typer.prompt(
                "4/6 Active projects to track? (comma-separated, e.g. Janus, Portfolio)",
                default="",
            )
        if humor is None:
            humor = typer.prompt(
                "5/6 Tone — off (plain), subtle (light wit), or dry (sarcastic)?",
                default="subtle",
            )
        if extra is None:
            extra = typer.prompt(
                "6/6 Anything else about you, your work, or how you want Janus to run? (optional)",
                default="",
            )

    resolved_humor = (humor or "subtle").strip().lower()
    if resolved_humor not in _VALID_HUMOR:
        raise typer.BadParameter(
            f"Invalid humor mode {humor!r}; choose one of: off, subtle, dry."
        )

    project_list = [p.strip() for p in (projects or "").split(",") if p.strip()]
    paths = JanusPaths.from_env(home)
    result = initialize_brain(
        paths,
        name=(name or "").strip(),
        focus=(focus or "").strip(),
        working_style=(working_style or "").strip(),
        projects=project_list,
        humor=resolved_humor,  # type: ignore[arg-type]
        extra=(extra or "").strip(),
        seed_files=list(from_file or ()),
        force=force,
        init_git=not no_git,
    )

    typer.echo(say("init_done", resolved_humor, root=result.paths.root))  # type: ignore[arg-type]
    if result.created_files:
        typer.echo(f"Created {len(result.created_files)} file(s).")
    if result.seeded_files:
        typer.echo(f"Seeded {len(result.seeded_files)} reference file(s) into core/imports/.")
    if result.skipped_files:
        typer.echo(
            f"Preserved {len(result.skipped_files)} existing file(s) (use --force to overwrite)."
        )
    if result.git_initialized:
        typer.echo(
            "Initialized local Git repository (.index/, .env, cache, inbox, cursors ignored)."
        )
    for warning in result.warnings:
        typer.echo(f"Warning: {warning}", err=True)
