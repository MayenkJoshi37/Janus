"""Deterministic noise filtering, salience scoring, and semantic deduplication."""

from __future__ import annotations

import re
from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict, Field

from janus_wake.models.delta import DeltaItem

_DEFAULT_BOT_AUTHORS = frozenset(
    {
        "dependabot",
        "dependabot[bot]",
        "renovate",
        "renovate[bot]",
        "github-actions",
        "github-actions[bot]",
        "codecov",
        "codecov[bot]",
    }
)
_HIGH_SIGNAL_TAGS = frozenset({"review-requested", "assigned", "mention", "urgent", "direct"})
_LOW_SIGNAL_TAGS = frozenset({"bulk", "newsletter", "automated", "bot", "noise"})


class NoiseFilterConfig(BaseModel):
    """Per-collector or global deterministic noise-gate settings."""

    model_config = ConfigDict(extra="ignore")

    ignore_bots: bool = True
    ignore_authors: list[str] = Field(default_factory=list)
    ignore_projects: list[str] = Field(default_factory=list)
    ignore_tags: list[str] = Field(default_factory=list)
    ignore_title_patterns: list[str] = Field(default_factory=list)

    def _compiled_title_patterns(self) -> list[re.Pattern[str]]:
        return [re.compile(pat, re.IGNORECASE) for pat in self.ignore_title_patterns]

    def match_noise(self, item: DeltaItem) -> str | None:
        """Return a short reason string if ``item`` should be dropped as noise, else ``None``."""
        author_lower = (item.author or "").strip().lower()
        if author_lower:
            if self.ignore_bots and (
                author_lower in _DEFAULT_BOT_AUTHORS or author_lower.endswith("[bot]")
            ):
                return f"bot author: {item.author}"
            if author_lower in {a.strip().lower() for a in self.ignore_authors}:
                return f"ignored author: {item.author}"

        if item.project:
            ignored_projects = {p.strip().lower() for p in self.ignore_projects}
            if item.project.strip().lower() in ignored_projects:
                return f"ignored project: {item.project}"

        item_tags = {t.strip().lower() for t in item.tags}
        ignored_tags = {t.strip().lower() for t in self.ignore_tags}
        hit_tags = sorted(item_tags & ignored_tags)
        if hit_tags:
            return f"ignored tag: {hit_tags[0]}"

        for pattern in self._compiled_title_patterns():
            if pattern.search(item.title):
                return f"matched ignore pattern: {pattern.pattern}"

        return None


def compute_salience(item: DeltaItem) -> int:
    """Compute a deterministic 0..100 salience score without invoking any LLM."""
    score = item.priority_hint * 15  # 15..75 baseline
    if item.op == "resolve":
        score += 15  # Closing completed loops is always high-signal.
    elif item.op == "delete":
        score += 5

    tags_lower = {t.strip().lower() for t in item.tags}
    if tags_lower & _HIGH_SIGNAL_TAGS:
        score += 20
    if tags_lower & _LOW_SIGNAL_TAGS:
        score -= 25

    if item.kind == "manual_note":
        score += 15

    return max(0, min(100, score))


def filter_and_dedup(
    items: Iterable[DeltaItem],
    *,
    seen_hashes: set[str],
    noise_config: NoiseFilterConfig | None = None,
) -> tuple[list[DeltaItem], list[tuple[DeltaItem, str]], int]:
    """Partition emitted items into ``(accepted, dropped_noise, duplicate_count)``."""
    cfg = noise_config or NoiseFilterConfig()
    accepted: list[DeltaItem] = []
    dropped_noise: list[tuple[DeltaItem, str]] = []
    duplicates = 0
    batch_seen: set[str] = set()

    for item in items:
        digest = item.dedup_hash or item.compute_dedup_hash()
        if digest in seen_hashes or digest in batch_seen:
            duplicates += 1
            continue

        reason = cfg.match_noise(item)
        if reason is not None:
            dropped_noise.append((item, reason))
            batch_seen.add(digest)
            continue

        batch_seen.add(digest)
        accepted.append(item)

    return accepted, dropped_noise, duplicates
