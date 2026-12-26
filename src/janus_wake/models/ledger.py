"""Open-loop ledger item schema (one Markdown+YAML file per item)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from janus_wake.core.paths import generate_id, utc_now

LedgerStatus = Literal["active", "snoozed", "backlog", "done", "dismissed"]
ExecutionTier = Literal["tier_1_native", "tier_2_handoff", "tier_3_escalate"]

CLOSED_STATUSES: frozenset[str] = frozenset({"done", "dismissed"})
GRAVEYARD_BACKLOG_THRESHOLD = 3


class LedgerItem(BaseModel):
    """Canonical representation of an open loop in ``state/ledger/{active,archive}/<id>.md``.

    Priority scale: 1 (low) to 5 (critical/urgent).
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    id: str = Field(default_factory=generate_id, min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=300)
    status: LedgerStatus = "active"
    priority: int = Field(default=3, ge=1, le=5)
    tier: ExecutionTier = "tier_2_handoff"
    action_type: str | None = Field(default=None, max_length=80)
    project: str | None = Field(default=None, max_length=120)
    source: str = Field(default="manual", max_length=64)
    source_id: str | None = Field(default=None, max_length=256)
    snoozed_until: datetime | None = None
    backlog_count: int = Field(default=0, ge=0)
    graveyard_candidate: bool = False
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    closed_at: datetime | None = None
    handoff_ref: str | None = Field(default=None, max_length=256)
    idempotency_key: str | None = Field(default=None, max_length=128)
    tags: list[str] = Field(default_factory=list)
    body: str = ""

    @model_validator(mode="after")
    def enforce_invariants(self) -> LedgerItem:
        if self.backlog_count >= GRAVEYARD_BACKLOG_THRESHOLD and not self.graveyard_candidate:
            object.__setattr__(self, "graveyard_candidate", True)
        if self.status in CLOSED_STATUSES and self.closed_at is None:
            object.__setattr__(self, "closed_at", self.updated_at)
        if self.status != "snoozed" and self.snoozed_until is not None:
            object.__setattr__(self, "snoozed_until", None)
        return self

    def move_to_backlog(self, *, now: datetime | None = None) -> LedgerItem:
        """Return updated copy demoted to backlog, auto-flagging graveyard candidates at 3x."""
        ts = now or utc_now()
        new_count = self.backlog_count + 1
        return self.model_copy(
            update={
                "status": "backlog",
                "snoozed_until": None,
                "backlog_count": new_count,
                "graveyard_candidate": new_count >= GRAVEYARD_BACKLOG_THRESHOLD,
                "updated_at": ts,
            }
        )

    def snooze_until(self, wake_at: datetime, *, now: datetime | None = None) -> LedgerItem:
        ts = now or utc_now()
        return self.model_copy(
            update={
                "status": "snoozed",
                "snoozed_until": wake_at,
                "updated_at": ts,
            }
        )

    def close(
        self,
        status: Literal["done", "dismissed"] = "done",
        *,
        now: datetime | None = None,
    ) -> LedgerItem:
        ts = now or utc_now()
        return self.model_copy(
            update={
                "status": status,
                "snoozed_until": None,
                "closed_at": ts,
                "updated_at": ts,
            }
        )
