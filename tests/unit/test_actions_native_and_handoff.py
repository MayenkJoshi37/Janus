"""Unit tests for Tier 1 native executors and Tier 2 handoff bundles."""

from __future__ import annotations

import shutil
import smtplib
import subprocess
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import pytest

from janus_wake.actions.handoff import (
    build_handoff_bundle,
    copy_to_clipboard,
    dispatch_handoff,
)
from janus_wake.actions.native import (
    GhCommentResponse,
    execute_github_comment,
    execute_smtp_send,
    execute_update_project_note,
)
from janus_wake.core.config import ActionConfig, JanusConfig, PermissionsConfig, save_config
from janus_wake.core.paths import JanusPaths
from janus_wake.core.permissions import PermissionDeniedError
from janus_wake.core.persona import say
from janus_wake.core.secrets import SecretStore
from janus_wake.models.ledger import LedgerItem
from janus_wake.storage.brain_fs import BrainFS, parse_frontmatter
from janus_wake.storage.git_ops import GitOps
from janus_wake.storage.index_db import IndexDB


def _setup_brain(tmp_path: Path) -> JanusPaths:
    paths = JanusPaths(root=tmp_path / ".janus")
    paths.ensure_layout()
    return paths


def _init_git_repo(root: Path) -> GitOps:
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


# ---------------------------------------------------------------------------
# execute_update_project_note
# ---------------------------------------------------------------------------


def test_update_project_note_create_append_preserves_frontmatter_and_index(
    tmp_path: Path,
) -> None:
    paths = _setup_brain(tmp_path)
    ts1 = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    item1 = LedgerItem(
        title="Define M6 schema",
        project="Janus Core",
        action_type="update_project_note",
        body="Added StagedAction and ActionExecutionRecord models.",
    )

    res1 = execute_update_project_note(paths, item1, git_auto_commit=False, now=ts1)
    assert res1.ok is True
    assert res1.modified_rel_paths == ["projects/janus-core.md"]

    note_path = paths.projects_dir / "janus-core.md"
    assert note_path.exists()
    meta1, body1 = parse_frontmatter(note_path.read_text(encoding="utf-8"))
    assert meta1["kind"] == "project"
    assert meta1["name"] == "Janus Core"
    assert "2026-12-26 — Define M6 schema" in body1
    assert "StagedAction" in body1

    # IndexDB was rebuilt and finds the new project note.
    hits = IndexDB(paths.index_db_file).search("StagedAction", kind="project")
    assert len(hits) == 1

    # Second call appends and preserves existing frontmatter fields.
    BrainFS(paths).write_markdown(
        "human",
        "projects/janus-core.md",
        {**meta1, "owner": "mayenk", "status": "active"},
        body1,
    )
    ts2 = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    item2 = LedgerItem(
        title="Wire TUI",
        project="Janus Core",
        action_type="update_project_note",
        body="Connected Textual Pilot tests.",
    )
    res2 = execute_update_project_note(paths, item2, git_auto_commit=False, now=ts2)
    assert res2.ok is True
    meta2, body2 = parse_frontmatter(note_path.read_text(encoding="utf-8"))
    assert meta2["owner"] == "mayenk"
    assert meta2["status"] == "active"
    assert "2026-12-26 — Define M6 schema" in body2
    assert "2026-12-27 — Wire TUI" in body2


