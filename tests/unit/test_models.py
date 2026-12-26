"""Unit tests for Delta v1, Ledger, Memory frontmatter, and Wake contracts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from janus_wake.models.delta import CollectorRequest, CollectorResponse, DeltaItem
from janus_wake.models.ledger import LedgerItem
from janus_wake.models.memory import ProposalFrontmatter
from janus_wake.models.wake import WakePlan


def test_delta_dedup_hash_ignores_timestamp_and_whitespace_churn() -> None:
    t1 = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    t2 = t1 + timedelta(hours=2)
    a = DeltaItem(
        id="gh-1",
        kind="issue",
        title="Fix  bug\r\n",
        summary="Line 1  Line 2",
        timestamp=t1,
    )
    b = DeltaItem(id="gh-1", kind="issue", title="Fix bug", summary="Line 1 Line 2", timestamp=t2)
    assert a.dedup_hash == b.dedup_hash


def test_collector_envelope_error_requires_message() -> None:
    with pytest.raises(ValidationError):
        CollectorResponse(collector_id="github", health="error", error=None)

    req = CollectorRequest(collector_id="github", cursor={"etag": "abc"})
    assert req.schema_version == "1"


def test_ledger_backlog_three_times_flags_graveyard_candidate() -> None:
    item = LedgerItem(title="Refactor legacy helper")
    item = item.move_to_backlog()
    assert item.backlog_count == 1
    assert item.graveyard_candidate is False

    item = item.move_to_backlog()
    assert item.backlog_count == 2
    assert item.graveyard_candidate is False

    item = item.move_to_backlog()
    assert item.backlog_count == 3
    assert item.graveyard_candidate is True


def test_ledger_close_sets_closed_at_and_clears_snooze() -> None:
    now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    item = LedgerItem(title="Reply to PR").snooze_until(now + timedelta(hours=4), now=now)
    assert item.status == "snoozed"
    closed = item.close("done", now=now + timedelta(hours=1))
    assert closed.status == "done"
    assert closed.snoozed_until is None
    assert closed.closed_at == now + timedelta(hours=1)


def test_proposal_target_must_be_inside_core() -> None:
    ok = ProposalFrontmatter(target_path="core/identity.md", reason="Update role")
    assert ok.target_path == "core/identity.md"

    with pytest.raises(ValidationError):
        ProposalFrontmatter(target_path="memory/semantic/x.md", reason="Wrong dir")

    with pytest.raises(ValidationError):
        ProposalFrontmatter(target_path="core/../janus.yaml", reason="Escape")


def test_wake_plan_validates_strict_discriminated_union() -> None:
    plan = WakePlan.model_validate(
        {
            "summary": "Processed 1 note",
            "operations": [
                {
                    "op": "propose_core_diff",
                    "target_path": "core/preferences.md",
                    "reason": "User prefers concise bullets",
                    "proposed_patch": "+ - Prefer concise bullets",
                },
                {
                    "op": "update_ledger",
                    "title": "Review PR #42",
                    "priority": 4,
                    "tier": "tier_1_native",
                    "action_type": "comment_github",
                },
            ],
        }
    )
    assert len(plan.operations) == 2

    with pytest.raises(ValidationError):
        WakePlan.model_validate(
            {"operations": [{"op": "run_shell", "command": "rm -rf /"}]}
        )
