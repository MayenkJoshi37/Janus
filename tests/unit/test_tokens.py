"""Unit tests for local token estimation and TokenLedger JSONL tracking."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from janus_wake.engine.tokens import TokenLedger, estimate_tokens, truncate_to_token_budget
from janus_wake.models.wake import TokenUsageRecord


def test_estimate_tokens_and_truncate() -> None:
    assert estimate_tokens("") == 0
    long_text = "word " * 500
    assert estimate_tokens(long_text) > 500
    truncated = truncate_to_token_budget(long_text, 100)
    assert estimate_tokens(truncated) <= 100
    assert truncated.endswith("...[truncated]")


def test_token_ledger_daily_spent_and_totals(tmp_path: Path) -> None:
    ledger = TokenLedger(tmp_path / "usage.jsonl")
    today = datetime(2026, 12, 26, 14, 0, tzinfo=UTC)
    yesterday = today - timedelta(days=1)

    ledger.record(
        TokenUsageRecord(
            timestamp=yesterday,
            provider="ollama",
            model="qwen3:8b",
            input_tokens=1000,
            output_tokens=200,
        )
    )
    ledger.record(
        TokenUsageRecord(
            timestamp=today,
            provider="ollama",
            model="qwen3:8b",
            estimated_saved_tokens=850,
            short_circuited=True,
        )
    )
    ledger.record(
        TokenUsageRecord(
            timestamp=today,
            provider="ollama",
            model="qwen3:8b",
            input_tokens=500,
            output_tokens=150,
        )
    )

    assert ledger.daily_spent(today.date()) == 650
    assert ledger.daily_spent(yesterday.date()) == 1200
    totals = ledger.totals()
    assert totals == {
        "total_input_tokens": 1500,
        "total_output_tokens": 350,
        "total_saved_tokens": 850,
        "short_circuits": 1,
        "llm_wakes": 2,
    }
