"""Unit tests for deterministic 3-tier action classification and alias normalization."""

from __future__ import annotations

import pytest

from janus_wake.actions.classifier import classify_item, normalize_action_type
from janus_wake.core.config import PermissionsConfig
from janus_wake.models.ledger import LedgerItem


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("comment_github", "github_comment"),
        ("gh_comment", "github_comment"),
        ("github_comment", "github_comment"),
        (" GH-Comment ", "github_comment"),
        ("send_email", "smtp_send"),
        ("email", "smtp_send"),
        ("smtp_send", "smtp_send"),
        ("Send Email", "smtp_send"),
        ("project_note", "update_project_note"),
        ("note_update", "update_project_note"),
        ("update_project_note", "update_project_note"),
        ("Create Jira-Ticket", "create_jira_ticket"),
        ("custom action", "custom_action"),
        ("   ", None),
        (None, None),
    ],
)
def test_normalize_action_type_aliases_and_unknowns(
    raw: str | None, expected: str | None
) -> None:
    assert normalize_action_type(raw) == expected


@pytest.mark.parametrize(
    ("action_type", "allowed"),
    [
        ("update_project_note", ["update_project_note"]),
        ("note_update", ["update_project_note"]),
        ("github_comment", ["github_comment"]),
        ("gh_comment", ["github_comment"]),
        ("smtp_send", ["smtp_send"]),
        ("send_email", ["smtp_send"]),
    ],
)
def test_classify_tier_1_native_when_permitted(action_type: str, allowed: list[str]) -> None:
    item = LedgerItem(title="Routine update", action_type=action_type, body="Add status note")
    perms = PermissionsConfig(allowed_native_actions=allowed)
    result = classify_item(item, permissions=perms)
    assert result.tier == "tier_1_native"
    assert result.action_type == normalize_action_type(action_type)
    assert result.risk_flags == []


def test_classify_infers_conservative_native_actions() -> None:
    note_item = LedgerItem(title="Capture milestone", tags=["project-note"], body="Done")
    res_note = classify_item(note_item, permissions=PermissionsConfig())
    assert res_note.tier == "tier_1_native"
    assert res_note.action_type == "update_project_note"

    gh_item = LedgerItem(
        title="Reply on issue",
        source="github",
        source_id="gh:acme:acme/janus#12",
        body="Post comment with fix status",
    )
    res_gh = classify_item(
        gh_item, permissions=PermissionsConfig(allowed_native_actions=["github_comment"])
    )
    assert res_gh.tier == "tier_1_native"
    assert res_gh.action_type == "github_comment"

    mail_item = LedgerItem(
        title="Send email to Alice",
        source="imap",
        body="Reply with updated timeline",
    )
    res_mail = classify_item(
        mail_item, permissions=PermissionsConfig(allowed_native_actions=["smtp_send"])
    )
    assert res_mail.tier == "tier_1_native"
    assert res_mail.action_type == "smtp_send"


@pytest.mark.parametrize("action_type", ["github_comment", "smtp_send"])
def test_classify_disallowed_native_falls_back_to_tier_2(action_type: str) -> None:
    item = LedgerItem(title="External communication", action_type=action_type, body="Hello")
    # Default PermissionsConfig only permits update_project_note.
    result = classify_item(item, permissions=PermissionsConfig())
    assert result.tier == "tier_2_handoff"
    assert result.action_type == action_type
    assert "allowed_native_actions" in result.reason


def test_classify_update_project_note_disallowed_falls_back_to_tier_2() -> None:
    item = LedgerItem(title="Write note", action_type="update_project_note", body="Details")
    perms = PermissionsConfig(allowed_native_actions=[])
    result = classify_item(item, permissions=perms)
    assert result.tier == "tier_2_handoff"
    assert result.action_type == "update_project_note"


def test_classify_defaults_to_tier_2_handoff() -> None:
    item = LedgerItem(
        title="Refactor collector pipeline",
        body="Multi-file architectural design task",
    )
    result = classify_item(item, permissions=PermissionsConfig())
    assert result.tier == "tier_2_handoff"
    assert result.action_type is None
    assert result.risk_flags == []


