"""Textual Triage TUI for reviewing and executing open-loop ledger items."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, ClassVar

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Footer, Header, OptionList, Static
from textual.widgets.option_list import Option

from janus_wake.actions.classifier import classify_item
from janus_wake.actions.stage import execute_staged_action, stage_action
from janus_wake.core.config import (
    JanusConfig,
    PermissionsConfig,
    load_config,
    load_permissions,
)
from janus_wake.core.paths import JanusPaths, utc_now
from janus_wake.core.permissions import PermissionDeniedError
from janus_wake.core.persona import say
from janus_wake.core.secrets import SecretStore
from janus_wake.models.ledger import LedgerItem
from janus_wake.storage.index_db import IndexDB
from janus_wake.storage.ledger_store import LedgerStore

if TYPE_CHECKING:
    from janus_wake.actions.handoff import ClipboardWriter, HandoffCommandRunner
    from janus_wake.actions.native import GhCommentRunner, SmtpFactory


def _queue_sort_key(item: LedgerItem) -> tuple[int, int, float, str]:
    if item.graveyard_candidate:
        status_rank = 3
    elif item.status == "active":
        status_rank = 0
    elif item.status == "snoozed":
        status_rank = 1
    else:
        status_rank = 2
    return (-item.priority, status_rank, -item.updated_at.timestamp(), item.id)


def _format_queue_label(item: LedgerItem) -> str:
    flags: list[str] = []
    if item.graveyard_candidate:
        flags.append("GRAVEYARD")
    elif item.status != "active":
        flags.append(item.status.upper())
    if item.handoff_ref:
        flags.append("HANDOFF")
    suffix = f" [{' | '.join(flags)}]" if flags else ""
    return f"P{item.priority} {item.title}{suffix}"


class TriageApp(App[None]):
    """Interactive Textual TUI for Janus open-loop triage."""

    TITLE = "Janus Triage"

    CSS = """
    Screen {
        layout: vertical;
    }
    #graveyard-banner {
        background: $warning-darken-2;
        color: $text;
        padding: 0 1;
        height: auto;
        display: none;
    }
    #main-split {
        height: 1fr;
    }
    #queue-pane {
        width: 42%;
        border: solid $primary;
        padding: 0 1;
    }
    #queue-title {
        text-style: bold;
        padding: 0 0 1 0;
    }
    #queue-list {
        height: 1fr;
    }
    #detail-pane {
        width: 58%;
        border: solid $secondary;
        padding: 1;
        overflow-y: auto;
    }
    #status-bar {
        height: auto;
        background: $panel;
        padding: 0 1;
    }
    """

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("a", "approve", "Approve", priority=True),
        Binding("l", "later", "Snooze", priority=True),
        Binding("b", "backlog", "Backlog", priority=True),
        Binding("d", "dismiss", "Dismiss", priority=True),
        Binding("h", "handoff", "Handoff", priority=True),
        Binding("j", "next_item", "Next", priority=True),
        Binding("down", "next_item", "Next", show=False, priority=True),
        Binding("k", "prev_item", "Prev", priority=True),
        Binding("up", "prev_item", "Prev", show=False, priority=True),
        Binding("r", "reload", "Reload", priority=True),
        Binding("q", "quit", "Quit", priority=True),
    ]

    def __init__(
        self,
        paths: JanusPaths,
        *,
        initial_item_id: str | None = None,
        config: JanusConfig | None = None,
        permissions: PermissionsConfig | None = None,
        secrets: SecretStore | None = None,
        gh_runner: GhCommentRunner | None = None,
        smtp_factory: SmtpFactory | None = None,
        clipboard_fn: ClipboardWriter | None = None,
        handoff_runner: HandoffCommandRunner | None = None,
    ) -> None:
        super().__init__()
        self.paths = paths
        self._initial_item_id = initial_item_id
        self._include_initial = initial_item_id is not None
        self.config = (
            config
            if config is not None
            else (load_config(paths.config_file) if paths.config_file.exists() else JanusConfig())
        )
        self.permissions = (
            permissions
            if permissions is not None
            else (
                load_permissions(paths.permissions_file)
                if paths.permissions_file.exists()
                else PermissionsConfig()
            )
        )
        self.secrets = secrets if secrets is not None else SecretStore(paths.env_file)
        self.gh_runner = gh_runner
        self.smtp_factory = smtp_factory
        self.clipboard_fn = clipboard_fn
        self.handoff_runner = handoff_runner
        self._items: list[LedgerItem] = []
        self._selected_index: int = 0
        self._status_message: str = ""
        self._updating_list: bool = False

    @property
    def queue_items(self) -> list[LedgerItem]:
        return list(self._items)

    @property
    def current_item(self) -> LedgerItem | None:
        if not self._items:
            return None
        idx = max(0, min(self._selected_index, len(self._items) - 1))
        return self._items[idx]

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static("", id="graveyard-banner", markup=False)
        with Horizontal(id="main-split"):
            with Vertical(id="queue-pane"):
                yield Static("Triage Queue (0)", id="queue-title", markup=False)
                yield OptionList(id="queue-list")
            with Vertical(id="detail-pane"):
                yield Static("", id="item-detail", markup=False)
        yield Static("", id="status-bar", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        self._load_queue(select_item_id=self._initial_item_id)

    def _load_queue(self, *, select_item_id: str | None = None) -> None:
        now = utc_now()
        active_bucket = LedgerStore(self.paths, self.permissions).list_active()
        filtered: list[LedgerItem] = []
        for item in active_bucket:
            is_due_snoozed = item.status == "snoozed" and (
                item.snoozed_until is None or item.snoozed_until <= now
            )
            is_pinned_initial = (
                self._include_initial
                and self._initial_item_id is not None
                and item.id == self._initial_item_id
            )
            if item.status in {"active", "backlog"} or is_due_snoozed or is_pinned_initial:
                filtered.append(item)

        self._items = sorted(filtered, key=_queue_sort_key)

        if not self._items:
            self._selected_index = 0
        elif select_item_id is not None:
            match_idx = next(
                (idx for idx, it in enumerate(self._items) if it.id == select_item_id),
                None,
            )
            if match_idx is not None:
                self._selected_index = match_idx
            else:
                self._selected_index = max(0, min(self._selected_index, len(self._items) - 1))
        else:
            self._selected_index = max(0, min(self._selected_index, len(self._items) - 1))

        self._render_ui()

    def _render_ui(self) -> None:
        title_widget = self.query_one("#queue-title", Static)
        option_list = self.query_one("#queue-list", OptionList)
        title_widget.update(f"Triage Queue ({len(self._items)})")

        self._updating_list = True
        try:
            option_list.clear_options()
            for item in self._items:
                option_list.add_option(Option(Text(_format_queue_label(item)), id=item.id))
            if self._items:
                option_list.highlighted = self._selected_index
        finally:
            self._updating_list = False

        self._render_detail_and_banner()
        self._render_status()

    def _render_detail_and_banner(self) -> None:
        detail = self.query_one("#item-detail", Static)
        banner = self.query_one("#graveyard-banner", Static)

        item = self.current_item
        if item is None:
            detail.update("Queue is empty. No open loops requiring triage.")
            banner.update("")
            banner.display = False
            return

        classification = classify_item(
            item,
            permissions=self.permissions,
            config=self.config,
        )
        lines = [
            f"Title:    {item.title}",
            f"ID:       {item.id}",
            (
                f"Priority: P{item.priority}    Status: {item.status}    "
                f"Backlog: {item.backlog_count}x"
            ),
            f"Tier:     {classification.tier} (action: {classification.action_type or 'none'})",
            f"Reason:   {classification.reason}",
        ]
        if classification.risk_flags:
            lines.append(f"Risks:    {', '.join(classification.risk_flags)}")
        if item.project:
            lines.append(f"Project:  {item.project}")
        if item.source or item.source_id:
            src_text = item.source or "manual"
            if item.source_id:
                src_text = f"{src_text} ({item.source_id})"
            lines.append(f"Source:   {src_text}")
        if item.tags:
            lines.append(f"Tags:     {', '.join(item.tags)}")
        if item.snoozed_until:
            lines.append(f"Snoozed:  {item.snoozed_until.isoformat()}")
        if item.handoff_ref:
            lines.append(f"Handoff:  {item.handoff_ref}")
        lines.append(f"Updated:  {item.updated_at.isoformat()}")
        lines.append("")
        lines.append(item.body.strip() if item.body.strip() else "(no body)")
        detail.update("\n".join(lines))

        if item.graveyard_candidate:
            prompt = say("graveyard_prompt", self.config.humor, count=item.backlog_count)
            banner.update(f"{prompt}  [D] Dismiss / [B] Keep in backlog")
            banner.display = True
        else:
            banner.update("")
            banner.display = False

    def _render_status(self) -> None:
        status_bar = self.query_one("#status-bar", Static)
        default_hint = (
            "Keys: [A] Approve  [L] Snooze  [B] Backlog  [D] Dismiss  "
            "[H] Handoff  [J/K] Navigate  [R] Reload  [Q] Quit"
        )
        status_bar.update(self._status_message or default_hint)

    def _set_status(self, message: str) -> None:
        self._status_message = message
        self._render_status()

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if self._updating_list or not self._items:
            return
        if 0 <= event.option_index < len(self._items):
            self._selected_index = event.option_index
            self._render_detail_and_banner()

    def action_next_item(self) -> None:
        if not self._items:
            return
        self._selected_index = (self._selected_index + 1) % len(self._items)
        option_list = self.query_one("#queue-list", OptionList)
        self._updating_list = True
        try:
            option_list.highlighted = self._selected_index
        finally:
            self._updating_list = False
        self._render_detail_and_banner()

    def action_prev_item(self) -> None:
        if not self._items:
            return
        self._selected_index = (self._selected_index - 1) % len(self._items)
        option_list = self.query_one("#queue-list", OptionList)
        self._updating_list = True
        try:
            option_list.highlighted = self._selected_index
        finally:
            self._updating_list = False
        self._render_detail_and_banner()

    def action_reload(self) -> None:
        current = self.current_item
        self._status_message = "Reloaded queue from disk."
        self._load_queue(select_item_id=current.id if current else None)

    def action_approve(self) -> None:
        item = self.current_item
        if item is None:
            self._set_status("Queue is empty; nothing to approve.")
            return
        try:
            staged = stage_action(
                self.paths,
                item.id,
                config=self.config,
                permissions=self.permissions,
            )
            result = execute_staged_action(
                self.paths,
                staged,
                config=self.config,
                permissions=self.permissions,
                secrets=self.secrets,
                gh_runner=self.gh_runner,
                smtp_factory=self.smtp_factory,
                clipboard_fn=self.clipboard_fn,
                handoff_runner=self.handoff_runner,
            )
        except (PermissionDeniedError, KeyError, ValueError) as exc:
            self._set_status(f"Approve failed: {exc}")
            return

        if result.status == "executed":
            if item.id == self._initial_item_id:
                self._include_initial = False
            self._status_message = f"[Approved] {result.message}"
            self._load_queue()
        elif result.status == "handoff_dispatched":
            self._status_message = f"[Handoff] {result.message}"
            self._load_queue(select_item_id=item.id)
        elif result.status == "escalated":
            self._status_message = (
                f"[Tier 3 Escalated] {result.message} Use [H] for handoff override or [D] dismiss."
            )
            self._load_queue(select_item_id=item.id)
        elif result.status == "skipped_duplicate":
            self._status_message = f"[Skipped duplicate] {result.message}"
            self._load_queue(select_item_id=item.id)
        else:
            self._status_message = f"[{result.status}] {result.message}"
            self._load_queue(select_item_id=item.id)

    def action_later(self) -> None:
        item = self.current_item
        if item is None:
            self._set_status("Queue is empty; nothing to snooze.")
            return
        hours = self.config.actions.snooze_default_hours
        wake_at = utc_now() + timedelta(hours=hours)
        updated = LedgerStore(self.paths, self.permissions).snooze(
            item.id, wake_at, actor="human"
        )
        IndexDB(self.paths.index_db_file).rebuild_from_disk(self.paths)
        if item.id == self._initial_item_id:
            self._include_initial = False
        self._status_message = (
            f"Snoozed [{updated.id}] for {hours}h "
            f"(until {wake_at.strftime('%Y-%m-%d %H:%M UTC')})."
        )
        self._load_queue()

    def action_backlog(self) -> None:
        item = self.current_item
        if item is None:
            self._set_status("Queue is empty; nothing to move to backlog.")
            return
        next_item_id: str | None = None
        if len(self._items) > 1:
            next_item_id = self._items[(self._selected_index + 1) % len(self._items)].id

        updated = LedgerStore(self.paths, self.permissions).move_to_backlog(
            item.id, actor="human"
        )
        IndexDB(self.paths.index_db_file).rebuild_from_disk(self.paths)

        if updated.graveyard_candidate:
            self._status_message = say(
                "graveyard_prompt",
                self.config.humor,
                count=updated.backlog_count,
            )
            self._load_queue(select_item_id=updated.id)
            return

        self._status_message = f"Moved [{updated.id}] to backlog ({updated.backlog_count}x)."
        target_id = next_item_id if next_item_id is not None else updated.id
        self._load_queue(select_item_id=target_id)

    def action_dismiss(self) -> None:
        item = self.current_item
        if item is None:
            self._set_status("Queue is empty; nothing to dismiss.")
            return
        updated = LedgerStore(self.paths, self.permissions).close(
            item.id, status="dismissed", actor="human"
        )
        IndexDB(self.paths.index_db_file).rebuild_from_disk(self.paths)
        if item.id == self._initial_item_id:
            self._include_initial = False
        self._status_message = f"Dismissed [{updated.id}] {updated.title}."
        self._load_queue()

    def action_handoff(self) -> None:
        item = self.current_item
        if item is None:
            self._set_status("Queue is empty; nothing to hand off.")
            return
        try:
            staged = stage_action(
                self.paths,
                item.id,
                override_tier="tier_2_handoff",
                config=self.config,
                permissions=self.permissions,
            )
            result = execute_staged_action(
                self.paths,
                staged,
                config=self.config,
                permissions=self.permissions,
                secrets=self.secrets,
                gh_runner=self.gh_runner,
                smtp_factory=self.smtp_factory,
                clipboard_fn=self.clipboard_fn,
                handoff_runner=self.handoff_runner,
            )
        except (PermissionDeniedError, KeyError, ValueError) as exc:
            self._set_status(f"Handoff failed: {exc}")
            return

        prefix = "[Skipped duplicate]" if result.status == "skipped_duplicate" else "[Handoff]"
        self._status_message = f"{prefix} {result.message}"
        self._load_queue(select_item_id=item.id)

    def action_quit(self) -> None:
        self.exit()