def test_update_project_note_respects_permission_guard(tmp_path: Path) -> None:
    paths = _setup_brain(tmp_path)
    item = LedgerItem(title="Blocked note", project="Janus", action_type="update_project_note")
    perms = PermissionsConfig(allowed_native_actions=[])
    with pytest.raises(PermissionDeniedError):
        execute_update_project_note(paths, item, permissions=perms, git_auto_commit=False)
    assert not (paths.projects_dir / "janus.md").exists()


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_update_project_note_scoped_git_commit_ignores_dirty_files(tmp_path: Path) -> None:
    paths = _setup_brain(tmp_path)
    paths.identity_file.write_text("# v1\n", encoding="utf-8")
    git = _init_git_repo(paths.root)
    git.commit_paths(["core/identity.md"], "init core")

    # Unrelated dirty edit in core/ must NOT be swept into the action commit.
    paths.identity_file.write_text("# dirty local edit\n", encoding="utf-8")

    item = LedgerItem(
        title="Record release decision",
        project="Alpha",
        action_type="update_project_note",
        body="Release approved.",
    )
    res = execute_update_project_note(paths, item, git_auto_commit=True)
    assert res.ok is True
    assert res.commit_sha is not None

    status = git.status_porcelain().stdout
    assert "core/identity.md" in status
    assert "projects/alpha.md" not in status


# ---------------------------------------------------------------------------
# execute_github_comment
# ---------------------------------------------------------------------------


def test_github_comment_requires_permission(tmp_path: Path) -> None:
    paths = _setup_brain(tmp_path)
    item = LedgerItem(
        title="Comment",
        action_type="github_comment",
        source_id="gh:acme:acme/janus#7",
        body="LGTM",
    )
    with pytest.raises(PermissionDeniedError):
        execute_github_comment(paths, item, permissions=PermissionsConfig())


def test_github_comment_extracts_from_source_id_and_body_url(tmp_path: Path) -> None:
    paths = _setup_brain(tmp_path)
    perms = PermissionsConfig(allowed_native_actions=["github_comment"])
    secrets = SecretStore(paths.env_file, use_keyring=False, allow_process_env=False)
    secrets.set("GH_TOKEN", "ghp_supersecret_token_9999", prefer_keyring=False)

    calls: list[tuple[str, int, str, dict[str, str] | None, int]] = []

    def fake_runner(
        repo: str,
        issue_number: int,
        body: str,
        env_overrides: dict[str, str] | None,
        timeout: int,
    ) -> GhCommentResponse:
        calls.append((repo, issue_number, body, env_overrides, timeout))
        return GhCommentResponse(ok=True, status_code=201, body='{"id": 1}')

    item_src = LedgerItem(
        title="Reply on issue",
        action_type="github_comment",
        source_id="gh:work:octocat/hello-world#42",
        body="Fixed in latest commit.",
    )
    res1 = execute_github_comment(
        paths, item_src, permissions=perms, secrets=secrets, runner=fake_runner
    )
    assert res1.ok is True
    assert calls[-1][0] == "octocat/hello-world"
    assert calls[-1][1] == 42
    assert calls[-1][2] == "Fixed in latest commit."
    assert calls[-1][3] == {"GH_TOKEN": "ghp_supersecret_token_9999"}

    item_url = LedgerItem(
        title="Reply on PR",
        action_type="github_comment",
        body="Please review https://github.com/mayenk/janus/pull/17 before merge.",
    )
    res2 = execute_github_comment(
        paths, item_url, permissions=perms, secrets=secrets, runner=fake_runner
    )
    assert res2.ok is True
    assert calls[-1][0] == "mayenk/janus"
    assert calls[-1][1] == 17


@pytest.mark.parametrize(
    ("repo", "issue_number", "body"),
    [
        ("invalid-repo-no-slash", 1, "hello"),
        ("../escape/repo", 1, "hello"),
        ("owner/..", 1, "hello"),
        ("owner/repo", 0, "hello"),
        ("owner/repo", -5, "hello"),
        ("owner/repo", "abc", "hello"),
        ("owner/repo", 5, "   "),
    ],
)
def test_github_comment_validates_repo_issue_and_body(
    tmp_path: Path, repo: str, issue_number: Any, body: str
) -> None:
    paths = _setup_brain(tmp_path)
    perms = PermissionsConfig(allowed_native_actions=["github_comment"])
    secrets = SecretStore(paths.env_file, use_keyring=False, allow_process_env=False)
    item = LedgerItem(title="Bad GH comment", action_type="github_comment", body=body)
    with pytest.raises(ValueError):
        execute_github_comment(
            paths,
            item,
            repo=repo,
            issue_number=issue_number,
            body=body,
            permissions=perms,
            secrets=secrets,
            runner=lambda *_: GhCommentResponse(ok=True, status_code=200),
        )


