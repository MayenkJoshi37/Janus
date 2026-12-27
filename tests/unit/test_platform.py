"""Unit tests for scheduler XML/plist/systemd generation, quiet hours, URI guard, and pause."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from janus_wake.cli.app import app
from janus_wake.core.config import JanusConfig, save_config
from janus_wake.core.locking import atomic_write_json
from janus_wake.core.paths import JanusPaths, generate_id
from janus_wake.engine.triggers import check_scheduled_wake_guard, pause_for, resume
from janus_wake.engine.wake import run_wake
from janus_wake.models.delta import DeltaItem
from janus_wake.platform.notify.base import is_within_quiet_hours, parse_protocol_uri
from janus_wake.platform.scheduler.base import build_task_specs
from janus_wake.platform.scheduler.linux import build_systemd_units
from janus_wake.platform.scheduler.macos import build_launchd_plist
from janus_wake.platform.scheduler.windows import build_task_xml


def test_windows_macos_linux_scheduler_specs(tmp_path: Path) -> None:
    cfg = JanusConfig()
    collect_spec, wake_spec = build_task_specs(cfg, tmp_path / ".janus")

    win_xml = build_task_xml(wake_spec)
    assert "<LogonType>InteractiveToken</LogonType>" in win_xml
    assert "<StartWhenAvailable>true</StartWhenAvailable>" in win_xml
    assert "<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>" in win_xml
    assert "2026-01-01T09:00:00" in win_xml
    assert "--scheduled" in win_xml

    plist_bytes = build_launchd_plist("com.janus.wake", wake_spec)
    assert b"StartCalendarInterval" in plist_bytes

    svc, tmr = build_systemd_units("janus-collect", collect_spec)
    assert "ExecStart=" in svc
    assert "OnUnitActiveSec=" in tmr


def test_quiet_hours_overnight_and_daytime() -> None:
    assert is_within_quiet_hours("23:00-07:30", datetime(2026, 12, 26, 23, 30)) is True
    assert is_within_quiet_hours("23:00-07:30", datetime(2026, 12, 27, 6, 0)) is True
    assert is_within_quiet_hours("23:00-07:30", datetime(2026, 12, 27, 12, 0)) is False
    assert is_within_quiet_hours("09:00-17:00", datetime(2026, 12, 27, 10, 0)) is True
    assert is_within_quiet_hours("09:00-17:00", datetime(2026, 12, 27, 18, 0)) is False
    assert is_within_quiet_hours(None, datetime(2026, 12, 27, 2, 0)) is False


def test_protocol_uri_strict_allowlist() -> None:
    assert parse_protocol_uri("janus://triage") == ("triage", None)
    uid = generate_id()
    assert parse_protocol_uri(f"janus://triage/{uid}") == ("triage", uid)

    for bad in (
        "https://example.com",
        "janus://exec/whoami",
        "janus://triage;whoami",
        "janus://triage/../../etc/passwd",
        "janus://triage/not-a-valid-ulid",
    ):
        with pytest.raises(ValueError):
            parse_protocol_uri(bad)


def test_touch_grass_pause_skips_scheduled_wake(tmp_path: Path) -> None:
    paths = JanusPaths(root=tmp_path / ".janus")
    paths.ensure_layout()
    cfg = JanusConfig()
    cfg.wake.quiet_hours = None
    save_config(paths.config_file, cfg)

    now = datetime(2026, 12, 26, 14, 0, tzinfo=UTC)
    atomic_write_json(
        paths.inbox_dir / "d1.json",
        DeltaItem(id="d1", kind="manual_note", title="Ping", timestamp=now).model_dump(mode="json"),
    )

    until = pause_for(paths, hours=24, now=now)
    assert until == now + timedelta(hours=24)
    guard_reason = check_scheduled_wake_guard(paths, cfg, now=now + timedelta(hours=1))
    assert guard_reason is not None and guard_reason.startswith("paused_until:")

    outcome = run_wake(paths, config=cfg, respect_guards=True, now=now + timedelta(hours=1))
    assert outcome.summary.short_circuited is True
    assert (paths.inbox_dir / "d1.json").exists()

    assert resume(paths) is True
    assert check_scheduled_wake_guard(paths, cfg, now=now + timedelta(hours=1)) is None

    cli = CliRunner()
    res_p = cli.invoke(app, ["touch-grass", "--home", str(paths.root), "--hours", "12"])
    assert res_p.exit_code == 0
    res_r = cli.invoke(app, ["touch-grass", "--home", str(paths.root), "--resume"])
    assert res_r.exit_code == 0


@pytest.mark.parametrize(
    "cmd",
    [
        ["protocol"],
        ["schedule"],
        ["schedule", "preview"],
        ["notifications"],
        ["notifications", "register-handler"],
        ["triage"],
        ["init"],
        ["collector"],
        ["wake"],
    ],
)
def test_cli_help_commands_exit_zero_without_markup_error(cmd: list[str]) -> None:
    cli = CliRunner()
    res = cli.invoke(app, [*cmd, "--help"])
    assert res.exit_code == 0, res.output
    assert "Usage:" in res.output
