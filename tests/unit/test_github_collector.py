"""Unit tests for the GitHub collector (ETag 304, upsert, and resolve ops)."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from janus_wake.collectors.builtin.github import GhApiResponse, collect_github
from janus_wake.models.delta import CollectorRequest


def test_github_collector_uses_etag_304_and_emits_resolve_on_close() -> None:
    now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    seen_args: list[list[str]] = []

    notif_payload = [
        {
            "id": "101",
            "reason": "review_requested",
            "updated_at": "2026-12-26T11:00:00Z",
            "repository": {"full_name": "MayenkJoshi37/Janus"},
            "subject": {
                "type": "PullRequest",
                "title": "Add collector runner",
                "url": "https://api.github.com/repos/MayenkJoshi37/Janus/pulls/7",
            },
        }
    ]
    assigned_payload = {
        "items": [
            {
                "number": 42,
                "title": "Handle IMAP UIDVALIDITY",
                "body": "Reset safely.",
                "updated_at": "2026-12-26T10:00:00Z",
                "html_url": "https://github.com/MayenkJoshi37/Janus/issues/42",
                "repository_url": "https://api.github.com/repos/MayenkJoshi37/Janus",
                "user": {"login": "alice"},
            }
        ]
    }
    reviews_payload = {"items": []}

    def run1(args: list[str], _env: dict[str, str] | None, _timeout: int) -> GhApiResponse:
        seen_args.append(args)
        endpoint = args[0]
        if endpoint == "notifications":
            return GhApiResponse(200, {"etag": 'W/"v1"'}, json.dumps(notif_payload))
        if any("assignee:@me" in arg for arg in args):
            return GhApiResponse(200, {}, json.dumps(assigned_payload))
        return GhApiResponse(200, {}, json.dumps(reviews_payload))

    req1 = CollectorRequest(collector_id="github", now=now)
    resp1 = collect_github(req1, runner=run1)
    assert resp1.health == "ok"
    assert resp1.next_cursor is not None
    assert resp1.next_cursor["notifications_etag"] == 'W/"v1"'
    assert len(resp1.items) == 2
    assert resp1.items[0].url == "https://github.com/MayenkJoshi37/Janus/pull/7"

    assert seen_args == [
        ["notifications", "-X", "GET", "-f", "all=false", "-f", "participating=true"],
        ["search/issues", "-X", "GET", "-f", "q=is:open assignee:@me", "-F", "per_page=30"],
        [
            "search/issues",
            "-X",
            "GET",
            "-f",
            "q=is:open is:pr review-requested:@me",
            "-F",
            "per_page=30",
        ],
    ]
    assert all("&" not in arg for call in seen_args for arg in call)

    # Run 2: 304 Not Modified on notifications + issue #42 closed -> emits op='resolve'.
    seen_args.clear()

    def run2(args: list[str], _env: dict[str, str] | None, _timeout: int) -> GhApiResponse:
        seen_args.append(args)
        endpoint = args[0]
        if endpoint == "notifications":
            assert "If-None-Match: W/\"v1\"" in args
            return GhApiResponse(304, {"etag": 'W/"v1"'}, "")
        return GhApiResponse(200, {}, json.dumps({"items": []}))

    req2 = CollectorRequest(collector_id="github", cursor=resp1.next_cursor, now=now)
    resp2 = collect_github(req2, runner=run2)
    assert resp2.health == "ok"
    assert len(resp2.items) == 1
    assert resp2.items[0].op == "resolve"
    assert resp2.items[0].kind == "github_resolved"
    assert "42" in resp2.items[0].id
    assert all("&" not in arg for call in seen_args for arg in call)


def test_github_collector_returns_error_when_all_calls_fail() -> None:
    def fail_runner(_args: list[str], _env: dict[str, str] | None, _timeout: int) -> GhApiResponse:
        return GhApiResponse(0, {}, "", error="gh not authenticated")

    resp = collect_github(CollectorRequest(collector_id="github"), runner=fail_runner)
    assert resp.health == "error"
    assert resp.next_cursor is None
    assert resp.error is not None