def test_github_comment_redacts_gh_token_on_error(tmp_path: Path) -> None:
    paths = _setup_brain(tmp_path)
    perms = PermissionsConfig(allowed_native_actions=["github_comment"])
    token = "ghp_secret_value_1234567890"
    secrets = SecretStore(paths.env_file, use_keyring=False, allow_process_env=False)
    secrets.set("GH_TOKEN", token, prefer_keyring=False)

    item = LedgerItem(
        title="Fail comment",
        action_type="github_comment",
        source_id="owner/repo#9",
        body="Testing failure",
    )

    res_err = execute_github_comment(
        paths,
        item,
        permissions=perms,
        secrets=secrets,
        runner=lambda *_: GhCommentResponse(
            ok=False, status_code=401, error=f"Bad credentials using {token}"
        ),
    )
    assert res_err.ok is False
    assert res_err.error is not None
    assert token not in res_err.error
    assert "***REDACTED***" in res_err.error

    def raising_runner(*_args: Any) -> GhCommentResponse:
        raise RuntimeError(f"Transport failed with {token}")

    res_exc = execute_github_comment(
        paths, item, permissions=perms, secrets=secrets, runner=raising_runner
    )
    assert res_exc.ok is False
    assert res_exc.error is not None
    assert token not in res_exc.error
    assert "***REDACTED***" in res_exc.error


# ---------------------------------------------------------------------------
# execute_smtp_send
# ---------------------------------------------------------------------------


class _FakeSmtpClient:
    def __init__(self, *, fail_on_send: Exception | None = None) -> None:
        self.starttls_called = False
        self.login_args: tuple[str, str] | None = None
        self.sent_messages: list[EmailMessage] = []
        self.quit_called = False
        self.fail_on_send = fail_on_send

    def starttls(self) -> None:
        self.starttls_called = True

    def login(self, user: str, password: str) -> None:
        self.login_args = (user, password)

    def send_message(self, msg: EmailMessage) -> None:
        if self.fail_on_send is not None:
            raise self.fail_on_send
        self.sent_messages.append(msg)

    def quit(self) -> None:
        self.quit_called = True


def _smtp_config(*, port: int = 587, use_tls: bool = True) -> JanusConfig:
    return JanusConfig(
        actions=ActionConfig(
            smtp_host="smtp.example.local",
            smtp_port=port,
            smtp_username="janus@example.local",
            smtp_from="janus@example.local",
            smtp_password_ref="SMTP_PASSWORD",
            smtp_use_tls=use_tls,
        )
    )


def test_smtp_send_tls_and_ssl_modes_with_secret_store(tmp_path: Path) -> None:
    paths = _setup_brain(tmp_path)
    perms = PermissionsConfig(allowed_native_actions=["smtp_send"])
    secrets = SecretStore(paths.env_file, use_keyring=False, allow_process_env=False)
    secrets.set("SMTP_PASSWORD", "super-smtp-secret", prefer_keyring=False)

    item = LedgerItem(
        title="Weekly Update",
        action_type="smtp_send",
        body="To: alice@example.com\nSubject: Status Report\n\nAll tasks on track.",
    )

    # TLS mode (port 587)
    tls_clients: list[tuple[bool, _FakeSmtpClient]] = []

    def tls_factory(host: str, port: int, timeout: int, use_ssl: bool) -> _FakeSmtpClient:
        assert host == "smtp.example.local"
        assert port == 587
        assert timeout == 30
        client = _FakeSmtpClient()
        tls_clients.append((use_ssl, client))
        return client

    res_tls = execute_smtp_send(
        paths,
        item,
        config=_smtp_config(port=587, use_tls=True),
        permissions=perms,
        secrets=secrets,
        smtp_factory=tls_factory,
    )
    assert res_tls.ok is True
    use_ssl, client_tls = tls_clients[0]
    assert use_ssl is False
    assert client_tls.starttls_called is True
    assert client_tls.login_args == ("janus@example.local", "super-smtp-secret")
    assert client_tls.quit_called is True
    assert client_tls.sent_messages[0]["To"] == "alice@example.com"
    assert client_tls.sent_messages[0]["Subject"] == "Status Report"

    # SSL mode (port 465)
    ssl_clients: list[tuple[bool, _FakeSmtpClient]] = []

    def ssl_factory(host: str, port: int, timeout: int, use_ssl: bool) -> _FakeSmtpClient:
        assert port == 465
        client = _FakeSmtpClient()
        ssl_clients.append((use_ssl, client))
        return client

    res_ssl = execute_smtp_send(
        paths,
        item,
        config=_smtp_config(port=465, use_tls=True),
        permissions=perms,
        secrets=secrets,
        smtp_factory=ssl_factory,
    )
    assert res_ssl.ok is True
    use_ssl_flag, client_ssl = ssl_clients[0]
    assert use_ssl_flag is True
    assert client_ssl.starttls_called is False
    assert client_ssl.quit_called is True


