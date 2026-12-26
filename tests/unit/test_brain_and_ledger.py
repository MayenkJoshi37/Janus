"""Unit tests for BrainFS frontmatter I/O, episodic logs, and LedgerStore."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from janus_wake.core.paths import JanusPaths
from janus_wake.core.permissions import PermissionDeniedError
from janus_wake.models.ledger import LedgerItem
from janus_wake.storage.brain_fs import BrainFS, parse_frontmatter, render_frontmatter
from janus_wake.storage.ledger_store import LedgerStore


def test_frontmatter_round_trip_crlf_and_plain_md() -> None:
    raw = "---\r\ntitle: Hello\r\ntags:\r\n- dev\r\n---\r\n\r\nBody line 1\r\n"
    meta, body = parse_frontmatter(raw)
    assert meta == {"title": "Hello", "tags": ["dev"]}
    assert body == "Body line 1\n"

    rendered = render_frontmatter(meta, body)
    assert "\r" not in rendered
    assert parse_frontmatter(rendered) == (meta, "Body line 1\n")

    plain_meta, plain_body = parse_frontmatter("# Just markdown\nHello")
    assert plain_meta == {}
    assert plain_body == "# Just markdown\nHello"


def test_brain_fs_enforces_write_tiers(tmp_path: Path) -> None:
    paths = JanusPaths(root=tmp_path / ".janus")
    paths.ensure_layout()
    fs = BrainFS(paths)

    with pytest.raises(PermissionDeniedError):
        fs.write_text("wake_agent", "core/identity.md", "sneaky overwrite")

    saved = fs.append_episodic(
        date(2026, 12, 26),
        "Morning Wake",
        "Reviewed 2 PRs.",
        sources=["gh-1"],
    )
    assert saved.exists()
    fs.append_episodic(
        date(2026, 12, 26),
        "Afternoon Wake",
        "Closed 1 issue.",
        sources=["gh-2"],
    )
    meta, body = fs.read_markdown(saved)
    assert meta["sources"] == ["gh-1", "gh-2"]
    assert "Morning Wake" in body
    assert "Afternoon Wake" in body


def test_ledger_store_active_archive_move_and_overview(tmp_path: Path) -> None:
    paths = JanusPaths(root=tmp_path / ".janus")
    paths.ensure_layout()
    store = LedgerStore(paths)

    item = LedgerItem(title="Ship Milestone 1", priority=5, project="Janus")
    active_path = store.save(item)
    assert active_path.parent == paths.ledger_active_dir
    assert "Ship Milestone 1" in paths.ledger_overview_file.read_text(encoding="utf-8")

    # Snooze then backlog 3x -> graveyard candidate
    now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    store.snooze(item.id, now + timedelta(hours=4))
    assert store.get(item.id).status == "snoozed"  # type: ignore[union-attr]

    for _ in range(3):
        updated = store.move_to_backlog(item.id)
    assert updated.graveyard_candidate is True
    assert "Graveyard Candidates (3x+ Backlog) (1)" in paths.ledger_overview_file.read_text(
        encoding="utf-8"
    )

    # Close -> moved atomically to archive/ and removed from active/
    closed = store.close(item.id, "done")
    assert closed.status == "done"
    assert not (paths.ledger_active_dir / f"{item.id}.md").exists()
    assert (paths.ledger_archive_dir / f"{item.id}.md").is_file()
    assert len(store.list_active()) == 0
    assert len(store.list_archive()) == 1
