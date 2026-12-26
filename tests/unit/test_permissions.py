"""Unit tests for code-enforced write tiers, path containment, and security audit."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from janus_wake.core.config import CollectorConfig, JanusConfig, PermissionsConfig
from janus_wake.core.permissions import PermissionDeniedError, PermissionGuard


def _make_guard(tmp_path: Path, perms: PermissionsConfig | None = None) -> PermissionGuard:
    root = tmp_path / ".janus"
    (root / "core").mkdir(parents=True)
    (root / "memory" / "semantic").mkdir(parents=True)
    (root / "memory" / "proposals").mkdir(parents=True)
    (root / "state" / "inbox").mkdir(parents=True)
    (root / "state" / "ledger" / "active").mkdir(parents=True)
    return PermissionGuard(root, perms or PermissionsConfig())


def test_wake_agent_can_write_allowed_memory_and_proposals(tmp_path: Path) -> None:
    guard = _make_guard(tmp_path)
    resolved = guard.check_write("wake_agent", "memory/semantic/fact.md", byte_length=128)
    assert resolved == guard.root / "memory" / "semantic" / "fact.md"

    proposal = guard.check_write("wake_agent", "memory/proposals/update-identity.md")
    assert proposal == guard.root / "memory" / "proposals" / "update-identity.md"


@pytest.mark.parametrize(
    "actor,target",
    [
        ("wake_agent", "core/identity.md"),
        ("wake_agent", "CORE/identity.md" if os.name == "nt" else "core/preferences.md"),
        ("wake_agent", "janus.yaml"),
        ("wake_agent", "permissions.yaml"),
        ("wake_agent", ".env"),
        ("wake_agent", ".git/config"),
        ("mcp_agent", "core/identity.md"),
        ("mcp_agent", "memory/semantic/should-fail.md"),
        ("collector_runner", "core/identity.md"),
        ("collector_runner", "memory/semantic/should-fail.md"),
        ("collector_runner", "state/ledger/active/item.md"),
    ],
)
def test_non_human_actors_blocked_from_disallowed_paths(
    tmp_path: Path, actor: str, target: str
) -> None:
    guard = _make_guard(tmp_path)
    with pytest.raises(PermissionDeniedError):
        guard.check_write(actor, target)  # type: ignore[arg-type]


def test_hard_protected_core_survives_misconfigured_yaml(tmp_path: Path) -> None:
    bad_perms = PermissionsConfig(
        read_only_paths=[],
        agent_writable_paths=["core", "memory/semantic"],
    )
    guard = _make_guard(tmp_path, bad_perms)
    with pytest.raises(PermissionDeniedError):
        guard.check_write("wake_agent", "core/identity.md")

    findings = guard.audit()
    assert any(f.code == "protected_path_in_writable_list" for f in findings)


@pytest.mark.parametrize(
    "bad_path",
    [
        "../outside.md",
        "memory/semantic/../../core/identity.md",
        "memory/semantic/CON.md",
        "memory/semantic/evil.md:ads",
        "memory/semantic/trailing. ",
        "memory/semantic/null\x00.md",
    ],
)
def test_traversal_and_windows_hazards_blocked(tmp_path: Path, bad_path: str) -> None:
    guard = _make_guard(tmp_path)
    with pytest.raises(PermissionDeniedError):
        guard.check_write("wake_agent", bad_path)


def test_symlink_escape_blocked(tmp_path: Path) -> None:
    guard = _make_guard(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    link = guard.root / "memory" / "semantic" / "escape"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("OS does not permit creating symlinks without elevated privilege")

    with pytest.raises(PermissionDeniedError):
        guard.check_write("wake_agent", "memory/semantic/escape/pwn.md")


def test_byte_limit_enforced_for_agents(tmp_path: Path) -> None:
    guard = _make_guard(tmp_path, PermissionsConfig(max_write_bytes=1024))
    with pytest.raises(PermissionDeniedError):
        guard.check_write("wake_agent", "memory/semantic/big.md", byte_length=2048)


def test_audit_detects_secrets_in_config(tmp_path: Path) -> None:
    guard = _make_guard(tmp_path)
    cfg = JanusConfig(
        collectors={
            "cal": CollectorConfig(enabled=True, options={"ics_url": "https://example.com/a.ics"})
        }
    )
    findings = guard.audit(
        config=cfg,
        config_text="api_key: sk-1234567890abcdefghijklmnop\n",
    )
    codes = {f.code for f in findings}
    assert "secret_in_config" in codes
    assert "secret_like_collector_option" in codes
