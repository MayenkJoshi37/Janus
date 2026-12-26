"""Deterministic 3-tier action classification and normalization."""

from __future__ import annotations

import re
from pathlib import Path

from janus_wake.core.config import JanusConfig, PermissionsConfig
from janus_wake.core.permissions import PermissionGuard
from janus_wake.models.actions import ClassificationResult
from janus_wake.models.ledger import LedgerItem

NATIVE_ACTION_TYPES: frozenset[str] = frozenset(
    {"update_project_note", "github_comment", "smtp_send"}
)

_ACTION_ALIASES: dict[str, str] = {
    "comment_github": "github_comment",
    "gh_comment": "github_comment",
    "github_comment": "github_comment",
    "send_email": "smtp_send",
    "email": "smtp_send",
    "smtp_send": "smtp_send",
    "project_note": "update_project_note",
    "note_update": "update_project_note",
    "update_project_note": "update_project_note",
}

_BOUNDARY_L = r"(?:^|[^a-z0-9])"
_BOUNDARY_R = r"(?:$|[^a-z0-9])"

_RISK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "delete",
        re.compile(
            rf"{_BOUNDARY_L}(?:delete[ds]?|deleting|deletion){_BOUNDARY_R}",
            re.IGNORECASE,
        ),
    ),
    (
        "drop_table",
        re.compile(
            rf"{_BOUNDARY_L}(?:drop\s+table|truncate\s+table|drop_table){_BOUNDARY_R}",
            re.IGNORECASE,
        ),
    ),
    (
        "force_push",
        re.compile(
            rf"{_BOUNDARY_L}(?:force[\s_-]+push|git\s+push\s+(?:-f|--force)){_BOUNDARY_R}",
            re.IGNORECASE,
        ),
    ),
    (
        "merge_pr",
        re.compile(
            rf"{_BOUNDARY_L}(?:merge[\s_-]+pr(?:[\s_-]*\d+)?|merge\s+pull\s+request){_BOUNDARY_R}",
            re.IGNORECASE,
        ),
    ),
    (
        "production_deploy",
        re.compile(
            rf"{_BOUNDARY_L}(?:production[\s_-]*deploy|deploy\s+to\s+prod(?:uction)?|prod[\s_-]*deploy){_BOUNDARY_R}",
            re.IGNORECASE,
        ),
    ),
    (
        "transfer_funds",
        re.compile(
            rf"{_BOUNDARY_L}(?:transfer[\s_-]+funds|wire\s+transfer|send\s+money){_BOUNDARY_R}",
            re.IGNORECASE,
        ),
    ),
    (
        "payment",
        re.compile(
            rf"{_BOUNDARY_L}(?:payments?|charge\s+card|refunds?){_BOUNDARY_R}",
            re.IGNORECASE,
        ),
    ),
    ("billing", re.compile(rf"{_BOUNDARY_L}billing{_BOUNDARY_R}", re.IGNORECASE)),
    (
        "revoke",
        re.compile(
            rf"{_BOUNDARY_L}(?:revokes?|revoked|revoking|destroy(?:s|ed|ing)?|rotate\s+key){_BOUNDARY_R}",
            re.IGNORECASE,
        ),
    ),
    ("rm_rf", re.compile(rf"{_BOUNDARY_L}rm\s+-(?:rf|fr){_BOUNDARY_R}", re.IGNORECASE)),
    ("sudo", re.compile(rf"{_BOUNDARY_L}sudo{_BOUNDARY_R}", re.IGNORECASE)),
    (
        "security_credential",
        re.compile(
            rf"{_BOUNDARY_L}(?:security_credential|credentials?|api[\s_-]*key|ssh[\s_-]*key|password\s+reset){_BOUNDARY_R}",
            re.IGNORECASE,
        ),
    ),
)

_GH_URL_HINT_RE = re.compile(r"https?://github\.com/[^/\s]+/[^/\s]+/(?:issues|pull)/\d+", re.I)
_GH_SOURCE_HINT_RE = re.compile(r"^gh:[^:]+:[^/\s]+/[^#\s]+#\d+", re.IGNORECASE)


