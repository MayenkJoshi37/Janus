"""Unit tests for `janus init` onboarding, doc seeding, and Git initialization."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from janus_wake.cli import init_cmd
from janus_wake.cli.app import app
from janus_wake.core.config import load_config
from janus_wake.core.paths import JanusPaths

runner = CliRunner()


def test_init_non_interactive_with_md_seed_and_pdf_warning(tmp_path: Path) -> None:
    home = tmp_path / ".janus"
    seed_md = tmp_path / "resume.md"
    seed_md.write_text("# Jane Doe\r\nSystems engineer.\r\n", encoding="utf-8")
    seed_pdf = tmp_path / "resume.pdf"
    seed_pdf.write_bytes(b"%PDF-1.4 fake")

    result = runner.invoke(
        app,
        [
            "init",
            "--home",
            str(home),
            "--name",
            "Jane",
            "--focus",
            "Local-first tools",
            "--working-style",
            "Concise, direct, no fluff",
            "--projects",
            "Janus, Alpha App",
            "--humor",
            "off",
            "--extra",
            "Keep wake digests short; prefer Ollama offline.",
            "--from-file",
            str(seed_md),
            "--from-file",
            str(seed_pdf),
            "--non-interactive",
        ],
    )

    assert result.exit_code == 0, result.output
    paths = JanusPaths(root=home)
    assert paths.config_file.is_file()
    assert paths.permissions_file.is_file()
    assert paths.identity_file.is_file()
    assert paths.preferences_file.is_file()
    assert (paths.projects_dir / "janus.md").is_file()
    assert (paths.projects_dir / "alpha-app.md").is_file()
    assert (paths.core_imports_dir / "resume.md").is_file()
    assert not (paths.core_imports_dir / "resume.pdf").exists()
    assert (paths.root / ".git").is_dir()

    cfg = load_config(paths.config_file)
    assert cfg.user.name == "Jane"
    assert cfg.humor == "off"
    identity_text = paths.identity_file.read_text(encoding="utf-8")
    assert "resume.md" in identity_text
    assert "Keep wake digests short; prefer Ollama offline." in identity_text
    assert "resume.pdf" in result.output


def test_init_preserves_existing_files_without_force(tmp_path: Path) -> None:
    home = tmp_path / ".janus"
    runner.invoke(
        app,
        ["init", "--home", str(home), "--name", "Original", "--no-git", "--non-interactive"],
    )
    identity = home / "core" / "identity.md"
    identity.write_text("# Custom human note\n", encoding="utf-8")

    result = runner.invoke(
        app,
        ["init", "--home", str(home), "--name", "Overwritten", "--no-git", "--non-interactive"],
    )
    assert result.exit_code == 0
    assert identity.read_text(encoding="utf-8") == "# Custom human note\n"
    assert "Preserved" in result.output


def test_cli_version_flag() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert "janus-wake 0.1.0" in result.output


def test_init_cmd_docstring_and_interactive_six_questions(tmp_path: Path) -> None:
    assert init_cmd.__doc__ is not None
    assert "6-question" in init_cmd.__doc__
    assert "5-question" not in init_cmd.__doc__

    home = tmp_path / ".janus"
    result = runner.invoke(
        app,
        ["init", "--home", str(home), "--no-git"],
        input="Alice\nBackend tools\nShort bullets\nJanus\ndry\nKeep offline\n",
    )
    assert result.exit_code == 0, result.output
    for step in ("1/6", "2/6", "3/6", "4/6", "5/6", "6/6"):
        assert step in result.output

    cfg = load_config(home / "janus.yaml")
    assert cfg.user.name == "Alice"
    assert cfg.humor == "dry"
    identity_text = (home / "core" / "identity.md").read_text(encoding="utf-8")
    assert "Backend tools" in identity_text
    assert "Keep offline" in identity_text
    assert "Short bullets" in (home / "core" / "preferences.md").read_text(encoding="utf-8")
    assert (home / "projects" / "janus.md").is_file()
