"""Strict structured-output contracts for Loop 2 (background wake) reasoning."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from janus_wake.core.paths import utc_now, validate_filename_component
from janus_wake.models.ledger import ExecutionTier, LedgerStatus
from janus_wake.models.memory import ProposalFrontmatter


class _StrictWakeModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AppendEpisodicOp(_StrictWakeModel):
    op: Literal["append_episodic"] = "append_episodic"
    date: date
    heading: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=8000)
    source_delta_ids: list[str] = Field(default_factory=list)


class UpsertSemanticOp(_StrictWakeModel):
    op: Literal["upsert_semantic"] = "upsert_semantic"
    slug: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=200)
    project: str | None = Field(default=None, max_length=120)
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    tags: list[str] = Field(default_factory=list)
    content: str = Field(min_length=1, max_length=8000)
    source_delta_ids: list[str] = Field(default_factory=list)

    @field_validator("slug")
    @classmethod
    def check_slug_safe(cls, value: str) -> str:
        return validate_filename_component(value, max_length=80)


class ProposeCoreDiffOp(_StrictWakeModel):
    op: Literal["propose_core_diff"] = "propose_core_diff"
    target_path: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=500)
    proposed_patch: str = Field(min_length=1, max_length=8000)
    source_delta_ids: list[str] = Field(default_factory=list)

    @field_validator("target_path")
    @classmethod
    def validate_core_target(cls, value: str) -> str:
        return ProposalFrontmatter.check_target_inside_core(value)


class UpdateLedgerOp(_StrictWakeModel):
    op: Literal["update_ledger"] = "update_ledger"
    id: str | None = Field(default=None, max_length=64)
    title: str = Field(min_length=1, max_length=300)
    status: LedgerStatus = "active"
    priority: int = Field(default=3, ge=1, le=5)
    tier: ExecutionTier = "tier_2_handoff"
    action_type: str | None = Field(default=None, max_length=80)
    project: str | None = Field(default=None, max_length=120)
    source: str = Field(default="wake", max_length=64)
    source_id: str | None = Field(default=None, max_length=256)
    tags: list[str] = Field(default_factory=list)
    summary: str = Field(default="", max_length=4000)


WakeOperation = Annotated[
    AppendEpisodicOp | UpsertSemanticOp | ProposeCoreDiffOp | UpdateLedgerOp,
    Field(discriminator="op"),
]


class WakePlan(_StrictWakeModel):
    """Typed plan returned by the wake LLM; executed deterministically by Python."""

    summary: str = Field(default="", max_length=2000)
    operations: list[WakeOperation] = Field(default_factory=list)


class TokenUsageRecord(_StrictWakeModel):
    timestamp: datetime = Field(default_factory=utc_now)
    provider: str = "none"
    model: str = "none"
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    estimated_saved_tokens: int = Field(default=0, ge=0)
    short_circuited: bool = False


class WakeRunSummary(_StrictWakeModel):
    started_at: datetime = Field(default_factory=utc_now)
    deltas_considered: int = Field(default=0, ge=0)
    operations_applied: int = Field(default=0, ge=0)
    operations_rejected: int = Field(default=0, ge=0)
    short_circuited: bool = False
    usage: TokenUsageRecord = Field(default_factory=TokenUsageRecord)
    notes: list[str] = Field(default_factory=list)
