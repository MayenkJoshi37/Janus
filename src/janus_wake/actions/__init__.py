"""2-stage / 3-tier action engine (classification, staging, native, and handoff)."""

from __future__ import annotations

from janus_wake.actions.classifier import (
    NATIVE_ACTION_TYPES,
    classify_item,
    normalize_action_type,
)
from janus_wake.actions.handoff import (
    ClipboardWriter,
    HandoffBundle,
    HandoffCommandRunner,
    HandoffDispatchResult,
    build_handoff_bundle,
    copy_to_clipboard,
    dispatch_handoff,
    write_handoff_bundle,
)
from janus_wake.actions.native import (
    GhCommentResponse,
    GhCommentRunner,
    NativeExecResult,
    SmtpFactory,
    execute_github_comment,
    execute_smtp_send,
    execute_update_project_note,
)
from janus_wake.actions.stage import (
    action_record_filename,
    check_preconditions,
    compute_idempotency_key,
    execute_staged_action,
    stage_action,
)

__all__ = [
    "NATIVE_ACTION_TYPES",
    "ClipboardWriter",
    "GhCommentResponse",
    "GhCommentRunner",
    "HandoffBundle",
    "HandoffCommandRunner",
    "HandoffDispatchResult",
    "NativeExecResult",
    "SmtpFactory",
    "action_record_filename",
    "build_handoff_bundle",
    "check_preconditions",
    "classify_item",
    "compute_idempotency_key",
    "copy_to_clipboard",
    "dispatch_handoff",
    "execute_github_comment",
    "execute_smtp_send",
    "execute_staged_action",
    "execute_update_project_note",
    "normalize_action_type",
    "stage_action",
    "write_handoff_bundle",
]