def normalize_action_type(action_type: str | None) -> str | None:
    """Normalize action type aliases deterministically."""
    if action_type is None:
        return None
    cleaned = re.sub(r"[\s-]+", "_", action_type.strip().lower()).strip("_")
    if not cleaned:
        return None
    return _ACTION_ALIASES.get(cleaned, cleaned)


def _detect_risk_flags(
    item: LedgerItem,
    normalized_action: str | None,
    *,
    respect_explicit_tier: bool,
) -> list[str]:
    flags: list[str] = []
    if respect_explicit_tier and item.tier == "tier_3_escalate":
        flags.append("explicit_tier_3")

    haystack_parts = [
        normalized_action or "",
        item.title,
        item.body,
        " ".join(item.tags),
    ]
    haystack = "\n".join(part for part in haystack_parts if part)

    for flag, pattern in _RISK_PATTERNS:
        if pattern.search(haystack) and flag not in flags:
            flags.append(flag)

    return flags


def _infer_action_type(item: LedgerItem) -> str | None:
    tags_lower = {t.strip().lower() for t in item.tags if t.strip()}
    text_lower = f"{item.title}\n{item.body}".lower()
    source_lower = (item.source or "").strip().lower()
    source_id = (item.source_id or "").strip()

    if "project-note" in tags_lower or "project_note" in tags_lower:
        return "update_project_note"
    if "update project note" in text_lower:
        return "update_project_note"

    has_github_ctx = (
        source_lower == "github"
        or "github" in tags_lower
        or bool(_GH_URL_HINT_RE.search(item.body))
        or bool(_GH_SOURCE_HINT_RE.match(source_id))
    )
    if has_github_ctx and ("comment" in text_lower or "comment" in tags_lower):
        return "github_comment"

    has_email_ctx = (
        source_lower in {"email", "imap", "mail"}
        or "email" in tags_lower
        or "imap" in tags_lower
    )
    if has_email_ctx and (
        "reply" in text_lower or "send email" in text_lower or "email" in item.title.lower()
    ):
        return "smtp_send"

    return None


def classify_item(
    item: LedgerItem,
    *,
    permissions: PermissionsConfig | None = None,
    config: JanusConfig | None = None,
    respect_explicit_tier: bool = True,
) -> ClassificationResult:
    """Classify a ledger item into tier_1_native, tier_2_handoff, or tier_3_escalate."""
    _ = config  # Reserved for policy extensions; keeps signature uniform across callers.
    perms = permissions or PermissionsConfig()
    norm_action = normalize_action_type(item.action_type)

    # 1. High-risk / irreversible escalation (cannot be auto-downgraded to Tier 1).
    risk_flags = _detect_risk_flags(
        item,
        norm_action,
        respect_explicit_tier=respect_explicit_tier,
    )
    if risk_flags:
        return ClassificationResult(
            tier="tier_3_escalate",
            action_type=norm_action,
            reason=f"High-risk or irreversible signals detected: {', '.join(risk_flags)}",
            risk_flags=risk_flags,
            requires_confirmation=True,
        )

    # 2. Action inference & Tier 1 native classification.
    if norm_action is None:
        norm_action = _infer_action_type(item)

    if norm_action in NATIVE_ACTION_TYPES:
        guard = PermissionGuard(Path.cwd(), perms)
        if guard.is_native_action_allowed(norm_action):
            return ClassificationResult(
                tier="tier_1_native",
                action_type=norm_action,
                reason=(
                    f"Native action '{norm_action}' permitted in "
                    "permissions.allowed_native_actions"
                ),
                risk_flags=[],
                requires_confirmation=True,
            )
        return ClassificationResult(
            tier="tier_2_handoff",
            action_type=norm_action,
            reason=(
                f"Native action '{norm_action}' not permitted in "
                "permissions.allowed_native_actions; routing to Tier 2 handoff"
            ),
            risk_flags=[],
            requires_confirmation=True,
        )

    # 3. Default Tier 2 handoff.
    return ClassificationResult(
        tier="tier_2_handoff",
        action_type=norm_action,
        reason="Requires human or external tool handoff.",
        risk_flags=[],
        requires_confirmation=True,
    )
