"""Collector JSON v1 delta contract (stdin request / stdout response)."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from janus_wake.core.paths import normalize_text, utc_now

DELTA_SCHEMA_VERSION = "1"

DeltaOp = Literal["upsert", "resolve", "delete"]
CollectorHealth = Literal["ok", "partial", "error"]


def _normalize_ws(value: str) -> str:
    return " ".join(normalize_text(value).split())


class CollectorRequest(BaseModel):
    """JSON payload passed to a collector plugin over stdin."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1"] = DELTA_SCHEMA_VERSION
    collector_id: str = Field(min_length=1, max_length=64)
    cursor: dict[str, Any] = Field(default_factory=dict)
    config: dict[str, Any] = Field(default_factory=dict)
    now: datetime = Field(default_factory=utc_now)
    max_items: int = Field(default=100, ge=1, le=1000)


class DeltaItem(BaseModel):
    """Single normalized event emitted by any collector."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=256)
    op: DeltaOp = "upsert"
    kind: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=300)
    summary: str = Field(default="", max_length=4000)
    timestamp: datetime
    dedup_hash: str | None = None
    url: str | None = Field(default=None, max_length=2000)
    author: str | None = Field(default=None, max_length=200)
    project: str | None = Field(default=None, max_length=120)
    tags: list[str] = Field(default_factory=list)
    priority_hint: int = Field(default=3, ge=1, le=5)
    raw_ref: str | None = Field(default=None, max_length=500)
    metadata: dict[str, Any] = Field(default_factory=dict)

    def compute_dedup_hash(self) -> str:
        """Compute a deterministic hash over semantic fields (ignores fetch/DTSTAMP churn)."""
        canonical = {
            "id": self.id,
            "op": self.op,
            "kind": self.kind,
            "title": _normalize_ws(self.title),
            "summary": _normalize_ws(self.summary),
            "url": self.url or "",
            "author": self.author or "",
            "project": self.project or "",
            "tags": sorted(set(self.tags)),
        }
        encoded = json.dumps(canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    @model_validator(mode="after")
    def ensure_dedup_hash(self) -> DeltaItem:
        if not self.dedup_hash:
            self.dedup_hash = self.compute_dedup_hash()
        return self


class CollectorResponse(BaseModel):
    """JSON envelope emitted by a collector plugin to stdout."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1"] = DELTA_SCHEMA_VERSION
    collector_id: str = Field(min_length=1, max_length=64)
    emitted_at: datetime = Field(default_factory=utc_now)
    health: CollectorHealth = "ok"
    next_cursor: dict[str, Any] | None = None
    items: list[DeltaItem] = Field(default_factory=list)
    error: str | None = None

    @model_validator(mode="after")
    def validate_health_error(self) -> CollectorResponse:
        if self.health == "error" and not self.error:
            raise ValueError("CollectorResponse with health='error' must include an error message")
        return self
