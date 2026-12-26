"""Strict Pydantic v2 schemas for janus.yaml and permissions.yaml."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from janus_wake.core.locking import atomic_write_text

_HHMM_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_QUIET_HOURS_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d-(?:[01]\d|2[0-3]):[0-5]\d$")

HumorMode = Literal["off", "subtle", "dry"]
WakeMode = Literal["schedule", "interval"]
LLMProvider = Literal["ollama", "openai", "anthropic", "gemini"]
CollectorType = Literal["builtin", "external"]


def _validate_hhmm(value: str) -> str:
    if not _HHMM_RE.match(value):
        raise ValueError(f"Expected HH:MM 24-hour time, got {value!r}")
    return value


def _validate_quiet_hours(value: str | None) -> str | None:
    if value is None:
        return None
    if not _QUIET_HOURS_RE.match(value):
        raise ValueError(f"Expected HH:MM-HH:MM quiet hours range, got {value!r}")
    return value


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class UserMeta(_StrictModel):
    name: str = ""
    timezone: str = "UTC"


class WakeConfig(_StrictModel):
    mode: WakeMode = "schedule"
    times: list[str] = Field(default_factory=lambda: ["09:00", "13:00", "17:00", "21:00"])
    every_hours: float = Field(default=4.0, ge=0.5, le=24.0)
    quiet_hours: str | None = "23:00-07:30"
    cooldown_minutes: int = Field(default=30, ge=1, le=360)
    max_wake_tokens: int = Field(default=6000, ge=500, le=200_000)
    max_daily_tokens: int = Field(default=40_000, ge=1000, le=2_000_000)

    @field_validator("times")
    @classmethod
    def check_times(cls, values: list[str]) -> list[str]:
        if not values:
            raise ValueError("wake.times must contain at least one HH:MM entry")
        validated = sorted({_validate_hhmm(v) for v in values})
        return validated

    @field_validator("quiet_hours")
    @classmethod
    def check_quiet_hours(cls, value: str | None) -> str | None:
        return _validate_quiet_hours(value)


class LLMConfig(_StrictModel):
    provider: LLMProvider = "ollama"
    model: str = "gemma4:e4b-it-qat"
    base_url: str | None = None
    api_key_ref: str | None = None
    num_ctx: int | None = Field(default=8192, ge=512, le=131_072)
    temperature: float = Field(default=0.1, ge=0.0, le=1.5)
    timeout_seconds: int = Field(default=90, ge=5, le=600)


class GitConfig(_StrictModel):
    auto_commit: bool = True
    commit_prefix: str = "janus(wake)"


class NotificationConfig(_StrictModel):
    enabled: bool = True
    quiet_hours: str | None = "23:00-07:30"
    click_to_launch: bool = False
    digest_only: bool = True

    @field_validator("quiet_hours")
    @classmethod
    def check_quiet_hours(cls, value: str | None) -> str | None:
        return _validate_quiet_hours(value)


class CollectorConfig(_StrictModel):
    enabled: bool = False
    type: CollectorType = "builtin"
    command: list[str] | None = None
    interval_minutes: int = Field(default=15, ge=1, le=1440)
    timeout_seconds: int = Field(default=30, ge=1, le=300)
    max_output_bytes: int = Field(default=2_000_000, ge=1024, le=20_000_000)
    secret_env: dict[str, str] = Field(default_factory=dict)
    options: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_external_command(self) -> CollectorConfig:
        if self.type == "external" and not self.command:
            raise ValueError("External collectors must specify a non-empty command list")
        return self


class ActionConfig(_StrictModel):
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str | None = None
    smtp_from: str | None = None
    smtp_password_ref: str = "SMTP_PASSWORD"
    smtp_use_tls: bool = True
    handoff_command: list[str] | None = None
    handoff_clipboard: bool = True
    snooze_default_hours: int = Field(default=4, ge=1, le=720)
    auto_commit_actions: bool = True

    @field_validator("smtp_username", "smtp_from")
    @classmethod
    def check_no_header_newlines(cls, value: str | None) -> str | None:
        if value is not None and ("\r" in value or "\n" in value):
            raise ValueError("SMTP header fields must not contain CR or LF characters")
        return value

    @field_validator("handoff_command")
    @classmethod
    def check_handoff_command(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if not value or not value[0].strip():
            raise ValueError("actions.handoff_command must specify a non-empty executable")
        return value


class JanusConfig(_StrictModel):
    schema_version: Literal["1"] = "1"
    user: UserMeta = Field(default_factory=UserMeta)
    humor: HumorMode = "subtle"
    wake: WakeConfig = Field(default_factory=WakeConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    git: GitConfig = Field(default_factory=GitConfig)
    notifications: NotificationConfig = Field(default_factory=NotificationConfig)
    actions: ActionConfig = Field(default_factory=ActionConfig)
    collectors: dict[str, CollectorConfig] = Field(default_factory=dict)


class PermissionsConfig(_StrictModel):
    schema_version: Literal["1"] = "1"
    read_only_paths: list[str] = Field(default_factory=lambda: ["core"])
    proposal_only_paths: list[str] = Field(default_factory=lambda: ["core"])
    agent_writable_paths: list[str] = Field(
        default_factory=lambda: [
            "memory/semantic",
            "memory/episodic",
            "memory/proposals",
            "state/ledger/active",
            "state/ledger/archive",
            "state/ledger.md",
            "state/BRIEFING.md",
        ]
    )
    mcp_writable_paths: list[str] = Field(
        default_factory=lambda: [
            "memory/proposals",
            "state/inbox",
            "state/ledger/active",
            "state/ledger/archive",
        ]
    )
    collector_writable_paths: list[str] = Field(
        default_factory=lambda: [
            "state/inbox",
            "state/cache",
            "state/cursors",
        ]
    )
    allowed_native_actions: list[str] = Field(default_factory=lambda: ["update_project_note"])
    max_writes_per_wake: int = Field(default=25, ge=1, le=200)
    max_write_bytes: int = Field(default=65_536, ge=256, le=2_000_000)


def _load_yaml_dict(path: Path) -> dict[str, Any]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"Expected YAML mapping in {path}, got {type(raw).__name__}")
    return raw


def _dump_yaml(model: BaseModel) -> str:
    return yaml.safe_dump(
        model.model_dump(mode="json"),
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    )


def load_config(path: Path) -> JanusConfig:
    """Load and strictly validate ``janus.yaml``."""
    return JanusConfig.model_validate(_load_yaml_dict(path))


def save_config(path: Path, config: JanusConfig) -> None:
    """Atomically write ``janus.yaml``."""
    atomic_write_text(path, _dump_yaml(config))


def load_permissions(path: Path) -> PermissionsConfig:
    """Load and strictly validate ``permissions.yaml``."""
    return PermissionsConfig.model_validate(_load_yaml_dict(path))


def save_permissions(path: Path, permissions: PermissionsConfig) -> None:
    """Atomically write ``permissions.yaml``."""
    atomic_write_text(path, _dump_yaml(permissions))
