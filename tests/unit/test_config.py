"""Unit tests for strict YAML config & permissions models."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from janus_wake.core.config import (
    CollectorConfig,
    JanusConfig,
    PermissionsConfig,
    WakeConfig,
    load_config,
    load_permissions,
    save_config,
    save_permissions,
)


def test_default_config_round_trips(tmp_path: Path) -> None:
    cfg = JanusConfig()
    path = tmp_path / "janus.yaml"
    save_config(path, cfg)
    loaded = load_config(path)
    assert loaded == cfg
    assert loaded.wake.mode == "schedule"
    assert loaded.wake.times == ["09:00", "13:00", "17:00", "21:00"]
    assert loaded.git.auto_commit is True


def test_unknown_yaml_key_fails_loudly(tmp_path: Path) -> None:
    path = tmp_path / "janus.yaml"
    path.write_text("humor: dry\ntypo_key: true\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        load_config(path)


def test_wake_config_validates_times_and_quiet_hours() -> None:
    cfg = WakeConfig(times=["21:00", "09:00", "09:00"], quiet_hours="23:00-07:30")
    assert cfg.times == ["09:00", "21:00"]

    with pytest.raises(ValidationError):
        WakeConfig(times=["25:00"])

    with pytest.raises(ValidationError):
        WakeConfig(quiet_hours="23:00")


def test_external_collector_requires_command() -> None:
    with pytest.raises(ValidationError):
        CollectorConfig(enabled=True, type="external", command=None)

    cfg = CollectorConfig(enabled=True, type="external", command=["node", "plugin.js"])
    assert cfg.command == ["node", "plugin.js"]


def test_permissions_round_trip(tmp_path: Path) -> None:
    perms = PermissionsConfig()
    path = tmp_path / "permissions.yaml"
    save_permissions(path, perms)
    loaded = load_permissions(path)
    assert "core" in loaded.read_only_paths
    assert "memory/proposals" in loaded.agent_writable_paths
