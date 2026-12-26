"""Tier 1 native action executors (project notes, GitHub comments, SMTP email)."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import smtplib
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import EmailMessage
from typing import Any

from janus_wake.core.config import JanusConfig, PermissionsConfig, load_config, load_permissions
from janus_wake.core.paths import JanusPaths, safe_slug, utc_now
from janus_wake.core.permissions import PermissionDeniedError, PermissionGuard
from janus_wake.core.secrets import SecretStore, redact
from janus_wake.models.ledger import LedgerItem
from janus_wake.models.memory import ProjectFrontmatter
from janus_wake.storage.brain_fs import BrainFS
from janus_wake.storage.git_ops import GitOps
from janus_wake.storage.index_db import IndexDB

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SOURCE_ID_GH_RE = re.compile(r"(?:^gh:[^:]+:|^)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d+)\b")
_GH_URL_RE = re.compile(
    r"https?://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/(?:issues|pull)/(\d+)"
)
_EMAIL_RE = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$")
_TO_HEADER_RE = re.compile(r"^To:\s*(.+)$", re.IGNORECASE)
_SUBJECT_HEADER_RE = re.compile(r"^Subject:\s*(.+)$", re.IGNORECASE)


@dataclass(frozen=True)
class NativeExecResult:
    ok: bool
    summary: str
    modified_rel_paths: list[str] = field(default_factory=list)
    commit_sha: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class GhCommentResponse:
    ok: bool
    status_code: int
    body: str = ""
    error: str | None = None


GhCommentRunner = Callable[[str, int, str, dict[str, str] | None, int], GhCommentResponse]
SmtpFactory = Callable[[str, int, int, bool], Any]


def _resolve_permissions(
    paths: JanusPaths,
    permissions: PermissionsConfig | None,
) -> PermissionsConfig:
    if permissions is not None:
        return permissions
    if paths.permissions_file.exists():
        return load_permissions(paths.permissions_file)
    return PermissionsConfig()


def _resolve_config(paths: JanusPaths, config: JanusConfig | None) -> JanusConfig:
    if config is not None:
        return config
    if paths.config_file.exists():
        return load_config(paths.config_file)
    return JanusConfig()


def _safe_secret_get(secret_store: SecretStore, key: str) -> str | None:
    try:
        return secret_store.get(key)
    except ValueError:
        raise
    except Exception:
        fallback = SecretStore(
            secret_store.env_file,
            service=secret_store.service,
            use_keyring=False,
            allow_process_env=secret_store.allow_process_env,
        )
        return fallback.get(key)


def _require_native_permission(
    paths: JanusPaths,
    permissions: PermissionsConfig,
    action_type: str,
) -> None:
    guard = PermissionGuard(paths.root, permissions)
    if not guard.is_native_action_allowed(action_type):
        raise PermissionDeniedError(
            f"Native action '{action_type}' is not allowed in permissions.allowed_native_actions"
        )


def validate_github_repo(repo: str | None) -> str:
    """Validate GitHub repository slug as ``owner/repo`` without traversal segments."""
    if not repo or not isinstance(repo, str):
        raise ValueError("Missing GitHub repository (expected 'owner/repo').")
    cleaned = repo.strip()
    if not _REPO_RE.match(cleaned):
        raise ValueError(f"Invalid GitHub repository format (expected 'owner/repo'): {repo!r}")
    owner, name = cleaned.split("/", 1)
    if owner in {".", ".."} or name in {".", ".."}:
        raise ValueError(f"Invalid GitHub repository segment: {repo!r}")
    return cleaned


def validate_issue_number(issue_number: Any) -> int:
    """Validate a positive integer GitHub issue/PR number."""
    if isinstance(issue_number, bool):
        raise ValueError(f"Invalid GitHub issue number: {issue_number!r}")
    try:
        num = int(issue_number)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid GitHub issue number: {issue_number!r}") from exc
    if num <= 0:
        raise ValueError(f"GitHub issue number must be positive, got {num}")
    return num


def extract_github_target(
    item: LedgerItem,
    *,
    repo: str | None = None,
    issue_number: int | None = None,
) -> tuple[str | None, int | None]:
    """Extract ``(repo, issue_number)`` from explicit args, ``source_id``, or ``item.body``."""
    resolved_repo = repo.strip() if isinstance(repo, str) and repo.strip() else None
    resolved_issue = issue_number

    candidates: list[tuple[str, int]] = []
    if item.source_id:
        match = _SOURCE_ID_GH_RE.search(item.source_id.strip())
        if match:
            candidates.append((match.group(1), int(match.group(2))))

    if item.body:
        url_match = _GH_URL_RE.search(item.body)
        if url_match:
            candidates.append((url_match.group(1), int(url_match.group(2))))
        ref_match = _SOURCE_ID_GH_RE.search(item.body)
        if ref_match:
            candidates.append((ref_match.group(1), int(ref_match.group(2))))

    if candidates:
        cand_repo, cand_issue = candidates[0]
        if resolved_repo is None:
            resolved_repo = cand_repo
        if resolved_issue is None:
            resolved_issue = cand_issue

    return resolved_repo, resolved_issue


def extract_email_params(
    item: LedgerItem,
    *,
    to_addr: str | None = None,
    subject: str | None = None,
    body: str | None = None,
) -> tuple[str | None, str, str]:
    """Extract ``(to_addr, subject, body)`` from explicit args and optional body headers."""
    parsed_to: str | None = None
    parsed_subject: str | None = None
    remaining_lines: list[str] = []

    raw_lines = item.body.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    in_header_block = True
    for line in raw_lines:
        stripped = line.strip()
        if in_header_block and not stripped:
            in_header_block = False
            continue
        if in_header_block:
            to_m = _TO_HEADER_RE.match(line)
            if to_m and parsed_to is None:
                parsed_to = to_m.group(1).strip()
                continue
            subj_m = _SUBJECT_HEADER_RE.match(line)
            if subj_m and parsed_subject is None:
                parsed_subject = subj_m.group(1).strip()
                continue
            in_header_block = False
        remaining_lines.append(line)

    resolved_to = to_addr if to_addr is not None else parsed_to
    if resolved_to is not None:
        resolved_to = resolved_to.strip()

    if subject is not None:
        resolved_subject = subject.strip()
    elif parsed_subject is not None:
        resolved_subject = parsed_subject
    else:
        resolved_subject = item.title.strip()

    if body is not None:
        resolved_body = body.strip()
    elif parsed_to is not None or parsed_subject is not None:
        resolved_body = "\n".join(remaining_lines).strip()
    else:
        resolved_body = item.body.strip()

    return resolved_to, resolved_subject, resolved_body


def reject_header_crlf(value: str, field_name: str) -> str:
    """Reject CR, LF, or NUL bytes in email header values."""
    if "\r" in value or "\n" in value or "\x00" in value:
        raise ValueError(f"SMTP header injection rejected in '{field_name}': newline not allowed")
    return value


def validate_email_address(address: str | None, field_name: str) -> str:
    if not address or not isinstance(address, str):
        raise ValueError(f"Missing email address for '{field_name}'.")
    reject_header_crlf(address, field_name)
    cleaned = address.strip()
    if not _EMAIL_RE.match(cleaned):
        raise ValueError(f"Invalid email address for '{field_name}': {address!r}")
    return cleaned


def _default_gh_comment_runner(
    repo: str,
    issue_number: int,
    body: str,
    env_overrides: dict[str, str] | None,
    timeout_seconds: int,
) -> GhCommentResponse:
    if shutil.which("gh") is None:
        return GhCommentResponse(ok=False, status_code=127, error="gh CLI not found on PATH")
    env = os.environ.copy()
    if env_overrides:
        env.update(env_overrides)
    cmd = [
        "gh",
        "api",
        f"repos/{repo}/issues/{issue_number}/comments",
        "-f",
        f"body={body}",
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            env=env,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return GhCommentResponse(ok=False, status_code=1, error=str(exc))

    return GhCommentResponse(
        ok=proc.returncode == 0,
        status_code=0 if proc.returncode == 0 else proc.returncode,
        body=proc.stdout,
        error=proc.stderr.strip() or None,
    )


def _default_smtp_factory(host: str, port: int, timeout: int, use_ssl: bool) -> Any:
    if use_ssl:
        return smtplib.SMTP_SSL(host, port, timeout=timeout)
    return smtplib.SMTP(host, port, timeout=timeout)


def execute_update_project_note(
    paths: JanusPaths,
    item: LedgerItem,
    *,
    content: str | None = None,
    section: str | None = None,
    permissions: PermissionsConfig | None = None,
    rebuild_index: bool = True,
    git_auto_commit: bool = True,
    now: datetime | None = None,
) -> NativeExecResult:
    """Create or append a dated section to ``projects/<slug>.md``."""
    perms = _resolve_permissions(paths, permissions)
    _require_native_permission(paths, perms, "update_project_note")

    ts = now or utc_now()
    ts_utc = ts.astimezone(UTC) if ts.tzinfo else ts.replace(tzinfo=UTC)
    date_str = ts_utc.date().isoformat()

    slug = safe_slug(item.project or item.title, fallback="project")
    rel_path = f"projects/{slug}.md"
    full_path = paths.root / rel_path

    heading = section.strip() if section and section.strip() else f"{date_str} — {item.title}"
    note_body = (content if content is not None else item.body).strip() or item.title
    section_block = f"## {heading}\n\n{note_body}"

    fs = BrainFS(paths, perms)
    if full_path.exists():
        meta, existing_body = fs.read_markdown(full_path)
        if not meta:
            fm = ProjectFrontmatter(name=item.project or slug, updated_at=ts_utc)
            new_meta = fm.model_dump(mode="json")
        else:
            new_meta = dict(meta)
            new_meta.setdefault("kind", "project")
            new_meta.setdefault("name", item.project or slug)
            new_meta["updated_at"] = ts_utc.isoformat()
        combined_body = (
            f"{existing_body.rstrip()}\n\n{section_block}"
            if existing_body.strip()
            else f"# {new_meta['name']}\n\n{section_block}"
        )
    else:
        fm = ProjectFrontmatter(name=item.project or slug, updated_at=ts_utc)
        new_meta = fm.model_dump(mode="json")
        combined_body = f"# {fm.name}\n\n{section_block}"

    fs.write_markdown("human", rel_path, new_meta, combined_body)

    if rebuild_index:
        IndexDB(paths.index_db_file).rebuild_from_disk(paths)

    commit_sha: str | None = None
    if git_auto_commit:
        git = GitOps(paths.root)
        if git.is_repo():
            commit_sha = git.commit_paths([rel_path], f"janus(action): update {rel_path}")

    return NativeExecResult(
        ok=True,
        summary=f"Updated {rel_path}",
        modified_rel_paths=[rel_path],
        commit_sha=commit_sha,
    )


def execute_github_comment(
    paths: JanusPaths,
    item: LedgerItem,
    *,
    repo: str | None = None,
    issue_number: int | None = None,
    body: str | None = None,
    permissions: PermissionsConfig | None = None,
    secrets: SecretStore | None = None,
    runner: GhCommentRunner | None = None,
    timeout_seconds: int = 30,
) -> NativeExecResult:
    """Post a comment on a GitHub issue or PR using ``gh`` or an injectable runner."""
    perms = _resolve_permissions(paths, permissions)
    _require_native_permission(paths, perms, "github_comment")

    raw_repo, raw_issue = extract_github_target(item, repo=repo, issue_number=issue_number)
    resolved_repo = validate_github_repo(raw_repo)
    resolved_issue = validate_issue_number(raw_issue)
    comment_body = (body if body is not None else item.body).strip()
    if not comment_body:
        raise ValueError("GitHub comment body cannot be empty.")

    secret_store = secrets or SecretStore(paths.env_file)
    gh_token = _safe_secret_get(secret_store, "GH_TOKEN") or _safe_secret_get(
        secret_store, "GITHUB_TOKEN"
    )
    secret_values = [v for v in (gh_token,) if v]
    env_overrides = {"GH_TOKEN": gh_token} if gh_token else None

    active_runner = runner or _default_gh_comment_runner
    try:
        resp = active_runner(
            resolved_repo,
            resolved_issue,
            comment_body,
            env_overrides,
            timeout_seconds,
        )
    except Exception as exc:
        err = redact(str(exc), secret_values)
        return NativeExecResult(
            ok=False,
            summary=f"GitHub comment failed on {resolved_repo}#{resolved_issue}",
            error=err,
        )

    if not resp.ok:
        raw_err = resp.error or f"GitHub API returned status {resp.status_code}"
        return NativeExecResult(
            ok=False,
            summary=f"GitHub comment failed on {resolved_repo}#{resolved_issue}",
            error=redact(raw_err, secret_values),
        )

    return NativeExecResult(
        ok=True,
        summary=f"Posted comment on {resolved_repo}#{resolved_issue}",
    )


def execute_smtp_send(
    paths: JanusPaths,
    item: LedgerItem,
    *,
    config: JanusConfig | None = None,
    permissions: PermissionsConfig | None = None,
    secrets: SecretStore | None = None,
    to_addr: str | None = None,
    subject: str | None = None,
    body: str | None = None,
    smtp_factory: SmtpFactory | None = None,
    timeout_seconds: int = 30,
) -> NativeExecResult:
    """Send an email via SMTP with strict CRLF injection checks and secret redaction."""
    perms = _resolve_permissions(paths, permissions)
    _require_native_permission(paths, perms, "smtp_send")

    cfg = _resolve_config(paths, config)
    smtp_host = (cfg.actions.smtp_host or "").strip()
    if not smtp_host:
        raise ValueError("actions.smtp_host is not configured.")
    reject_header_crlf(smtp_host, "smtp_host")

    smtp_username = (cfg.actions.smtp_username or "").strip()
    if not smtp_username:
        raise ValueError("actions.smtp_username is not configured.")
    reject_header_crlf(smtp_username, "smtp_username")

    from_addr = validate_email_address(cfg.actions.smtp_from or smtp_username, "smtp_from")

    raw_to, raw_subject, resolved_body = extract_email_params(
        item,
        to_addr=to_addr,
        subject=subject,
        body=body,
    )
    resolved_to = validate_email_address(raw_to, "to_addr")
    reject_header_crlf(raw_subject, "subject")
    resolved_subject = raw_subject.strip()
    if not resolved_subject:
        raise ValueError("Email subject cannot be empty.")
    if not resolved_body.strip():
        raise ValueError("Email body cannot be empty.")

    secret_store = secrets or SecretStore(paths.env_file)
    password = _safe_secret_get(secret_store, cfg.actions.smtp_password_ref)
    if not password:
        raise ValueError(
            f"Missing SMTP password in SecretStore for key {cfg.actions.smtp_password_ref!r}."
        )

    msg = EmailMessage()
    msg["From"] = from_addr
    msg["To"] = resolved_to
    msg["Subject"] = resolved_subject
    msg.set_content(resolved_body)

    use_ssl = cfg.actions.smtp_port == 465
    factory = smtp_factory or _default_smtp_factory
    client: Any = None
    try:
        client = factory(smtp_host, cfg.actions.smtp_port, timeout_seconds, use_ssl)
        if cfg.actions.smtp_use_tls and not use_ssl:
            client.starttls()
        client.login(smtp_username, password)
        client.send_message(msg)
    except (OSError, smtplib.SMTPException, RuntimeError) as exc:
        return NativeExecResult(
            ok=False,
            summary=f"SMTP send failed to {resolved_to}",
            error=redact(str(exc), [password]),
        )
    finally:
        if client is not None:
            try:
                client.quit()
            except Exception:
                with contextlib.suppress(Exception):
                    client.close()

    return NativeExecResult(
        ok=True,
        summary=f"Sent email to {resolved_to} ({resolved_subject})",
    )
