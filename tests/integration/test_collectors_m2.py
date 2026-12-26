"""Integration tests for CollectorRunner using a real non-Python (PowerShell) plugin."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from janus_wake.cli.app import app
from janus_wake.collectors.runner import CollectorRunner
from janus_wake.core.config import CollectorConfig, JanusConfig, save_config
from janus_wake.core.paths import JanusPaths
from janus_wake.core.secrets import SecretStore
from janus_wake.storage.cursor_store import CursorStore

_PS_BIN = shutil.which("powershell")
_FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "fake_collector.ps1"

pytestmark = pytest.mark.skipif(
    _PS_BIN is None or not _FIXTURE.exists(),
    reason="PowerShell fixture unavailable",
)


def _ps_cmd(mode: str) -> list[str]:
    assert _PS_BIN is not None
    return [
        _PS_BIN,
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(_FIXTURE),
        "-Mode",
        mode,
    ]


def test_external_powershell_collector_round_trip_and_dedup(tmp_path: Path) -> None:
    paths = JanusPaths(root=tmp_path / ".janus")
    paths.ensure_layout()
    cfg = JanusConfig(
        collectors={
            "ps-demo": CollectorConfig(
                enabled=True,
                type="external",
                command=_ps_cmd("ok"),
                timeout_seconds=15,
            )
        }
    )
    runner = CollectorRunner(paths, cfg)

    res1 = runner.run_one("ps-demo")
    assert res1.health == "ok", res1.error
    assert res1.accepted == 1
    assert res1.cursor_advanced is True
    assert CursorStore(paths.cursors_dir).load("ps-demo") == {"seq": 1}
    assert len(list(paths.inbox_dir.glob("*.json"))) == 1

    # Second run sees cursor seq=1, emits 0 items, advances cursor to seq=2.
    res2 = runner.run_one("ps-demo")
    assert res2.health == "ok"
    assert res2.accepted == 0
    assert CursorStore(paths.cursors_dir).load("ps-demo") == {"seq": 2}
    assert len(list(paths.inbox_dir.glob("*.json"))) == 1


@pytest.mark.parametrize(
    "mode",
    ["crash", "bad_json", "wrong_id", "error", "timeout", "oversize"],
)
def test_failing_external_plugin_never_poisons_inbox_or_advances_cursor(
    tmp_path: Path, mode: str
) -> None:
    paths = JanusPaths(root=tmp_path / ".janus")
    paths.ensure_layout()
    cursors = CursorStore(paths.cursors_dir)
    cursors.save("ps-bad", {"seq": 7})

    cfg = JanusConfig(
        collectors={
            "ps-bad": CollectorConfig(
                enabled=True,
                type="external",
                command=_ps_cmd(mode),
                timeout_seconds=2 if mode == "timeout" else 15,
                max_output_bytes=1024 if mode == "oversize" else 2_000_000,
            )
        }
    )
    result = CollectorRunner(paths, cfg).run_one("ps-bad")
    assert result.health == "error"
    assert result.cursor_advanced is False
    assert result.accepted == 0
    assert list(paths.inbox_dir.glob("*.json")) == []
    assert cursors.load("ps-bad") == {"seq": 7}


def test_external_collector_secret_env_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UNRELATED_SECRET", "must-never-leak")
    paths = JanusPaths(root=tmp_path / ".janus")
    paths.ensure_layout()
    secrets = SecretStore(paths.env_file, use_keyring=False, allow_process_env=False)
    secrets.set("MY_PLUGIN_KEY", "scoped-token-value", prefer_keyring=False)

    cfg = JanusConfig(
        collectors={
            "ps-env": CollectorConfig(
                enabled=True,
                type="external",
                command=_ps_cmd("check_env"),
                secret_env={"PLUGIN_TOKEN": "MY_PLUGIN_KEY"},
                timeout_seconds=15,
            )
        }
    )
    res = CollectorRunner(paths, cfg, secrets=secrets).run_one("ps-env")
    assert res.health == "ok", res.error
    written = list(paths.inbox_dir.glob("*.json"))
    assert len(written) == 1
    body = written[0].read_text(encoding="utf-8")
    assert "allowed=True leaked=False" in body
    assert "scoped-token-value" not in body
    assert os.environ.get("UNRELATED_SECRET") == "must-never-leak"


def test_cli_collect_workflow(tmp_path: Path) -> None:
    home = tmp_path / ".janus"
    cli = CliRunner()
    assert (
        cli.invoke(app, ["init", "--home", str(home), "--no-git", "--non-interactive"]).exit_code
        == 0
    )
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("# Hello\nFirst.\n", encoding="utf-8")

    assert cli.invoke(app, ["collector", "enable", "notes", "--home", str(home)]).exit_code == 0
    paths = JanusPaths(root=home)
    from janus_wake.core.config import load_config

    cfg = load_config(paths.config_file)
    cfg.collectors["notes"].options = {"folders": [str(vault)], "emit_existing_on_first_run": True}
    save_config(paths.config_file, cfg)

    res = cli.invoke(app, ["collect", "--home", str(home)])
    assert res.exit_code == 0, res.output
    assert "+1 accepted" in res.output

    # Second run -> 0 new deltas.
    res2 = cli.invoke(app, ["collect", "--home", str(home)])
    assert res2.exit_code == 0
    assert "+0 accepted" in res2.output

    health = cli.invoke(app, ["collector", "health", "--home", str(home)])
    assert health.exit_code == 0
    assert "[ok] notes" in health.output
