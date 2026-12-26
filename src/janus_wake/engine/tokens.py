"""Fast local token estimator and persistent JSONL usage/savings ledger."""

from __future__ import annotations

import json
import math
from datetime import UTC, date
from pathlib import Path

from janus_wake.core.locking import file_lock
from janus_wake.core.paths import utc_now
from janus_wake.models.wake import TokenUsageRecord

# Slightly conservative chars-per-token heuristic so budgets hold without downloading tiktoken.
_CHARS_PER_TOKEN = 3.5


def estimate_tokens(text: str) -> int:
    """Estimate token count locally in O(n) with zero external downloads."""
    if not text:
        return 0
    return math.ceil(len(text) / _CHARS_PER_TOKEN)


def truncate_to_token_budget(
    text: str,
    max_tokens: int,
    *,
    suffix: str = "\n...[truncated]",
) -> str:
    """Hard-cap ``text`` to approximately ``max_tokens``."""
    if max_tokens <= 0:
        return ""
    if estimate_tokens(text) <= max_tokens:
        return text
    max_chars = int(max_tokens * _CHARS_PER_TOKEN)
    if max_chars <= len(suffix):
        return text[:max_chars]
    return text[: max_chars - len(suffix)].rstrip() + suffix


class TokenLedger:
    """Append-only JSONL ledger tracking real token spend and short-circuit savings."""

    def __init__(self, path: Path, lock_path: Path | None = None) -> None:
        self.path = path
        self.lock_path = lock_path or (path.parent / ".usage.lock")

    def record(self, entry: TokenUsageRecord) -> None:
        line = entry.model_dump_json() + "\n"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with file_lock(self.lock_path), self.path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)
            fh.flush()

    def read_all(self) -> list[TokenUsageRecord]:
        if not self.path.exists():
            return []
        entries: list[TokenUsageRecord] = []
        for raw_line in self.path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                entries.append(TokenUsageRecord.model_validate(json.loads(line)))
            except (ValueError, TypeError):
                continue
        return entries

    def daily_spent(self, day: date | None = None) -> int:
        target = day or utc_now().date()
        total = 0
        for entry in self.read_all():
            entry_day = (
                entry.timestamp.astimezone(UTC).date()
                if entry.timestamp.tzinfo is not None
                else entry.timestamp.date()
            )
            if entry_day == target:
                total += entry.input_tokens + entry.output_tokens
        return total

    def totals(self) -> dict[str, int]:
        total_in = 0
        total_out = 0
        total_saved = 0
        short_circuits = 0
        llm_wakes = 0
        for entry in self.read_all():
            total_in += entry.input_tokens
            total_out += entry.output_tokens
            total_saved += entry.estimated_saved_tokens
            if entry.short_circuited:
                short_circuits += 1
            elif entry.input_tokens > 0 or entry.output_tokens > 0:
                llm_wakes += 1
        return {
            "total_input_tokens": total_in,
            "total_output_tokens": total_out,
            "total_saved_tokens": total_saved,
            "short_circuits": short_circuits,
            "llm_wakes": llm_wakes,
        }