@pytest.mark.parametrize(
    ("title", "body", "action_type", "expected_flag"),
    [
        ("Delete old production records", "Cleanup", None, "delete"),
        ("Run migration", "DROP TABLE legacy_users;", None, "drop_table"),
        ("Sync branch", "git push --force origin main", None, "force_push"),
        ("Ship PR", "Please merge_pr #42", None, "merge_pr"),
        ("Release", "Trigger production_deploy now", None, "production_deploy"),
        ("Vendor invoice", "Process payment for Q4", None, "payment"),
        ("Update plan", "Check billing cycle charge", None, "billing"),
        ("Key hygiene", "Revoke compromised token", None, "revoke"),
        ("Cleanup host", "Run rm -rf /tmp/old", None, "rm_rf"),
        ("Admin task", "Run sudo systemctl restart", None, "sudo"),
        ("Rotate", "Export api_key for service", None, "security_credential"),
        ("Payout", "transfer_funds to vendor", None, "transfer_funds"),
    ],
)
def test_classify_tier_3_destructive_signals(
    title: str,
    body: str,
    action_type: str | None,
    expected_flag: str,
) -> None:
    item = LedgerItem(title=title, body=body, action_type=action_type)
    perms = PermissionsConfig(
        allowed_native_actions=["update_project_note", "github_comment", "smtp_send"]
    )
    result = classify_item(item, permissions=perms)
    assert result.tier == "tier_3_escalate"
    assert expected_flag in result.risk_flags


def test_classify_tier_3_explicit_and_cannot_auto_downgrade() -> None:
    explicit_item = LedgerItem(
        title="Update project note",
        action_type="update_project_note",
        tier="tier_3_escalate",
        body="Benign wording but explicitly Tier 3",
    )
    perms = PermissionsConfig(allowed_native_actions=["update_project_note"])
    res_explicit = classify_item(explicit_item, permissions=perms, respect_explicit_tier=True)
    assert res_explicit.tier == "tier_3_escalate"
    assert "explicit_tier_3" in res_explicit.risk_flags

    # Risk-flagged item cannot be downgraded to Tier 1 even with permitted action_type
    # and respect_explicit_tier=False.
    risky_native = LedgerItem(
        title="Delete staging database and log note",
        action_type="update_project_note",
        tier="tier_3_escalate",
        body="Delete records",
    )
    res_risky = classify_item(risky_native, permissions=perms, respect_explicit_tier=False)
    assert res_risky.tier == "tier_3_escalate"
    assert "delete" in res_risky.risk_flags


@pytest.mark.parametrize(
    ("title", "action_type", "expected_flag"),
    [
        ("Deleted production database", None, "delete"),
        ("Clean up user", "USER-DELETE", "delete"),
        ("Do force  push", None, "force_push"),
        ("Please merge_pr_123", None, "merge_pr"),
        ("Run rm -fr /tmp/foo", None, "rm_rf"),
    ],
)
def test_classify_tier_3_word_boundary_and_inflection_regressions(
    title: str,
    action_type: str | None,
    expected_flag: str,
) -> None:
    item = LedgerItem(title=title, action_type=action_type, body="Regression case")
    perms = PermissionsConfig(
        allowed_native_actions=["update_project_note", "github_comment", "smtp_send"]
    )
    result = classify_item(item, permissions=perms)
    assert result.tier == "tier_3_escalate"
    assert expected_flag in result.risk_flags


@pytest.mark.parametrize(
    "title",
    [
        "Restore undeleted note",
        "Write pseudocode note",
    ],
)
def test_classify_benign_substrings_stay_tier_1_native(title: str) -> None:
    item = LedgerItem(
        title=title,
        action_type="update_project_note",
        body="Benign documentation task",
    )
    perms = PermissionsConfig(allowed_native_actions=["update_project_note"])
    result = classify_item(item, permissions=perms)
    assert result.tier == "tier_1_native"
    assert result.action_type == "update_project_note"
    assert result.risk_flags == []
