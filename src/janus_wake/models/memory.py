"""YAML frontmatter schemas for memory/ and projects/ Markdown files."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from janus_wake.core.paths import generate_id, utc_now, validate_filename_component


class _FrontmatterBase(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EpisodicFrontmatter(_FrontmatterBase):
    kind: Literal["episodic"] = "episodic"
    date: date
    compacted: bool = False
    sources: list[str] = Field(default_factory=list)
    updated_at: datetime = Field(default_factory=utc_now)


class SemanticFrontmatter(_FrontmatterBase):
    kind: Literal["semantic"] = "semantic"
    id: str = Field(default_factory=generate_id)
    title: str = Field(min_length=1, max_length=200)
    project: str | None = Field(default=None, max_length=120)
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    tags: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    updated_at: datetime = Field(default_factory=utc_now)


class ProposalFrontmatter(_FrontmatterBase):
    kind: Literal["proposal"] = "proposal"
    id: str = Field(default_factory=generate_id)
    target_path: str = Field(min_length=1, max_length=200)
    status: Literal["pending", "approved", "rejected"] = "pending"
    reason: str = Field(min_length=1, max_length=500)
    source_delta_ids: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)

    @field_validator("target_path")
    @classmethod
    def check_target_inside_core(cls, value: str) -> str:
        normalized = value.strip().replace("\\", "/").lstrip("/")
        parts = PurePosixPath(normalized).parts
        if len(parts) < 2 or parts[0].lower() != "core":
            raise ValueError(f"Proposal target_path must live under 'core/', got {value!r}")
        for segment in parts:
            if segment in {".", ".."}:
                raise ValueError(f"Proposal target_path cannot contain traversal: {value!r}")
            validate_filename_component(segment)
        return "/".join(parts)


class ProjectFrontmatter(_FrontmatterBase):
    kind: Literal["project"] = "project"
    name: str = Field(min_length=1, max_length=120)
    status: Literal["active", "paused", "archived"] = "active"
    repos: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    updated_at: datetime = Field(default_factory=utc_now)
