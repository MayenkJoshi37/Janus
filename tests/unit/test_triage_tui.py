"""Unit tests for the Textual Triage TUI using Textual's Pilot harness."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path

from textual.widgets import Static

from janus_wake.core.config import ActionConfig, JanusConfig, PermissionsConfig
from janus_wake.core.paths import JanusPaths, utc_now
from janus_wake.core.persona import say
from janus_wake.core.secrets import SecretStore
from janus_wake.models.ledger import LedgerItem
from janus_wake.storage.ledger_store import LedgerStore
from janus_wake.tui.triage import TriageApp


def _setup_brain(tmp_path: Path) -> JanusPaths:
    paths = JanusPaths(root=tmp_path / ".janus")
    paths.ensure_layout()
    return paths


def _make_app(
    paths: JanusPaths,
    *,
    initial_item_id: str | None = None,
    config: JanusConfig | None = None,
    permissions: PermissionsConfig | None = None,
    clipboard_calls: list[str] | None = None,
) -> TriageApp:
    def _clip(text: str) -> bool:
        if clipboard_calls is not None:
            clipboard_calls.append(text)
        return True

    return TriageApp(
        paths,
        initial_item_id=initial_item_id,
        config=config or JanusConfig(humor="dry"),
        permissions=permissions or PermissionsConfig(),
        secrets=SecretStore(paths.env_file, use_keyring=False, allow_process_env=False),
        clipboard_fn=_clip,
    )


def test_tui_empty_queue_keys_are_safe_noops(tmp_path: Path) -> None:
    paths = _setup_brain(tmp_path)

    async def _run() -> None:
        app = _make_app(paths)
        async with app.run_test() as pilot:
            assert app.queue_items == []
            assert app.current_item is None
            for key in ("a", "l", "b", "d", "h", "j", "k"):
                await pilot.press(key)
            status = str(app.query_one("#status-bar", Static).content)
            assert "Queue is empty" in status
            detail = str(app.query_one("#item-detail", Static).content)
            assert "Queue is empty" in detail

    asyncio.run(_run())


def test_tui_approve_tier1_tier2_and_tier3_notice(tmp_path: Path) -> None:
    paths = _setup_brain(tmp_path)
    store = LedgerStore(paths)
    now = utc_now()

    t1 = LedgerItem(
        title="Tier 1 project note",
        project="Janus",
        priority=5,
        action_type="update_project_note",
        body="Log TUI approval.",
        updated_at=now,
    )
    t2 = LedgerItem(
        title="Tier 2 design task",
        priority=4,
        body="Refactor collector interface.",
        updated_at=now - timedelta(minutes=1),
    )
    t3 = LedgerItem(
        title="Delete staging table",
        priority=3,
        body="Irreversible delete operation.",
        updated_at=now - timedelta(minutes=2),
    )
    for item in (t1, t2, t3):
        store.save(item)

    clip_calls: list[str] = []

    async def _run() -> None:
        app = _make_app(paths, clipboard_calls=clip_calls)
        async with app.run_test() as pilot:
            # First item is Tier 1 (P5) -> [A] executes & closes it.
            assert app.current_item is not None
            assert app.current_item.id == t1.id
            await pilot.press("a")
            assert (paths.projects_dir / "janus.md").exists()
            closed_t1 = store.get(t1.id)
            assert closed_t1 is not None and closed_t1.status == "done"

            # Next item is Tier 2 (P4) -> [A] dispatches handoff and keeps item in queue.
            assert app.current_item is not None
            assert app.current_item.id == t2.id
            await pilot.press("a")
            assert len(clip_calls) == 1
            reloaded_t2 = store.get(t2.id)
            assert reloaded_t2 is not None and reloaded_t2.handoff_ref is not None
            assert reloaded_t2.status == "active"

            # Move down to Tier 3 (P3) -> [A] shows escalation notice without executing.
            await pilot.press("j")
            assert app.current_item is not None
            assert app.current_item.id == t3.id
            await pilot.press("a")
            status = str(app.query_one("#status-bar", Static).content)
            assert "Tier 3 Escalated" in status
            reloaded_t3 = store.get(t3.id)
            assert reloaded_t3 is not None
            assert reloaded_t3.status == "active"
            assert reloaded_t3.handoff_ref is None
            assert len(clip_calls) == 1

    asyncio.run(_run())


def test_tui_snooze_and_dismiss(tmp_path: Path) -> None:
    paths = _setup_brain(tmp_path)
    store = LedgerStore(paths)
    cfg = JanusConfig(humor="subtle", actions=ActionConfig(snooze_default_hours=6))

    i_snooze = LedgerItem(title="Snooze me", priority=5, body="Later")
    i_dismiss = LedgerItem(title="Dismiss me", priority=4, body="Not needed")
    store.save(i_snooze)
    store.save(i_dismiss)

    async def _run() -> None:
        app = _make_app(paths, config=cfg)
        async with app.run_test() as pilot:
            assert app.current_item is not None and app.current_item.id == i_snooze.id
            await pilot.press("l")
            snoozed = store.get(i_snooze.id)
            assert snoozed is not None
            assert snoozed.status == "snoozed"
            assert snoozed.snoozed_until is not None
            delta_hours = (snoozed.snoozed_until - utc_now()).total_seconds() / 3600
            assert 5.9 <= delta_hours <= 6.1

            # Next item is i_dismiss -> [D] closes as dismissed in archive.
            assert app.current_item is not None and app.current_item.id == i_dismiss.id
            await pilot.press("d")
            dismissed = store.get(i_dismiss.id)
            assert dismissed is not None and dismissed.status == "dismissed"
            assert (paths.ledger_archive_dir / f"{i_dismiss.id}.md").exists()
            assert app.queue_items == []

    asyncio.run(_run())


def test_tui_backlog_3x_triggers_graveyard_banner_with_persona(tmp_path: Path) -> None:
    paths = _setup_brain(tmp_path)
    store = LedgerStore(paths)
    cfg = JanusConfig(humor="dry")

    # Start at backlog_count=2 so one [B] press hits 3x graveyard_candidate.
    item = LedgerItem(
        title="Procrastinated chore",
        priority=4,
        status="backlog",
        backlog_count=2,
        body="Keep deferring",
    )
    other = LedgerItem(title="Other item", priority=3, body="Stay healthy")
    store.save(item)
    store.save(other)

    async def _run() -> None:
        app = _make_app(paths, config=cfg)
        async with app.run_test() as pilot:
            assert app.current_item is not None and app.current_item.id == item.id
            banner = app.query_one("#graveyard-banner", Static)
            assert banner.display is False

            await pilot.press("b")
            updated = store.get(item.id)
            assert updated is not None
            assert updated.backlog_count == 3
            assert updated.graveyard_candidate is True

            # Keeps graveyard item selected and shows persona prompt in #graveyard-banner.
            assert app.current_item is not None and app.current_item.id == item.id
            assert banner.display is True
            expected_prompt = say("graveyard_prompt", "dry", count=3)
            assert expected_prompt in str(banner.content)

    asyncio.run(_run())


def test_tui_handoff_override_on_tier1_and_tier3(tmp_path: Path) -> None:
    paths = _setup_brain(tmp_path)
    store = LedgerStore(paths)

    t1 = LedgerItem(
        title="Project note",
        project="Janus",
        priority=5,
        action_type="update_project_note",
        body="Note body",
    )
    t3 = LedgerItem(
        title="Merge PR #55",
        priority=4,
        body="Needs merge_pr review",
    )
    store.save(t1)
    store.save(t3)

    clip_calls: list[str] = []

    async def _run() -> None:
        app = _make_app(paths, clipboard_calls=clip_calls)
        async with app.run_test() as pilot:
            # [H] on Tier 1 forces Tier 2 handoff without closing or writing project note.
            assert app.current_item is not None and app.current_item.id == t1.id
            await pilot.press("h")
            r_t1 = store.get(t1.id)
            assert r_t1 is not None
            assert r_t1.handoff_ref is not None
            assert r_t1.status == "active"
            assert not (paths.projects_dir / "janus.md").exists()

            # [H] on Tier 3 forces Tier 2 handoff override cleanly.
            await pilot.press("j")
            assert app.current_item is not None and app.current_item.id == t3.id
            await pilot.press("h")
            r_t3 = store.get(t3.id)
            assert r_t3 is not None
            assert r_t3.handoff_ref is not None
            assert len(clip_calls) == 2

    asyncio.run(_run())


def test_tui_initial_item_id_focuses_even_future_snoozed(tmp_path: Path) -> None:
    paths = _setup_brain(tmp_path)
    store = LedgerStore(paths)
    now = utc_now()

    active_top = LedgerItem(title="Top P5 active", priority=5, body="Active")
    future_snoozed = LedgerItem(
        title="Snoozed target",
        priority=1,
        status="snoozed",
        snoozed_until=now + timedelta(hours=12),
        body="Focused via --item",
    )
    store.save(active_top)
    store.save(future_snoozed)

    async def _run() -> None:
        app = _make_app(paths, initial_item_id=future_snoozed.id)
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app.current_item is not None
            assert app.current_item.id == future_snoozed.id
            assert len(app.queue_items) == 2

    asyncio.run(_run())
