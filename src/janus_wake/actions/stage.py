"""Two-stage action staging, precondition checking, and idempotent execution."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Any

from janus_wake.actions.classifier import NATIVE_ACTION_TYPES, classify_item, normalize_action_type
from janus_wake.actions.handoff import ClipboardWriter, HandoffCommandRunner, dispatch_handoff
from janus_wake.actions.native import (
    GhCommentRunner,
    SmtpFactory,
    _safe_secret_get,
    execute_github_comment,
    execute_smtp_send,
    execute_update_project_note,
    extract_email_params,
    extract_github_target,
    reject_header_crlf,
    validate_email_address,
    validate_github_repo,
    validate_issue_number,
)
from janus_wake.core.config import JanusConfig, PermissionsConfig, load_config, load_permissions
from janus_wake.core.locking import file_lock
from janus_wake.core.paths import JanusPaths, safe_slug, utc_now, validate_filename_component
from janus_wake.core.permissions import PermissionDeniedError, PermissionGuard
from janus_wake.core.secrets import SecretStore, redact
from janus_wake.models.actions import (
    ActionExecutionRecord,
    ActionExecutionResult,
    StagedAction,
)
from janus_wake.models.ledger import CLOSED_STATUSES, ExecutionTier, LedgerItem
from janus_wake.storage.brain_fs import BrainFS
from janus_wake.storage.git_ops import GitOps
from janus_wake.storage.index_db import IndexDB
from janus_wake.storage.ledger_store import LedgerStore

_SAFE_ACT_KEY_RE = re.compile(r"^act-[0-9A-Z]{26}-[0-9a-f]{16}$")


def _resolve_config(paths: JanusPaths, config: JanusConfig | None) -> JanusConfig:
    if config is not None:
        return config
    if paths.config_file.exists():
        return load_config(paths.config_file)
    return JanusConfig()


def _resolve_permissions(
    paths: JanusPaths,
    permissions: PermissionsConfig | None,
) -> PermissionsConfig:
    if permissions is not None:
        return permissions
    if paths.permissions_file.exists():
        return load_permissions(paths.permissions_file)
    return PermissionsConfig()


def action_record_filename(idempotency_key: str) -> str:
    """Return a collision-safe, Windows-safe filename under ``state/actions/``."""
    if _SAFE_ACT_KEY_RE.fullmatch(idempotency_key):
        return f"{idempotency_key}.json"
    digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:24]
    return f"act-h-{digest}.json"


def _load_action_record(paths: JanusPaths, idempotency_key: str) -> ActionExecutionRecord | None:
    rec_path = paths.actions_dir / action_record_filename(idempotency_key)
    if not rec_path.exists():
        return None
    try:
        record = ActionExecutionRecord.model_validate_json(rec_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if record.idempotency_key != idempotency_key:
        return None
    return record


def _write_action_record(
    fs: BrainFS,
    record: ActionExecutionRecord,
) -> None:
    fname = action_record_filename(record.idempotency_key)
    fs.write_text("system", f"state/actions/{fname}", record.model_dump_json(indent=2) + "\n")


def compute_idempotency_key(
    item: LedgerItem,
    tier: ExecutionTier,
    action_type: str | None,
    *,
    target: str | None = None,
    parameters: dict[str, Any] | None = None,
    override_tier: ExecutionTier | None = None,
    paths: JanusPaths | None = None,
) -> str:
    """Compute a deterministic idempotency key, isolating override tiers from item keys."""
    if override_tier is None and item.idempotency_key:
        if paths is None:
            return item.idempotency_key
        existing = _load_action_record(paths, item.idempotency_key)
        if existing is None or existing.tier == tier:
            return item.idempotency_key

    canonical = json.dumps(
        {
            "item_id": item.id,
            "tier": tier,
            "action_type": action_type or "",
            "target": target or "",
            "parameters": parameters or {},
        },
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return f"act-{item.id}-{digest}"


def stage_action(
    paths: JanusPaths,
    item_id: str,
    *,
    override_tier: ExecutionTier | None = None,
    action_type_override: str | None = None,
    parameters: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
    config: JanusConfig | None = None,
    permissions: PermissionsConfig | None = None,
    now: datetime | None = None,
) -> StagedAction:
    """Stage an action with zero external side effects and snapshot state preconditions."""
    cfg = _resolve_config(paths, config)
    perms = _resolve_permissions(paths, permissions)
    store = LedgerStore(paths, perms)
    item = store.get(item_id)
    if item is None:
        raise KeyError(f"Ledger item not found: {item_id}")

    classification = classify_item(item, permissions=perms, config=cfg)

    if (
        classification.tier == "tier_3_escalate" or bool(classification.risk_flags)
    ) and override_tier == "tier_1_native":
        raise PermissionDeniedError("Cannot override tier_3_escalate item to tier_1_native")

    tier: ExecutionTier = override_tier if override_tier is not None else classification.tier
    eff_action_type = (
        normalize_action_type(action_type_override)
        if action_type_override is not None
        else classification.action_type
    )

    merged_params: dict[str, Any] = dict(parameters or {})
    target: str | None = None

    if eff_action_type == "github_comment":
        repo, issue_num = extract_github_target(
            item,
            repo=merged_params.get("repo"),
            issue_number=merged_params.get("issue_number"),
        )
        if repo is not None:
            merged_params["repo"] = repo
        if issue_num is not None:
            merged_params["issue_number"] = issue_num
        raw_body = merged_params.get("body")
        merged_params["body"] = (
            str(raw_body).strip() if raw_body is not None else item.body.strip()
        )
        if repo and issue_num is not None:
            target = f"{repo}#{issue_num}"

    elif eff_action_type == "smtp_send":
        to_addr, subject, email_body = extract_email_params(
            item,
            to_addr=merged_params.get("to_addr"),
            subject=merged_params.get("subject"),
            body=merged_params.get("body"),
        )
        if to_addr is not None:
            merged_params["to_addr"] = to_addr
        merged_params["subject"] = subject
        merged_params["body"] = email_body
        target = to_addr

    elif eff_action_type == "update_project_note":
        raw_content = merged_params.get("content")
        merged_params["content"] = (
            str(raw_content).strip()
            if raw_content is not None
            else (item.body.strip() or item.title)
        )
        slug = safe_slug(item.project or item.title, fallback="project")
        target = f"projects/{slug}.md"

    eff_key = idempotency_key or compute_idempotency_key(
        item,
        tier,
        eff_action_type,
        target=target,
        parameters=merged_params,
        override_tier=override_tier,
        paths=paths,
    )

    preconditions = [
        f"Item '{item.id}' must exist and remain in status '{item.status}'",
        f"Item updated_at must equal '{item.updated_at.isoformat()}'",
    ]
    if tier == "tier_1_native":
        preconditions.append(
            f"Native action '{eff_action_type}' must be allowed in "
            "permissions.allowed_native_actions"
        )
        if eff_action_type == "github_comment":
            preconditions.append(
                "Valid GitHub owner/repo, positive issue number, and non-empty body"
            )
        elif eff_action_type == "smtp_send":
            preconditions.append(
                "Configured SMTP host/username/from, valid recipient, and secret password"
            )
        elif eff_action_type == "update_project_note":
            preconditions.append("Valid target path under projects/")
    elif tier == "tier_2_handoff":
        preconditions.append("Handoff bundle directory state/handoffs/ must be writable")
    else:
        preconditions.append(
            "Tier 3 item requires manual handling or explicit [H] handoff override"
        )

    return StagedAction(
        item_id=item.id,
        tier=tier,
        action_type=eff_action_type,
        idempotency_key=eff_key,
        item_updated_at=item.updated_at,
        item_status=item.status,
        target=target,
        parameters=merged_params,
        preconditions=preconditions,
        staged_at=now or utc_now(),
        override_tier=override_tier,
    )


def check_preconditions(
    paths: JanusPaths,
    staged: StagedAction,
    *,
    config: JanusConfig | None = None,
    permissions: PermissionsConfig | None = None,
    secrets: SecretStore | None = None,
) -> tuple[bool, list[str]]:
    """Re-verify item freshness, tier rules, permissions, and target/credential readiness."""
    cfg = _resolve_config(paths, config)
    perms = _resolve_permissions(paths, permissions)
    secret_store = secrets or SecretStore(paths.env_file)
    failures: list[str] = []

    current = LedgerStore(paths, perms).get(staged.item_id)
    if current is None:
        return False, [f"Ledger item '{staged.item_id}' does not exist."]

    if current.status in CLOSED_STATUSES:
        failures.append(f"Ledger item '{staged.item_id}' is already closed ({current.status}).")
    if current.status != staged.item_status:
        failures.append(
            f"Ledger item status changed from '{staged.item_status}' to '{current.status}'."
        )
    if current.updated_at != staged.item_updated_at:
        failures.append(
            "Ledger item updated_at changed since staging "
            f"({staged.item_updated_at.isoformat()} != {current.updated_at.isoformat()})."
        )

    if staged.tier == "tier_3_escalate":
        failures.append(
            "Tier 3 item cannot execute automatically; handle manually or use [H] handoff override."
        )
        return False, failures

    if staged.tier == "tier_1_native":
        classification = classify_item(current, permissions=perms, config=cfg)
        if classification.tier == "tier_3_escalate" or bool(classification.risk_flags):
            failures.append(
                "Tier 3 item cannot execute as Tier 1 native action "
                f"(tier={classification.tier}, risk_flags={classification.risk_flags})."
            )

        action_type = normalize_action_type(staged.action_type)
        guard = PermissionGuard(paths.root, perms)
        if not action_type or action_type not in NATIVE_ACTION_TYPES:
            failures.append(f"Unsupported native action type: {staged.action_type!r}.")
        elif not guard.is_native_action_allowed(action_type):
            failures.append(
                f"Native action '{action_type}' is not allowed in "
                "permissions.allowed_native_actions."
            )
        elif action_type == "update_project_note":
            slug = safe_slug(current.project or current.title, fallback="project")
            try:
                validate_filename_component(f"{slug}.md")
            except ValueError as exc:
                failures.append(str(exc))
        elif action_type == "github_comment":
            raw_repo, raw_issue = extract_github_target(
                current,
                repo=staged.parameters.get("repo"),
                issue_number=staged.parameters.get("issue_number"),
            )
            try:
                validate_github_repo(raw_repo)
            except ValueError as exc:
                failures.append(str(exc))
            try:
                validate_issue_number(raw_issue)
            except ValueError as exc:
                failures.append(str(exc))
            body_val = staged.parameters.get("body")
            resolved_body = (
                str(body_val).strip() if body_val is not None else current.body.strip()
            )
            if not resolved_body:
                failures.append("GitHub comment body cannot be empty.")
        elif action_type == "smtp_send":
            smtp_host = (cfg.actions.smtp_host or "").strip()
            smtp_user = (cfg.actions.smtp_username or "").strip()
            if not smtp_host:
                failures.append("actions.smtp_host is not configured.")
            else:
                try:
                    reject_header_crlf(smtp_host, "smtp_host")
                except ValueError as exc:
                    failures.append(str(exc))
            if not smtp_user:
                failures.append("actions.smtp_username is not configured.")
            else:
                try:
                    reject_header_crlf(smtp_user, "smtp_username")
                except ValueError as exc:
                    failures.append(str(exc))

            try:
                validate_email_address(cfg.actions.smtp_from or smtp_user, "smtp_from")
            except ValueError as exc:
                failures.append(str(exc))

            raw_to, raw_subject, resolved_body = extract_email_params(
                current,
                to_addr=staged.parameters.get("to_addr"),
                subject=staged.parameters.get("subject"),
                body=staged.parameters.get("body"),
            )
            try:
                validate_email_address(raw_to, "to_addr")
            except ValueError as exc:
                failures.append(str(exc))
            try:
                reject_header_crlf(raw_subject, "subject")
                if not raw_subject.strip():
                    failures.append("Email subject cannot be empty.")
            except ValueError as exc:
                failures.append(str(exc))
            if not resolved_body.strip():
                failures.append("Email body cannot be empty.")
            if _safe_secret_get(secret_store, cfg.actions.smtp_password_ref) is None:
                failures.append(
                    "Missing SMTP password in SecretStore for key "
                    f"{cfg.actions.smtp_password_ref!r}."
                )

    return len(failures) == 0, failures


def _collect_known_secrets(cfg: JanusConfig, secret_store: SecretStore) -> list[str]:
    values: list[str] = []
    for key in (cfg.actions.smtp_password_ref, "GH_TOKEN", "GITHUB_TOKEN"):
        if not key:
            continue
        try:
            val = _safe_secret_get(secret_store, key)
        except Exception:
            val = None
        if val:
            values.append(val)
    return values


def execute_staged_action(
    paths: JanusPaths,
    staged: StagedAction,
    *,
    config: JanusConfig | None = None,
    permissions: PermissionsConfig | None = None,
    secrets: SecretStore | None = None,
    close_on_native_success: bool = True,
    gh_runner: GhCommentRunner | None = None,
    smtp_factory: SmtpFactory | None = None,
    clipboard_fn: ClipboardWriter | None = None,
    handoff_runner: HandoffCommandRunner | None = None,
    now: datetime | None = None,
) -> ActionExecutionResult:
    """Execute a ``StagedAction`` under file lock with idempotency and precondition guards."""
    cfg = _resolve_config(paths, config)
    perms = _resolve_permissions(paths, permissions)
    secret_store = secrets or SecretStore(paths.env_file)
    ts = now or utc_now()

    with file_lock(paths.lock_file):
        store = LedgerStore(paths, perms)
        fs = BrainFS(paths, perms)
        current = store.get(staged.item_id)

        # 1. Idempotency check.
        existing_record = _load_action_record(paths, staged.idempotency_key)
        if existing_record is not None and existing_record.status in {
            "executed",
            "handoff_dispatched",
        }:
            return ActionExecutionResult(
                ok=True,
                status="skipped_duplicate",
                item=current,
                record=existing_record,
                message="Action already executed for idempotency key.",
                handoff_path=existing_record.handoff_ref,
                commit_sha=existing_record.commit_sha,
            )

        # 2. Tier 3 Escalation (do not burn idempotency key).
        if staged.tier == "tier_3_escalate":
            return ActionExecutionResult(
                ok=False,
                status="escalated",
                item=current,
                message=(
                    "Tier 3 item requires manual human handling or explicit [H] handoff override."
                ),
            )

        if (
            staged.tier == "tier_1_native"
            and current is not None
            and current.status not in CLOSED_STATUSES
            and current.status == staged.item_status
            and current.updated_at == staged.item_updated_at
        ):
            classification = classify_item(current, permissions=perms, config=cfg)
            if classification.tier == "tier_3_escalate" or bool(classification.risk_flags):
                return ActionExecutionResult(
                    ok=False,
                    status="escalated",
                    item=current,
                    message=(
                        "Tier 3 item requires manual human handling or "
                        "explicit [H] handoff override."
                    ),
                )

        # 3. Precondition re-check.
        pre_ok, failures = check_preconditions(
            paths,
            staged,
            config=cfg,
            permissions=perms,
            secrets=secret_store,
        )
        if not pre_ok or current is None:
            return ActionExecutionResult(
                ok=False,
                status="precondition_failed",
                item=current,
                message="; ".join(failures) if failures else "Precondition check failed.",
            )

        old_ledger_rel = store._rel_path_for(current)
        changed_repo_paths: list[str] = []
        old_active_rel_to_stage: str | None = None

        if staged.tier == "tier_1_native":
            action_type = normalize_action_type(staged.action_type)
            try:
                if action_type == "update_project_note":
                    native_res = execute_update_project_note(
                        paths,
                        current,
                        content=staged.parameters.get("content"),
                        section=staged.parameters.get("section"),
                        permissions=perms,
                        rebuild_index=False,
                        git_auto_commit=False,
                        now=ts,
                    )
                elif action_type == "github_comment":
                    native_res = execute_github_comment(
                        paths,
                        current,
                        repo=staged.parameters.get("repo"),
                        issue_number=staged.parameters.get("issue_number"),
                        body=staged.parameters.get("body"),
                        permissions=perms,
                        secrets=secret_store,
                        runner=gh_runner,
                    )
                elif action_type == "smtp_send":
                    native_res = execute_smtp_send(
                        paths,
                        current,
                        config=cfg,
                        permissions=perms,
                        secrets=secret_store,
                        to_addr=staged.parameters.get("to_addr"),
                        subject=staged.parameters.get("subject"),
                        body=staged.parameters.get("body"),
                        smtp_factory=smtp_factory,
                    )
                else:
                    raise ValueError(f"Unsupported native action: {staged.action_type!r}")
            except Exception as exc:
                err_msg = redact(str(exc), _collect_known_secrets(cfg, secret_store))
                failed_rec = ActionExecutionRecord(
                    idempotency_key=staged.idempotency_key,
                    stage_id=staged.stage_id,
                    item_id=current.id,
                    tier=staged.tier,
                    action_type=action_type,
                    status="failed",
                    executed_at=ts,
                    summary=f"Native action '{action_type}' failed",
                    error=err_msg,
                )
                _write_action_record(fs, failed_rec)
                return ActionExecutionResult(
                    ok=False,
                    status="failed",
                    item=current,
                    record=failed_rec,
                    message=err_msg,
                )

            if not native_res.ok:
                err_msg = redact(
                    native_res.error or native_res.summary,
                    _collect_known_secrets(cfg, secret_store),
                )
                failed_rec = ActionExecutionRecord(
                    idempotency_key=staged.idempotency_key,
                    stage_id=staged.stage_id,
                    item_id=current.id,
                    tier=staged.tier,
                    action_type=action_type,
                    status="failed",
                    executed_at=ts,
                    summary=native_res.summary,
                    error=err_msg,
                )
                _write_action_record(fs, failed_rec)
                return ActionExecutionResult(
                    ok=False,
                    status="failed",
                    item=current,
                    record=failed_rec,
                    message=err_msg,
                )

            changed_repo_paths.extend(native_res.modified_rel_paths)
            updated_item = current.model_copy(
                update={
                    "idempotency_key": staged.idempotency_key,
                    "updated_at": ts,
                }
            )
            if close_on_native_success:
                updated_item = updated_item.close("done", now=ts)

            saved_path = store.save(
                updated_item,
                actor="system",
                render_view=True,
                acquire_lock=False,
            )
            new_ledger_rel = saved_path.relative_to(paths.root).as_posix()
            changed_repo_paths.extend([new_ledger_rel, "state/ledger.md"])
            if new_ledger_rel != old_ledger_rel:
                old_active_rel_to_stage = old_ledger_rel

            record_status = "executed"
            summary_msg = native_res.summary
            handoff_ref: str | None = None
            clipboard_copied = False
            result_status = "executed"

        else:
            # Tier 2 Handoff.
            try:
                handoff_res = dispatch_handoff(
                    paths,
                    current,
                    config=cfg,
                    extra_context=staged.parameters.get("extra_context"),
                    clipboard_fn=clipboard_fn,
                    command_runner=handoff_runner,
                    now=ts,
                )
            except Exception as exc:
                err_msg = redact(str(exc), _collect_known_secrets(cfg, secret_store))
                failed_rec = ActionExecutionRecord(
                    idempotency_key=staged.idempotency_key,
                    stage_id=staged.stage_id,
                    item_id=current.id,
                    tier=staged.tier,
                    action_type=staged.action_type,
                    status="failed",
                    executed_at=ts,
                    summary="Tier 2 handoff dispatch failed",
                    error=err_msg,
                )
                _write_action_record(fs, failed_rec)
                return ActionExecutionResult(
                    ok=False,
                    status="failed",
                    item=current,
                    record=failed_rec,
                    message=err_msg,
                )

            if not handoff_res.ok:
                err_msg = redact(handoff_res.message, _collect_known_secrets(cfg, secret_store))
                failed_rec = ActionExecutionRecord(
                    idempotency_key=staged.idempotency_key,
                    stage_id=staged.stage_id,
                    item_id=current.id,
                    tier=staged.tier,
                    action_type=staged.action_type,
                    status="failed",
                    executed_at=ts,
                    summary="Tier 2 handoff dispatch failed",
                    handoff_ref=handoff_res.handoff_ref,
                    error=err_msg,
                )
                _write_action_record(fs, failed_rec)
                return ActionExecutionResult(
                    ok=False,
                    status="failed",
                    item=current,
                    record=failed_rec,
                    message=err_msg,
                    handoff_path=handoff_res.handoff_ref,
                    clipboard_copied=handoff_res.clipboard_copied,
                )

            updates: dict[str, Any] = {
                "handoff_ref": handoff_res.handoff_ref,
                "updated_at": ts,
            }
            if staged.override_tier is None:
                updates["idempotency_key"] = staged.idempotency_key

            updated_item = current.model_copy(update=updates)
            saved_path = store.save(
                updated_item,
                actor="system",
                render_view=True,
                acquire_lock=False,
            )
            new_ledger_rel = saved_path.relative_to(paths.root).as_posix()
            changed_repo_paths.extend([new_ledger_rel, "state/ledger.md"])

            record_status = "handoff_dispatched"
            summary_msg = handoff_res.message
            handoff_ref = handoff_res.handoff_ref
            clipboard_copied = handoff_res.clipboard_copied
            result_status = "handoff_dispatched"

        # Single post-commit IndexDB rebuild + path-scoped Git commit.
        IndexDB(paths.index_db_file).rebuild_from_disk(paths)

        commit_sha: str | None = None
        if cfg.git.auto_commit and cfg.actions.auto_commit_actions:
            git = GitOps(paths.root)
            if git.is_repo():
                if old_active_rel_to_stage:
                    tracked = git._run(
                        ["ls-files", "--error-unmatch", "--", old_active_rel_to_stage]
                    )
                    if tracked.ok:
                        changed_repo_paths.append(old_active_rel_to_stage)

                safe_git_paths = [
                    p
                    for p in changed_repo_paths
                    if not p.startswith("state/actions/") and not p.startswith("state/handoffs/")
                ]
                if safe_git_paths:
                    commit_sha = git.commit_paths(
                        safe_git_paths,
                        f"janus(action): {staged.tier} {staged.item_id}",
                    )

        success_rec = ActionExecutionRecord(
            idempotency_key=staged.idempotency_key,
            stage_id=staged.stage_id,
            item_id=updated_item.id,
            tier=staged.tier,
            action_type=staged.action_type,
            status=record_status,
            executed_at=ts,
            summary=summary_msg,
            handoff_ref=handoff_ref,
            commit_sha=commit_sha,
        )
        _write_action_record(fs, success_rec)

        return ActionExecutionResult(
            ok=True,
            status=result_status,
            item=updated_item,
            record=success_rec,
            message=summary_msg,
            handoff_path=handoff_ref,
            clipboard_copied=clipboard_copied,
            commit_sha=commit_sha,
        )
