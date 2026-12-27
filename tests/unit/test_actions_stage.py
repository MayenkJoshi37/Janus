"""Unit tests for 2-stage action staging, precondition checks, idempotency, and locking."""

from __future__ import annotations

import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from janus_wake.actions.native import GhCommentResponse
from janus_wake.actions.stage import (
    action_record_filename,
    check_preconditions,
    execute_staged_action,
    stage_action,
)
from janus_wake.core.config import ActionConfig, GitConfig, JanusConfig, PermissionsConfig
from janus_wake.core.locking import LockTimeoutError, file_lock
from janus_wake.core.paths import JanusPaths
from janus_wake.core.permissions import PermissionDeniedError
from janus_wake.core.secrets import SecretStore
from janus_wake.models.actions import StagedAction
from janus_wake.models.ledger import LedgerItem
from janus_wake.storage import ledger_store as ledger_store_mod
from janus_wake.storage.git_ops import GitOps
from janus_wake.storage.ledger_store import LedgerStore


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


def test_stage_action_has_zero_side_effects(tmp_path: Path) -> None:
    paths = _setup_brain(tmp_path)
    store = LedgerStore(paths)
    item = LedgerItem(
        title="Update project status",
        project="Janus",
        action_type="update_project_note",
        body="Stage only test",
    )
    store.save(item)

    staged = stage_action(paths, item.id)
    assert staged.tier == "tier_1_native"
    assert staged.action_type == "update_project_note"
    assert staged.target == "projects/janus.md"
    assert list(paths.actions_dir.glob("*")) == []
    assert list(paths.handoffs_dir.glob("*")) == []
    assert not (paths.projects_dir / "janus.md").exists()
    reloaded = store.get(item.id)
    assert reloaded is not None
    assert reloaded.status == "active"
    assert reloaded.idempotency_key is None


def test_stage_action_rejects_tier_1_override_on_tier_3_allows_tier_2(tmp_path: Path) -> None:
    paths = _setup_brain(tmp_path)
    store = LedgerStore(paths)
    perms = PermissionsConfig(allowed_native_actions=["update_project_note"])

    risky = LedgerItem(
        title="Delete customer database",
        action_type="update_project_note",
        body="Drop old records",
    )
    store.save(risky)

    with pytest.raises(PermissionDeniedError):
        stage_action(paths, risky.id, override_tier="tier_1_native", permissions=perms)

    handoff_staged = stage_action(
        paths, risky.id, override_tier="tier_2_handoff", permissions=perms
    )
    assert handoff_staged.tier == "tier_2_handoff"
    assert handoff_staged.override_tier == "tier_2_handoff"


def test_execute_aborts_precondition_failed_when_stale_or_closed(tmp_path: Path) -> None:
    paths = _setup_brain(tmp_path)
    store = LedgerStore(paths)
    item = LedgerItem(
        title="Note update",
        project="Janus",
        action_type="update_project_note",
        body="First body",
    )
    store.save(item)
    staged = stage_action(paths, item.id)

    # Mutate updated_at on disk after staging.
    later = item.updated_at + timedelta(seconds=30)
    store.save(item.model_copy(update={"updated_at": later, "body": "Modified"}))

    res_stale = execute_staged_action(paths, staged)
    assert res_stale.ok is False
    assert res_stale.status == "precondition_failed"
    assert not (paths.projects_dir / "janus.md").exists()

    # Now stage fresh and close item before execution.
    staged2 = stage_action(paths, item.id)
    store.close(item.id, status="dismissed")
    res_closed = execute_staged_action(paths, staged2)
    assert res_closed.ok is False
    assert res_closed.status == "precondition_failed"
    assert not (paths.projects_dir / "janus.md").exists()


def test_tier_3_returns_escalated_without_burning_idempotency_key(tmp_path: Path) -> None:
    paths = _setup_brain(tmp_path)
    store = LedgerStore(paths)
    item = LedgerItem(title="Force push main", body="git push --force")
    store.save(item)

    staged_t3 = stage_action(paths, item.id)
    assert staged_t3.tier == "tier_3_escalate"

    res = execute_staged_action(paths, staged_t3)
    assert res.ok is False
    assert res.status == "escalated"
    assert not (paths.actions_dir / action_record_filename(staged_t3.idempotency_key)).exists()

    # Item can still be overridden with [H] Tier 2 handoff afterwards.
    staged_h = stage_action(paths, item.id, override_tier="tier_2_handoff")
    res_h = execute_staged_action(paths, staged_h, clipboard_fn=lambda _: True)
    assert res_h.ok is True
    assert res_h.status == "handoff_dispatched"


