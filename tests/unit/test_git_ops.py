"""Unit tests for path-scoped GitOps."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from janus_wake.storage.git_ops import GitOps

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def _init_repo(root: Path) -> GitOps:
    subprocess.run(["git", "init", "-b", "main", str(root)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(root), "config", "user.name", "Janus Test"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(root), "config", "user.email", "test@example.local"],
        check=True,
        capture_output=True,
    )
    return GitOps(root)


def test_commit_paths_does_not_sweep_manual_core_edits(tmp_path: Path) -> None:
    root = tmp_path / "brain"
    (root / "core").mkdir(parents=True)
    (root / "memory").mkdir(parents=True)
    identity = root / "core" / "identity.md"
    identity.write_text("# v1\n", encoding="utf-8")

    git = _init_repo(root)
    first_sha = git.commit_paths(["core/identity.md"], "init identity")
    assert first_sha is not None

    # User makes an uncommitted edit in core/ while Janus writes to memory/
    identity.write_text("# v2 uncommitted human edit\n", encoding="utf-8")
    mem_file = root / "memory" / "fact.md"
    mem_file.write_text("learned fact\n", encoding="utf-8")

    wake_sha = git.commit_paths(["memory/fact.md"], "janus(wake): +1 fact")
    assert wake_sha is not None
    assert wake_sha != first_sha

    # core/identity.md MUST still be uncommitted!
    status = git.status_porcelain()
    assert "core/identity.md" in status.stdout
    assert "memory/fact.md" not in status.stdout

    # Reverting the wake commit restores memory/ cleanly without touching core/
    revert_res = git.revert(wake_sha)
    assert revert_res.ok, revert_res.stderr
    assert not mem_file.exists()
    assert identity.read_text(encoding="utf-8") == "# v2 uncommitted human edit\n"
