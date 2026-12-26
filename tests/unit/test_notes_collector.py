"""Unit tests for the local Notes / Markdown vault collector."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from janus_wake.collectors.builtin.notes import collect_notes
from janus_wake.models.delta import CollectorRequest


def test_notes_collector_baselines_then_detects_create_update_crlf_and_delete(
    tmp_path: Path,
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / ".obsidian").mkdir()
    (vault / ".obsidian" / "workspace.md").write_text("ignore me", encoding="utf-8")
    note_a = vault / "alpha.md"
    note_a.write_text("# Alpha Note\nInitial body.\n", encoding="utf-8")

    now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)

    # First run silently baselines existing files (prevents 5,000-note vault flood).
    req1 = CollectorRequest(
        collector_id="notes",
        config={"folders": [str(vault)], "project": "Janus"},
        now=now,
    )
    resp1 = collect_notes(req1)
    assert resp1.health == "ok"
    assert resp1.items == []
    assert resp1.next_cursor is not None
    assert len(resp1.next_cursor["files"]) == 1  # .obsidian ignored

    # Re-run unchanged -> zero deltas.
    req2 = req1.model_copy(update={"cursor": resp1.next_cursor})
    resp2 = collect_notes(req2)
    assert resp2.items == []

    # CRLF conversion without content change -> zero deltas!
    note_a.write_bytes(b"# Alpha Note\r\nInitial body.\r\n")
    req3 = req1.model_copy(update={"cursor": resp2.next_cursor})
    resp3 = collect_notes(req3)
    assert resp3.items == []

    # Real edit (different content/length avoids NTFS same-tick mtime collision) + new file.
    note_a.write_text("# Alpha Note\nUpdated body with new details.\n", encoding="utf-8")
    note_b = vault / "beta.md"
    note_b.write_text("# Beta\nSecond note.\n", encoding="utf-8")
    req4 = req1.model_copy(update={"cursor": resp3.next_cursor})
    resp4 = collect_notes(req4)
    kinds = {item.kind for item in resp4.items}
    assert kinds == {"note_updated", "note_created"}

    # Deleting beta.md -> op='delete'.
    note_b.unlink()
    req5 = req1.model_copy(update={"cursor": resp4.next_cursor})
    resp5 = collect_notes(req5)
    assert len(resp5.items) == 1
    assert resp5.items[0].op == "delete"
    assert resp5.items[0].kind == "note_deleted"


def test_notes_collector_empty_folders_is_opt_in_noop() -> None:
    resp = collect_notes(CollectorRequest(collector_id="notes", config={}))
    assert resp.health == "ok"
    assert resp.items == []
