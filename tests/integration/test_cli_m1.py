"""Integration tests covering Milestone 1 CLI workflows end-to-end."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from typer.testing import CliRunner

from janus_wake.cli.app import app
from janus_wake.core.paths import JanusPaths
from janus_wake.storage.brain_fs import BrainFS
from janus_wake.storage.cache_store import CacheStore
from janus_wake.storage.cursor_store import CursorStore
from janus_wake.storage.ledger_store import LedgerStore

runner = CliRunner()


def test_m1_cli_workflow_end_to_end(tmp_path: Path) -> None:
    home = tmp_path / ".janus"
    res_init = runner.invoke(
        app,
        [
            "init",
            "--home",
            str(home),
            "--name",
            "Mayenk",
            "--projects",
            "Janus",
            "--humor",
            "dry",
            "--non-interactive",
        ],
    )
    assert res_init.exit_code == 0, res_init.output

    # Quick capture with --task creates both inbox delta and active ledger item.
    res_note = runner.invoke(
        app,
        [
            "note",
            "Benchmark gemma4:e4b-it-qat vs qwen3:8b",
            "--home",
            str(home),
            "--project",
            "Janus",
            "--tags",
            "ollama,bench",
            "--task",
            "--priority",
            "4",
        ],
    )
    assert res_note.exit_code == 0, res_note.output
    assert "opened ledger loop" in res_note.output

    # Search finds it immediately via FTS5.
    res_search = runner.invoke(
        app,
        ["search", "gemma4:e4b-it-qat", "--home", str(home), "--project", "Janus"],
    )
    assert res_search.exit_code == 0, res_search.output
    assert "Benchmark gemma4:e4b-it-qat" in res_search.output

    # Seed episodic log, cache entry, and cursor.
    paths = JanusPaths(root=home)
    BrainFS(paths).append_episodic(date.today(), "Setup", "Milestone 1 live.")
    CacheStore(paths.cache_dir).set("k1", {"v": 1}, ttl_seconds=600)
    CursorStore(paths.cursors_dir).save("notes", {"count": 5})

    res_back = runner.invoke(app, ["look-back", "--home", str(home), "--days", "7"])
    assert res_back.exit_code == 0
    assert "Milestone 1 live." in res_back.output

    res_ahead = runner.invoke(app, ["look-ahead", "--home", str(home)])
    assert res_ahead.exit_code == 0
    assert "Benchmark gemma4:e4b-it-qat" in res_ahead.output

    # Gaslight rebuilds index while keeping cursors intact.
    res_gaslight = runner.invoke(app, ["gaslight", "--home", str(home)])
    assert res_gaslight.exit_code == 0
    assert "gaslit" in res_gaslight.output.lower()
    assert CursorStore(paths.cursors_dir).load("notes") == {"count": 5}

    # Amnesia purges cache.
    res_amnesia = runner.invoke(app, ["amnesia", "--home", str(home)])
    assert res_amnesia.exit_code == 0
    assert "evicted" in res_amnesia.output.lower()
    assert CacheStore(paths.cache_dir).get("k1") is None

    # Move ledger item to backlog 3x -> status --honest calls it out.
    store = LedgerStore(paths)
    item = store.list_active()[0]
    for _ in range(3):
        store.move_to_backlog(item.id)
    res_status = runner.invoke(app, ["status", "--home", str(home), "--honest"])
    assert res_status.exit_code == 0
    assert "Graveyard candidates" in res_status.output

    # Gatekeep passes cleanly with 0 errors.
    res_gate = runner.invoke(app, ["gatekeep", "--home", str(home)])
    assert res_gate.exit_code == 0, res_gate.output
    assert "0 error(s), 0 warning(s)" in res_gate.output


def test_gatekeep_fails_on_embedded_secret(tmp_path: Path) -> None:
    home = tmp_path / ".janus"
    runner.invoke(app, ["init", "--home", str(home), "--no-git", "--non-interactive"])
    cfg_file = home / "janus.yaml"
    cfg_file.write_text(
        cfg_file.read_text(encoding="utf-8") + "# leaked: sk-1234567890abcdefghijklmnop\n",
        encoding="utf-8",
    )
    res = runner.invoke(app, ["gatekeep", "--home", str(home)])
    assert res.exit_code == 1
    assert "secret_in_config" in res.output
