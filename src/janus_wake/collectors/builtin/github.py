"""GitHub collector backed by `gh api` with ETag conditional requests and resolve deltas."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from janus_wake.core.paths import utc_now
from janus_wake.models.delta import CollectorRequest, CollectorResponse, DeltaItem


@dataclass(frozen=True)
class GhApiResponse:
    status_code: int
    headers: dict[str, str]
    body: str
    error: str | None = None


GhRunner = Callable[[list[str], dict[str, str] | None, int], GhApiResponse]


def _parse_http_response(raw: str) -> tuple[int, dict[str, str], str]:
    """Parse ``gh api -i`` output into ``(status_code, lower_headers, body)``."""
    normalized = raw.replace("\r\n", "\n")
    if "\n\n" in normalized:
        head, body = normalized.split("\n\n", 1)
    else:
        head, body = normalized, ""

    header_lines = head.splitlines()
    status_code = 200
    headers: dict[str, str] = {}
    for idx, line in enumerate(header_lines):
        if idx == 0 and line.startswith("HTTP/"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                status_code = int(parts[1])
            continue
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return status_code, headers, body


def default_gh_runner(
    args: list[str],
    env_overrides: dict[str, str] | None,
    timeout_seconds: int,
) -> GhApiResponse:
    """Invoke ``gh api -i`` using existing gh auth (or scoped GH_TOKEN override)."""
    gh_bin = shutil.which("gh")
    if gh_bin is None:
        return GhApiResponse(status_code=0, headers={}, body="", error="gh CLI not found on PATH")

    env = os.environ.copy()
    if env_overrides:
        env.update(env_overrides)

    try:
        proc = subprocess.run(
            [gh_bin, "api", "-i", *args],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return GhApiResponse(status_code=0, headers={}, body="", error=str(exc))

    # gh exits non-zero on HTTP 304 in some versions while still outputting the 304 headers!
    combined = proc.stdout or ""
    status_code, headers, body = _parse_http_response(combined)
    if status_code == 304:
        return GhApiResponse(status_code=304, headers=headers, body="")

    if proc.returncode != 0:
        err = (proc.stderr or combined).strip() or f"gh api exited with {proc.returncode}"
        return GhApiResponse(status_code=status_code, headers=headers, body=body, error=err)
    return GhApiResponse(status_code=status_code, headers=headers, body=body)


def _parse_iso(raw: str | None, fallback: datetime) -> datetime:
    if not raw:
        return fallback
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return fallback


def _notification_to_delta(notif: dict[str, Any], fallback_now: datetime) -> DeltaItem:
    repo = (notif.get("repository") or {}).get("full_name") or ""
    subject = notif.get("subject") or {}
    reason = str(notif.get("reason") or "notification")
    subj_type = str(subject.get("type") or "item").lower()
    title = str(subject.get("title") or "GitHub notification")
    notif_id = str(notif.get("id") or title)
    html_url = None
    api_url = subject.get("url")
    if isinstance(api_url, str) and "api.github.com/repos/" in api_url:
        html_url = api_url.replace("api.github.com/repos/", "github.com/").replace(
            "/pulls/", "/pull/"
        )

    tags = ["github", subj_type, reason.replace("_", "-")]
    priority = 4 if reason in {"review_requested", "assign", "mention"} else 3
    return DeltaItem(
        id=f"gh:notif:{notif_id}",
        op="upsert",
        kind=f"github_{subj_type}",
        title=f"[{repo}] {title}" if repo else title,
        summary=f"Reason: {reason} ({subject.get('type', 'Item')})",
        timestamp=_parse_iso(notif.get("updated_at"), fallback_now),
        url=html_url,
        project=repo.split("/")[-1] if repo else None,
        tags=tags,
        priority_hint=priority,
        metadata={"repo": repo, "reason": reason},
    )


def _search_item_to_delta(item: dict[str, Any], kind: str, fallback_now: datetime) -> DeltaItem:
    repo_url = str(item.get("repository_url") or "")
    repo = "/".join(repo_url.rsplit("/", 2)[-2:]) if "/repos/" in repo_url else ""
    number = item.get("number")
    title = str(item.get("title") or "GitHub item")
    author = (item.get("user") or {}).get("login")
    tag = "review-requested" if kind == "github_review_request" else "assigned"
    body = str(item.get("body") or "").strip()[:600]
    prefix = f"[{repo}#{number}] " if repo and number else ""
    return DeltaItem(
        id=f"gh:{kind}:{repo}#{number}",
        op="upsert",
        kind=kind,
        title=f"{prefix}{title}",
        summary=body,
        timestamp=_parse_iso(item.get("updated_at"), fallback_now),
        url=item.get("html_url"),
        author=author,
        project=repo.split("/")[-1] if repo else None,
        tags=["github", tag],
        priority_hint=4 if tag == "review-requested" else 3,
        metadata={"repo": repo, "number": number},
    )


def collect_github(
    request: CollectorRequest,
    *,
    env_overrides: dict[str, str] | None = None,
    timeout_seconds: int = 30,
    runner: GhRunner = default_gh_runner,
) -> CollectorResponse:
    """Collect GitHub notifications (ETag conditional) and assigned/review items."""
    now = request.now or utc_now()
    cursor = dict(request.cursor)
    items: list[DeltaItem] = []
    errors: list[str] = []

    participating = bool(request.config.get("participating_only", True))
    include_assigned = bool(request.config.get("include_assigned", True))
    include_reviews = bool(request.config.get("include_reviews", True))

    # 1. Notifications with conditional ETag.
    notif_args = [
        "notifications",
        "-X",
        "GET",
        "-f",
        "all=false",
        "-f",
        f"participating={'true' if participating else 'false'}",
    ]
    prev_etag = cursor.get("notifications_etag")
    if isinstance(prev_etag, str) and prev_etag:
        notif_args.extend(["-H", f"If-None-Match: {prev_etag}"])

    notif_resp = runner(notif_args, env_overrides, timeout_seconds)
    if notif_resp.error:
        errors.append(f"notifications: {notif_resp.error}")
    elif notif_resp.status_code == 304:
        pass  # Free cache hit!
    else:
        if notif_resp.headers.get("etag"):
            cursor["notifications_etag"] = notif_resp.headers["etag"]
        try:
            payload = json.loads(notif_resp.body) if notif_resp.body.strip() else []
            if isinstance(payload, list):
                items.extend(_notification_to_delta(n, now) for n in payload if isinstance(n, dict))
        except ValueError as exc:
            errors.append(f"notifications JSON parse error: {exc}")

    # 2. Track open assigned issues & review-requested PRs so closures emit op='resolve'.
    prev_open_raw = cursor.get("open_items")
    prev_open: dict[str, str] = prev_open_raw if isinstance(prev_open_raw, dict) else {}
    current_open: dict[str, str] = {}
    search_ok = True

    queries: list[tuple[list[str], str]] = []
    if include_assigned:
        queries.append(
            (
                ["search/issues", "-X", "GET", "-f", "q=is:open assignee:@me", "-F", "per_page=30"],
                "github_assigned",
            )
        )
    if include_reviews:
        queries.append(
            (
                [
                    "search/issues",
                    "-X",
                    "GET",
                    "-f",
                    "q=is:open is:pr review-requested:@me",
                    "-F",
                    "per_page=30",
                ],
                "github_review_request",
            )
        )

    for query_args, kind in queries:
        resp = runner(query_args, env_overrides, timeout_seconds)
        if resp.error:
            errors.append(f"{kind}: {resp.error}")
            search_ok = False
            continue
        try:
            data = json.loads(resp.body) if resp.body.strip() else {}
            raw_list = data.get("items", []) if isinstance(data, dict) else []
            for raw_item in raw_list:
                if not isinstance(raw_item, dict):
                    continue
                delta = _search_item_to_delta(raw_item, kind, now)
                current_open[delta.id] = delta.title
                items.append(delta)
        except ValueError as exc:
            errors.append(f"{kind} JSON parse error: {exc}")
            search_ok = False

    if search_ok and queries:
        for old_id, old_title in sorted(prev_open.items()):
            if old_id not in current_open:
                items.append(
                    DeltaItem(
                        id=old_id,
                        op="resolve",
                        kind="github_resolved",
                        title=f"Resolved: {old_title}",
                        summary="No longer open/assigned/review-requested on GitHub.",
                        timestamp=now,
                        tags=["github", "resolved"],
                        priority_hint=3,
                    )
                )
        cursor["open_items"] = current_open

    if errors and not items and len(errors) >= (1 + len(queries)):
        return CollectorResponse(
            collector_id=request.collector_id,
            emitted_at=now,
            health="error",
            next_cursor=None,
            items=[],
            error="; ".join(errors),
        )

    return CollectorResponse(
        collector_id=request.collector_id,
        emitted_at=now,
        health="partial" if errors else "ok",
        next_cursor=cursor,
        items=items[: request.max_items],
        error="; ".join(errors) if errors else None,
    )
