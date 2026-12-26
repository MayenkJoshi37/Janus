"""Path-scoped Git operations for the ~/.janus/ brain (graceful if git is unavailable)."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class GitResult:
    ok: bool
    stdout: str
    stderr: str
    returncode: int


class GitOps:
    """Runs safe, non-destructive Git commands scoped to a Janus brain root."""

    def __init__(self, root: Path) -> None:
        self.root = root

    @staticmethod
    def available() -> bool:
        return shutil.which("git") is not None

    def is_repo(self) -> bool:
        return self.available() and (self.root / ".git").exists()

    def _run(self, args: Sequence[str], *, timeout: int = 15) -> GitResult:
        if not self.available():
            return GitResult(ok=False, stdout="", stderr="git not found on PATH", returncode=127)
        try:
            proc = subprocess.run(
                ["git", *args],
                cwd=self.root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return GitResult(ok=False, stdout="", stderr=str(exc), returncode=1)
        return GitResult(
            ok=proc.returncode == 0,
            stdout=proc.stdout,
            stderr=proc.stderr,
            returncode=proc.returncode,
        )

    def status_porcelain(self) -> GitResult:
        return self._run(["status", "--porcelain"])

    def diff(self, *, rev: str | None = None, paths: Sequence[str] | None = None) -> GitResult:
        args = ["diff"]
        if rev:
            args.append(rev)
        if paths:
            args.extend(["--", *paths])
        return self._run(args)

    def log(self, *, limit: int = 10) -> GitResult:
        return self._run(["log", f"-n{limit}", "--oneline"])

    def commit_paths(self, rel_paths: Sequence[str], message: str) -> str | None:
        """Stage and commit *only* the specified relative paths (never sweeps unrelated edits).

        Returns the short commit SHA if a commit was created, or ``None`` if there were no
        changes among ``rel_paths`` or Git is unavailable.
        """
        if not self.is_repo():
            return None
        unique_paths = list(dict.fromkeys(p.replace("\\", "/") for p in rel_paths if p.strip()))
        if not unique_paths:
            return None

        add_res = self._run(["add", "--", *unique_paths])
        if not add_res.ok:
            raise RuntimeError(f"git add failed: {add_res.stderr.strip()}")

        # Only check staged diff for these exact paths so unrelated staged changes aren't swept in.
        diff_res = self._run(["diff", "--cached", "--quiet", "--", *unique_paths])
        if diff_res.returncode == 0:
            return None

        commit_res = self._run(["commit", "-m", message, "--", *unique_paths])
        if not commit_res.ok:
            raise RuntimeError(f"git commit failed: {commit_res.stderr.strip()}")

        sha_res = self._run(["rev-parse", "--short", "HEAD"])
        return sha_res.stdout.strip() if sha_res.ok else "committed"

    def revert(self, ref: str = "HEAD") -> GitResult:
        """Safely revert a commit without rewriting history."""
        if not self.is_repo():
            return GitResult(ok=False, stdout="", stderr="Not a Git repository", returncode=1)
        return self._run(["revert", "--no-edit", ref])