def test_idempotency_prevents_duplicate_side_effects_for_tier_1_and_tier_2(
    tmp_path: Path,
) -> None:
    paths = _setup_brain(tmp_path)
    store = LedgerStore(paths)
    perms = PermissionsConfig(allowed_native_actions=["github_comment"])
    secrets = SecretStore(paths.env_file, use_keyring=False, allow_process_env=False)

    # Tier 1 duplicate check
    gh_item = LedgerItem(
        title="Comment on PR",
        action_type="github_comment",
        source_id="gh:acme:acme/janus#5",
        body="Approved!",
    )
    store.save(gh_item)
    staged_gh = stage_action(paths, gh_item.id, permissions=perms)

    gh_calls = 0

    def gh_runner(*_args: Any) -> GhCommentResponse:
        nonlocal gh_calls
        gh_calls += 1
        return GhCommentResponse(ok=True, status_code=201)

    res1 = execute_staged_action(
        paths, staged_gh, permissions=perms, secrets=secrets, gh_runner=gh_runner
    )
    assert res1.ok is True
    assert res1.status == "executed"
    assert gh_calls == 1

    res2 = execute_staged_action(
        paths, staged_gh, permissions=perms, secrets=secrets, gh_runner=gh_runner
    )
    assert res2.ok is True
    assert res2.status == "skipped_duplicate"
    assert gh_calls == 1

    # Tier 2 duplicate check
    t2_item = LedgerItem(title="Design API", body="Draft endpoints")
    store.save(t2_item)
    staged_t2 = stage_action(paths, t2_item.id)
    clip_calls = 0

    def clip_fn(_text: str) -> bool:
        nonlocal clip_calls
        clip_calls += 1
        return True

    r_t2_1 = execute_staged_action(paths, staged_t2, clipboard_fn=clip_fn)
    assert r_t2_1.ok is True
    assert r_t2_1.status == "handoff_dispatched"
    assert clip_calls == 1

    r_t2_2 = execute_staged_action(paths, staged_t2, clipboard_fn=clip_fn)
    assert r_t2_2.ok is True
    assert r_t2_2.status == "skipped_duplicate"
    assert clip_calls == 1


def test_transient_failed_allows_retry_without_skipped_duplicate(tmp_path: Path) -> None:
    paths = _setup_brain(tmp_path)
    store = LedgerStore(paths)
    perms = PermissionsConfig(allowed_native_actions=["github_comment"])
    secrets = SecretStore(paths.env_file, use_keyring=False, allow_process_env=False)

    item = LedgerItem(
        title="Comment retry",
        action_type="github_comment",
        source_id="acme/janus#11",
        body="Retryable comment",
    )
    store.save(item)
    staged = stage_action(paths, item.id, permissions=perms)

    attempts = 0

    def flaky_runner(*_args: Any) -> GhCommentResponse:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return GhCommentResponse(ok=False, status_code=503, error="Temporary 503")
        return GhCommentResponse(ok=True, status_code=201)

    res_fail = execute_staged_action(
        paths, staged, permissions=perms, secrets=secrets, gh_runner=flaky_runner
    )
    assert res_fail.ok is False
    assert res_fail.status == "failed"

    # Retry with the exact same StagedAction succeeds instead of returning skipped_duplicate.
    res_ok = execute_staged_action(
        paths, staged, permissions=perms, secrets=secrets, gh_runner=flaky_runner
    )
    assert res_ok.ok is True
    assert res_ok.status == "executed"
    assert attempts == 2


def test_handoff_override_isolation_does_not_block_subsequent_tier_1(tmp_path: Path) -> None:
    paths = _setup_brain(tmp_path)
    store = LedgerStore(paths)
    perms = PermissionsConfig(allowed_native_actions=["update_project_note"])
    item = LedgerItem(
        title="Add architecture note",
        project="Janus",
        action_type="update_project_note",
        body="Documented action staging.",
    )
    store.save(item)

    # User triggers [H] Tier 2 handoff override first.
    staged_h1 = stage_action(paths, item.id, override_tier="tier_2_handoff", permissions=perms)
    res_h1 = execute_staged_action(paths, staged_h1, permissions=perms, clipboard_fn=lambda _: True)
    assert res_h1.ok is True
    assert res_h1.status == "handoff_dispatched"

    after_h = store.get(item.id)
    assert after_h is not None
    assert after_h.handoff_ref is not None
    assert after_h.idempotency_key is None
    assert after_h.status == "active"

    # Pressing [H] a second time skips duplicate.
    staged_h2 = stage_action(paths, item.id, override_tier="tier_2_handoff", permissions=perms)
    assert staged_h2.idempotency_key == staged_h1.idempotency_key
    res_h2 = execute_staged_action(paths, staged_h2, permissions=perms, clipboard_fn=lambda _: True)
    assert res_h2.ok is True
    assert res_h2.status == "skipped_duplicate"

    # Subsequent [A] Tier 1 execution on the same item still executes cleanly!
    staged_a = stage_action(paths, item.id, permissions=perms)
    assert staged_a.tier == "tier_1_native"
    assert staged_a.idempotency_key != staged_h1.idempotency_key
    res_a = execute_staged_action(paths, staged_a, permissions=perms)
    assert res_a.ok is True
    assert res_a.status == "executed"
    assert (paths.projects_dir / "janus.md").exists()
    closed = store.get(item.id)
    assert closed is not None
    assert closed.status == "done"


