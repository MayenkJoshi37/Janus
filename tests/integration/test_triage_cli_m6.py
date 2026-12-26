"""Integration tests for Milestone 6 CLI commands, config compatibility, and launcher."""

from __future__ import annotations

import subprocess
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from janus_wake.cli.app import app
from janus_wake.core.config import JanusConfig, LLMConfig, load_config
from janus_wake.core.paths import JanusPaths, utc_now
from janus_wake.core.persona import say
from janus_wake.models.ledger import LedgerItem
from janus_wake.platform.notify import windows as win_notify
from janus_wake.storage.ledger_store import LedgerStore

runner = CliRunner()


def _init_brain(tmp_path: Path, *, humor: str = "dry") -> JanusPaths:
    home = tmp_path / ".janus"
    res = runner.invoke(
        app,
        [
            "init",
            "--home",
            str(home),
            "--name",
            "Mayenk",
            "--projects",
            "Janus",
            "--humor",
            humor,
            "--no-git",
            "--non-interactive",
        ],
    )
    assert res.exit_code == 0, res.output
    return JanusPaths(root=home)


def test_default_llm_model_and_pre_m6_config_compatibility(tmp_path: Path) -> None:
    assert LLMConfig().model == "gemma4:e4b-it-qat"

    legacy_yaml = tmp_path / "janus.yaml"
    legacy_yaml.write_text(
        "\n".join(
            [
                "schema_version: '1'",
                "user:",
                "  name: Test",
                "  timezone: UTC",
                "humor: subtle",
                "llm:",
                "  provider: ollama",
                "  model: gemma4:e4b-it-qat",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    cfg = load_config(legacy_yaml)
    assert isinstance(cfg, JanusConfig)
    assert cfg.llm.model == "gemma4:e4b-it-qat"
    assert cfg.actions.snooze_default_hours == 4
    assert cfg.actions.handoff_clipboard is True
    assert cfg.actions.auto_commit_actions is True


def test_cli_procrastinate_backlog_snooze_report_and_missing(tmp_path: Path) -> None:
    paths = _init_brain(tmp_path, humor="dry")
    store = LedgerStore(paths)

    # Empty report mode prints honest_clean message.
    res_empty = runner.invoke(app, ["procrastinate", "--home", str(paths.root)])
    assert res_empty.exit_code == 0
    assert say("honest_clean", "dry") in res_empty.output

    # Missing ID exits 1.
    res_missing = runner.invoke(app, ["procrastinate", "NO_SUCH_ID", "--home", str(paths.root)])
    assert res_missing.exit_code == 1

    # Backlog 1x -> 2x -> 3x triggers graveyard prompt.
    item_b = LedgerItem(title="Refactor legacy script", priority=3, body="Later")
    item_s = LedgerItem(title="Check calendar invite", priority=4, body="Snooze me")
    store.save(item_b)
    store.save(item_s)

    for idx in range(1, 4):
        res_b = runner.invoke(app, ["procrastinate", item_b.id, "--home", str(paths.root)])
        assert res_b.exit_code == 0, res_b.output
        assert f"({idx}x)" in res_b.output
        if idx == 3:
            assert say("graveyard_prompt", "dry", count=3) in res_b.output

    # Snooze via --hours and --snooze.
    res_s1 = runner.invoke(
        app, ["procrastinate", item_s.id, "--home", str(paths.root), "--hours", "2.5"]
    )
    assert res_s1.exit_code == 0, res_s1.output
    reloaded_s = store.get(item_s.id)
    assert reloaded_s is not None and reloaded_s.status == "snoozed"
    assert reloaded_s.snoozed_until is not None

    res_s2 = runner.invoke(
        app, ["procrastinate", item_s.id, "--home", str(paths.root), "--snooze"]
    )
    assert res_s2.exit_code == 0

    # Report mode lists snoozed & graveyard items and next-step hints.
    res_report = runner.invoke(app, ["procrastinate", "--home", str(paths.root)])
    assert res_report.exit_code == 0
    assert "Snoozed items (1):" in res_report.output
    assert "Graveyard candidates (1):" in res_report.output
    assert "janus triage" in res_report.output


def test_cli_nuke_dry_run_yes_single_closed_missing_and_all_backlog(tmp_path: Path) -> None:
    paths = _init_brain(tmp_path, humor="subtle")
    store = LedgerStore(paths)

    grave = LedgerItem(
        title="Graveyard loop",
        priority=2,
        status="backlog",
        backlog_count=3,
        graveyard_candidate=True,
    )
    backlog_1x = LedgerItem(
        title="1x Backlog loop",
        priority=3,
        status="backlog",
        backlog_count=1,
    )
    single_active = LedgerItem(title="Single target", priority=4)
    already_done = LedgerItem(title="Already closed", priority=2).close("done")
    for it in (grave, backlog_1x, single_active, already_done):
        store.save(it)

    # Missing ID exits 1.
    res_missing = runner.invoke(app, ["nuke", "MISSING_ID", "--home", str(paths.root), "--yes"])
    assert res_missing.exit_code == 1

    # Already closed ID exits 0 cleanly.
    res_closed = runner.invoke(
        app, ["nuke", already_done.id, "--home", str(paths.root), "--yes"]
    )
    assert res_closed.exit_code == 0
    assert "already closed" in res_closed.output

    # Single ID with --yes dismisses it.
    res_single = runner.invoke(
        app, ["nuke", single_active.id, "--home", str(paths.root), "--yes"]
    )
    assert res_single.exit_code == 0
    reloaded_single = store.get(single_active.id)
    assert reloaded_single is not None and reloaded_single.status == "dismissed"

    # --dry-run previews graveyard item without mutating disk.
    res_dry = runner.invoke(app, ["nuke", "--home", str(paths.root), "--dry-run"])
    assert res_dry.exit_code == 0
    assert grave.id in res_dry.output
    assert backlog_1x.id not in res_dry.output
    reloaded_grave = store.get(grave.id)
    assert reloaded_grave is not None and reloaded_grave.status == "backlog"

    # --yes dismisses graveyard candidates, leaving 1x backlog item untouched.
    res_yes = runner.invoke(app, ["nuke", "--home", str(paths.root), "--yes"])
    assert res_yes.exit_code == 0
    reloaded_grave2 = store.get(grave.id)
    assert reloaded_grave2 is not None and reloaded_grave2.status == "dismissed"
    reloaded_b1 = store.get(backlog_1x.id)
    assert reloaded_b1 is not None and reloaded_b1.status == "backlog"

    # --all-backlog --yes dismisses remaining non-graveyard backlog items too.
    res_all = runner.invoke(
        app, ["nuke", "--home", str(paths.root), "--all-backlog", "--yes"]
    )
    assert res_all.exit_code == 0
    reloaded_b1_after = store.get(backlog_1x.id)
    assert reloaded_b1_after is not None and reloaded_b1_after.status == "dismissed"


def test_cli_status_honest_surfaces_all_categories_and_clean_state(tmp_path: Path) -> None:
    paths = _init_brain(tmp_path, humor="off")
    store = LedgerStore(paths)

    # Clean state prints honest_clean.
    res_clean = runner.invoke(app, ["status", "--home", str(paths.root), "--honest"])
    assert res_clean.exit_code == 0
    assert say("honest_clean", "off") in res_clean.output

    now = utc_now()
    stale = LedgerItem(
        title="Stale task",
        priority=4,
        created_at=now - timedelta(days=10),
        updated_at=now - timedelta(days=9),
    )
    due_snoozed = LedgerItem(
        title="Due snoozed task",
        priority=5,
        status="snoozed",
        snoozed_until=now - timedelta(hours=1),
    )
    backlog_1x = LedgerItem(
        title="Backlog 1x task",
        priority=3,
        status="backlog",
        backlog_count=1,
    )
    grave = LedgerItem(
        title="Graveyard 3x task",
        priority=2,
        status="backlog",
        backlog_count=3,
        graveyard_candidate=True,
    )
    for it in (stale, due_snoozed, backlog_1x, grave):
        store.save(it)

    res_honest = runner.invoke(app, ["status", "--home", str(paths.root), "--honest"])
    assert res_honest.exit_code == 0
    assert "Stale active loops (untouched 7+ days): 1" in res_honest.output
    assert "Due/overdue snoozed items: 1" in res_honest.output
    assert "Backlog items (1-2x deferred): 1" in res_honest.output
    assert "Graveyard candidates (3x+ backlog): 1" in res_honest.output
    assert "janus triage" in res_honest.output
    assert "janus nuke" in res_honest.output


def test_cli_triage_missing_or_closed_item_exits_1(tmp_path: Path) -> None:
    paths = _init_brain(tmp_path)
    store = LedgerStore(paths)
    closed = LedgerItem(title="Already finished").close("done")
    store.save(closed)

    res_missing = runner.invoke(
        app, ["triage", "--home", str(paths.root), "--item", "NONEXISTENT_ID"]
    )
    assert res_missing.exit_code == 1
    assert "not found" in res_missing.output.lower()

    res_closed = runner.invoke(
        app, ["triage", "--home", str(paths.root), "--item", closed.id]
    )
    assert res_closed.exit_code == 1
    assert "already closed" in res_closed.output.lower()


def test_launch_triage_terminal_passes_triage_and_optional_item(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spawned: list[list[str]] = []

    def fake_popen(cmd: list[str], **_kwargs: Any) -> object:
        spawned.append(cmd)
        return object()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    # Case 1: without Windows Terminal (`wt` absent), no item_id
    monkeypatch.setattr(win_notify.shutil, "which", lambda _name: None)
    assert win_notify.launch_triage_terminal() is True
    assert spawned[-1][-2:] == ["janus_wake.cli.app", "triage"]

    # Case 2: with Windows Terminal (`wt` present) and specific item_id
    monkeypatch.setattr(win_notify.shutil, "which", lambda name: "wt.exe" if name == "wt" else None)
    assert win_notify.launch_triage_terminal("01TESTITEMID00000000000000") is True
    assert spawned[-1][:2] == ["wt.exe", "new-tab"]
    assert spawned[-1][-4:] == [
        "janus_wake.cli.app",
        "triage",
        "--item",
        "01TESTITEMID00000000000000",
    ]
