"""Unit tests for disposable SQLite FTS5 IndexDB."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from janus_wake.core.paths import JanusPaths
from janus_wake.models.ledger import LedgerItem
from janus_wake.storage.brain_fs import BrainFS
from janus_wake.storage.cursor_store import CursorStore
from janus_wake.storage.index_db import IndexDB, check_fts5_support, sanitize_fts_query
from janus_wake.storage.ledger_store import LedgerStore


def test_fts5_available_and_query_sanitizer() -> None:
    check_fts5_support()
    assert sanitize_fts_query('C++ PR #42 "auth:bug"') == '"C++" "PR" "#42" """auth:bug"""'
    assert sanitize_fts_query("   ") == ""


def test_wipe_and_rebuild_matches_disk_and_preserves_cursors(tmp_path: Path) -> None:
    paths = JanusPaths(root=tmp_path / ".janus")
    paths.ensure_layout()

    fs = BrainFS(paths)
    fs.write_markdown(
        "wake_agent",
        "memory/semantic/sqlite-notes.md",
        {"kind": "semantic", "title": "SQLite Notes", "project": "Janus", "tags": ["db", "fts5"]},
        "Use FTS5 unicode61 tokenizer for local C++ and Python search.",
    )
    fs.append_episodic(date(2026, 12, 26), "Sync", "Checked auth:bug PR #42.")
    fs.write_manual_capture("Remember to benchmark qwen3:8b", project="Janus", tags=["ollama"])

    ledger = LedgerStore(paths)
    ledger.save(LedgerItem(title="Verify RTX 3070 VRAM budget", priority=4, project="Janus"))

    cursors = CursorStore(paths.cursors_dir)
    cursors.save("github", {"etag": 'W/"abc"'})

    db = IndexDB(paths.index_db_file)
    stats1 = db.rebuild_from_disk(paths)
    assert stats1.documents_indexed == 4
    assert stats1.ledger_indexed == 1

    before = db.search("C++")
    assert len(before) == 1
    assert before[0].project == "Janus"

    # Special characters must never throw FTS5 syntax errors.
    assert len(db.search("auth:bug #42")) == 1
    assert len(db.search("qwen3:8b")) == 1

    # Simulate `janus gaslight` wiping .index/
    stats2 = db.wipe_and_rebuild(paths)
    assert stats2.documents_indexed == stats1.documents_indexed
    assert stats2.ledger_indexed == stats1.ledger_indexed
    after = db.search("C++")
    assert [r.doc_id for r in after] == [r.doc_id for r in before]
    assert db.query_ledger(statuses=("active",), project="Janus")[0]["title"].startswith("Verify")

    # Durable cursors remain completely untouched!
    assert cursors.load("github") == {"etag": 'W/"abc"'}