@pytest.mark.parametrize(
    ("to_addr", "subject"),
    [
        ("alice@example.com\r\nBcc: attacker@evil.test", "Normal subject"),
        ("alice@example.com\nBcc: attacker@evil.test", "Normal subject"),
        ("alice@example.com", "Subject\r\nBcc: attacker@evil.test"),
        ("alice@example.com", "Subject\nInjected: header"),
        ("not-an-email", "Normal subject"),
    ],
)
def test_smtp_send_rejects_crlf_header_injection_and_bad_recipient(
    tmp_path: Path, to_addr: str, subject: str
) -> None:
    paths = _setup_brain(tmp_path)
    perms = PermissionsConfig(allowed_native_actions=["smtp_send"])
    secrets = SecretStore(paths.env_file, use_keyring=False, allow_process_env=False)
    secrets.set("SMTP_PASSWORD", "super-smtp-secret", prefer_keyring=False)
    item = LedgerItem(title="Mail", action_type="smtp_send", body="Hello body")

    with pytest.raises(ValueError):
        execute_smtp_send(
            paths,
            item,
            config=_smtp_config(),
            permissions=perms,
            secrets=secrets,
            to_addr=to_addr,
            subject=subject,
            body="Body text",
            smtp_factory=lambda *_: _FakeSmtpClient(),
        )


def test_smtp_send_redacts_password_on_error(tmp_path: Path) -> None:
    paths = _setup_brain(tmp_path)
    perms = PermissionsConfig(allowed_native_actions=["smtp_send"])
    secret_pw = "smtp-ultra-secret-password"
    secrets = SecretStore(paths.env_file, use_keyring=False, allow_process_env=False)
    secrets.set("SMTP_PASSWORD", secret_pw, prefer_keyring=False)
    item = LedgerItem(
        title="Mail",
        action_type="smtp_send",
        body="To: bob@example.com\n\nBody text",
    )

    failing_client = _FakeSmtpClient(
        fail_on_send=smtplib.SMTPException(f"Auth rejected for password={secret_pw}")
    )
    res = execute_smtp_send(
        paths,
        item,
        config=_smtp_config(),
        permissions=perms,
        secrets=secrets,
        smtp_factory=lambda *_: failing_client,
    )
    assert res.ok is False
    assert res.error is not None
    assert secret_pw not in res.error
    assert "***REDACTED***" in res.error
    assert failing_client.quit_called is True


# ---------------------------------------------------------------------------
# handoff.py
# ---------------------------------------------------------------------------