def test_ledger_save_acquire_lock_false_works_inside_file_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _setup_brain(tmp_path)
    store = LedgerStore(paths)
    item = LedgerItem(title="Lock test", body="Ensure no deadlock on Windows")
    store.save(item)

    real_file_lock = file_lock
    monkeypatch.setattr(
        ledger_store_mod,
        "file_lock",
        lambda lock_path: real_file_lock(lock_path, timeout=0.05, poll_interval=0.01),
    )

    with real_file_lock(paths.lock_file, timeout=1.0):
        with pytest.raises(LockTimeoutError):
            store.save(item.model_copy(update={"title": "Should timeout"}), acquire_lock=True)
        saved = store.save(item.model_copy(update={"title": "Succeeds"}), acquire_lock=False)
        assert saved.exists()


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_execute_staged_action_git_commit_active_to_archive_and_ignores_runtime_dirs(
    tmp_path: Path,
) -> None:
    paths = _setup_brain(tmp_path)
    paths.identity_file.write_text("# v1\n", encoding="utf-8")
    git = _init_git_repo(paths.root)
    git.commit_paths(["core/identity.md", ".gitignore"], "init brain")

    store = LedgerStore(paths)
    item = LedgerItem(
        title="Ship M6",
        project="Janus",
        action_type="update_project_note",
        body="M6 shipped.",
    )
    active_path = store.save(item)
    active_rel = active_path.relative_to(paths.root).as_posix()
    git.commit_paths([active_rel, "state/ledger.md"], "seed active item")

    # Dirty unrelated file must stay untouched in git status.
    paths.identity_file.write_text("# v2 uncommitted\n", encoding="utf-8")

    cfg = JanusConfig(
        git=GitConfig(auto_commit=True),
        actions=ActionConfig(auto_commit_actions=True),
    )
    staged = stage_action(paths, item.id, config=cfg)
    res = execute_staged_action(
        paths,
        staged,
        config=cfg,
        now=datetime(2026, 12, 26, 12, 0, tzinfo=UTC),
    )
    assert res.ok is True
    assert res.status == "executed"
    assert res.commit_sha is not None

    # Verify active item moved to archive cleanly and committed files exclude state/actions/.
    assert not active_path.exists()
    archive_path = paths.ledger_archive_dir / f"{item.id}.md"
    assert archive_path.exists()

    show_files = git._run(["show", "--name-only", "--format=", res.commit_sha]).stdout
    assert "projects/janus.md" in show_files
    assert f"state/ledger/archive/{item.id}.md" in show_files
    assert "state/actions/" not in show_files
    assert "state/handoffs/" not in show_files

    status_out = git.status_porcelain().stdout
    assert "core/identity.md" in status_out
    assert active_rel not in status_out
    assert "state/actions/" not in status_out


def test_case_sensitive_custom_idempotency_keys_isolated_on_windows(tmp_path: Path) -> None:
    paths = _setup_brain(tmp_path)
    store = LedgerStore(paths)
    perms = PermissionsConfig(allowed_native_actions=["github_comment"])
    secrets = SecretStore(paths.env_file, use_keyring=False, allow_process_env=False)

    fname_upper = action_record_filename("act-CustomKey")
    fname_lower = action_record_filename("act-customkey")
    assert fname_upper.startswith("act-h-")
    assert fname_lower.startswith("act-h-")
    assert fname_upper != fname_lower

    item1 = LedgerItem(
        title="Comment 1",
        action_type="github_comment",
        source_id="acme/janus#21",
        body="First comment",
    )
    item2 = LedgerItem(
        title="Comment 2",
        action_type="github_comment",
        source_id="acme/janus#22",
        body="Second comment",
    )
    store.save(item1)
    store.save(item2)

    canonical_key = f"act-{item1.id}-0123456789abcdef"
    assert action_record_filename(canonical_key) == f"{canonical_key}.json"

    calls = 0

    def gh_runner(*_args: Any) -> GhCommentResponse:
        nonlocal calls
        calls += 1
        return GhCommentResponse(ok=True, status_code=201)

    staged1 = stage_action(
        paths, item1.id, idempotency_key="act-CustomKey", permissions=perms
    )
    staged2 = stage_action(
        paths, item2.id, idempotency_key="act-customkey", permissions=perms
    )

    res1 = execute_staged_action(
        paths, staged1, permissions=perms, secrets=secrets, gh_runner=gh_runner
    )
    res2 = execute_staged_action(
        paths, staged2, permissions=perms, secrets=secrets, gh_runner=gh_runner
    )
    assert res1.ok is True
    assert res1.status == "executed"
    assert res2.ok is True
    assert res2.status == "executed"
    assert calls == 2


