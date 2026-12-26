"""Data contracts for 2-stage / 3-tier action classification, staging, and execution."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from janus_wake.core.paths import generate_id, utc_now
from janus_wake.models.ledger import ExecutionTier, LedgerItem, LedgerStatus

NativeActionType = Literal["update_project_note", "github_comment", "smtp_send"]
ActionResultStatus = Literal[
    "executed",
    "handoff_dispatched",
    "escalated",
    "failed",
    "skipped_duplicate",
    "precondition_failed",
]


class ClassificationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tier: ExecutionTier
    action_type: str | None = None
    reason: str
    risk_flags: list[str] = Field(default_factory=list)
    requires_confirmation: bool = True


class StagedAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stage_id: str = Field(default_factory=generate_id)
    item_id: str
    tier: ExecutionTier
    action_type: str | None = None
    idempotency_key: str = Field(min_length=8, max_length=128)
    item_updated_at: datetime
    item_status: LedgerStatus
    target: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    preconditions: list[str] = Field(default_factory=list)
    staged_at: datetime = Field(default_factory=utc_now)
    override_tier: ExecutionTier | None = None


class ActionExecutionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: str
    stage_id: str
    item_id: str
    tier: ExecutionTier
    action_type: str | None = None
    status: Literal["executed", "handoff_dispatched", "escalated", "failed"]
    executed_at: datetime = Field(default_factory=utc_now)
    summary: str
    handoff_ref: str | None = None
    commit_sha: str | None = None
    error: str | None = None


class ActionExecutionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool
    status: ActionResultStatus
    item: LedgerItem | None = None
    record: ActionExecutionRecord | None = None
    message: str
    handoff_path: str | None = None
    clipboard_copied: bool = False
    commit_sha: str | None = None