def test_build_handoff_bundle_aggregates_context_without_secrets_or_persona(
    tmp_path: Path,
) -> None:
    paths = _setup_brain(tmp_path)
    save_config(paths.config_file, JanusConfig(humor="dry"))

    # Plant secrets in .env (must NEVER appear in handoff bundle).
    secret_token = "SECRET_BUNDLE_LEAK_GUARD_999"
    SecretStore(paths.env_file, use_keyring=False, allow_process_env=False).set(
        "SMTP_PASSWORD", secret_token, prefer_keyring=False
    )

    # Plant project note, briefing, and episodic memory.
    fs = BrainFS(paths)
    fs.write_markdown(
        "human",
        "projects/alpha.md",
        {"kind": "project", "name": "Alpha"},
        "# Alpha\n\nArchitecture design notes for Alpha service.",
    )
    fs.write_text("system", "state/BRIEFING.md", "# Morning Briefing\nAlpha needs API refactor.\n")
    fs.write_text(
        "system",
        "memory/episodic/2026-12-26.md",
        "# 2026-12-26\n\n- Discussed Alpha queue decoupling.\n",
    )
    IndexDB(paths.index_db_file).rebuild_from_disk(paths)

    item = LedgerItem(
        title="Refactor Alpha gateway",
        project="Alpha",
        priority=4,
        tags=["arch"],
        body="Split gateway handler into pure functions.",
    )
    bundle = build_handoff_bundle(
        paths,
        item,
        extra_context="Keep backward compatibility.",
        now=datetime(2026, 12, 26, tzinfo=UTC),
    )

    assert "Refactor Alpha gateway" in bundle.markdown
    assert "Architecture design notes for Alpha service." in bundle.markdown
    assert "Morning Briefing" in bundle.markdown
    assert "Discussed Alpha queue decoupling." in bundle.markdown
    assert "Keep backward compatibility." in bundle.markdown
    assert bundle.payload["project_rel"] == "projects/alpha.md"
    assert len(bundle.payload["memory_hits"]) >= 1

    # Must not leak .env secrets or persona humor copy.
    assert secret_token not in bundle.markdown
    assert secret_token not in str(bundle.payload)
    dry_phrase = say("graveyard_prompt", "dry", count=3)
    assert dry_phrase not in bundle.markdown


def test_dispatch_handoff_writes_bundle_and_uses_injectable_clipboard_and_runner(
    tmp_path: Path,
) -> None:
    paths = _setup_brain(tmp_path)
    cfg = JanusConfig(
        actions=ActionConfig(
            handoff_command=["my-agent", "--context"],
            handoff_clipboard=True,
        )
    )
    item = LedgerItem(title="Implement feature X", body="Details here")

    copied_texts: list[str] = []
    ran_cmds: list[tuple[list[str], Path]] = []

    def fake_clipboard(text: str) -> bool:
        copied_texts.append(text)
        return True

    def fake_runner(cmd: list[str], bundle_path: Path, markdown: str) -> tuple[bool, str]:
        ran_cmds.append((cmd, bundle_path))
        assert "Implement feature X" in markdown
        return True, "dispatched"

    res = dispatch_handoff(
        paths,
        item,
        config=cfg,
        clipboard_fn=fake_clipboard,
        command_runner=fake_runner,
        now=datetime(2026, 12, 26, 9, 30, tzinfo=UTC),
    )
    assert res.ok is True
    assert res.handoff_ref.startswith("state/handoffs/")
    assert res.bundle_path.exists()
    assert res.clipboard_copied is True
    assert res.command_ran is True
    assert len(copied_texts) == 1
    assert ran_cmds == [(["my-agent", "--context"], res.bundle_path)]

    # Command failure still preserves written bundle and handoff_ref, returning ok=False.
    res_fail = dispatch_handoff(
        paths,
        item,
        config=cfg,
        clipboard_fn=lambda _: False,
        command_runner=lambda *_: (False, "nonzero exit"),
    )
    assert res_fail.ok is False
    assert res_fail.handoff_ref.startswith("state/handoffs/")
    assert res_fail.bundle_path.exists()
    assert "nonzero exit" in res_fail.message

    # copy_to_clipboard with injected function returning False.
    assert copy_to_clipboard("hello", clipboard_fn=lambda _: False) is False