@pytest.mark.parametrize(
    "case",
    ["risk_keyword_forged", "explicit_tier3_forged", "mutated_same_updated_at"],
)
def test_stage3_rejects_tier1_native_when_item_classifies_as_tier3(
    tmp_path: Path, case: str
) -> None:
    paths = _setup_brain(tmp_path)
    store = LedgerStore(paths)
    perms = PermissionsConfig(allowed_native_actions=["update_project_note"])

    if case == "risk_keyword_forged":
        item = LedgerItem(
            title="Delete production table",
            project="Janus",
            action_type="update_project_note",
            body="Drop stale rows",
        )
        store.save(item)
        staged = StagedAction(
            item_id=item.id,
            tier="tier_1_native",
            action_type="update_project_note",
            idempotency_key=f"act-{item.id}-0123456789abcdef",
            item_updated_at=item.updated_at,
            item_status=item.status,
            target="projects/janus.md",
            parameters={"content": "Update"},
        )
    elif case == "explicit_tier3_forged":
        item = LedgerItem(
            title="Routine sync",
            project="Janus",
            action_type="update_project_note",
            tier="tier_3_escalate",
            body="Benign title but explicit tier 3",
        )
        store.save(item)
        staged = StagedAction(
            item_id=item.id,
            tier="tier_1_native",
            action_type="update_project_note",
            idempotency_key=f"act-{item.id}-fedcba9876543210",
            item_updated_at=item.updated_at,
            item_status=item.status,
            target="projects/janus.md",
            parameters={"content": "Update"},
        )
    else:
        item = LedgerItem(
            title="Add release note",
            project="Janus",
            action_type="update_project_note",
            body="Safe initially",
        )
        store.save(item)
        staged = stage_action(paths, item.id, permissions=perms)
        assert staged.tier == "tier_1_native"
        # Mutate item on disk with identical updated_at so it now classifies as Tier 3.
        store.save(
            item.model_copy(
                update={
                    "title": "Delete production database",
                    "body": "Drop all tables",
                }
            )
        )

    pre_ok, failures = check_preconditions(paths, staged, permissions=perms)
    assert pre_ok is False
    assert any("Tier 3" in msg for msg in failures)

    res = execute_staged_action(paths, staged, permissions=perms)
    assert res.ok is False
    assert res.status == "escalated"
    assert list(paths.actions_dir.glob("*.json")) == []
    assert not (paths.projects_dir / "janus.md").exists()
    reloaded = store.get(item.id)
    assert reloaded is not None
    assert reloaded.status == "active"

    # Explicit [H] Tier 2 handoff override on the same Tier 3 item still succeeds.
    handoff_staged = stage_action(
        paths, item.id, override_tier="tier_2_handoff", permissions=perms
    )
    handoff_res = execute_staged_action(
        paths, handoff_staged, permissions=perms, clipboard_fn=lambda _: True
    )
    assert handoff_res.ok is True
    assert handoff_res.status == "handoff_dispatched"


def test_stage3_stale_or_closed_tier3_reports_precondition_failed_before_escalated(
    tmp_path: Path,
) -> None:
    paths = _setup_brain(tmp_path)
    store = LedgerStore(paths)
    perms = PermissionsConfig(allowed_native_actions=["update_project_note"])
    item = LedgerItem(
        title="Delete production table",
        project="Janus",
        action_type="update_project_note",
        body="Drop stale rows",
    )
    store.save(item)
    forged = StagedAction(
        item_id=item.id,
        tier="tier_1_native",
        action_type="update_project_note",
        idempotency_key=f"act-{item.id}-1111222233334444",
        item_updated_at=item.updated_at - timedelta(seconds=10),
        item_status=item.status,
        target="projects/janus.md",
        parameters={"content": "Update"},
    )
    res_stale = execute_staged_action(paths, forged, permissions=perms)
    assert res_stale.ok is False
    assert res_stale.status == "precondition_failed"

    store.close(item.id, status="dismissed")
    forged_closed = forged.model_copy(update={"item_updated_at": item.updated_at})
    res_closed = execute_staged_action(paths, forged_closed, permissions=perms)
    assert res_closed.ok is False
    assert res_closed.status == "precondition_failed"
