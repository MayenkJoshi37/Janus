"""Unit tests for core paths, ULIDs, Windows filename rules, and layout scaffolding."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from janus_wake.core.paths import (
    JanusPaths,
    generate_id,
    normalize_text,
    safe_slug,
    safe_utc_stamp,
    validate_filename_component,
)


def test_safe_utc_stamp_has_no_colons() -> None:
    stamp = safe_utc_stamp(datetime(2026, 12, 26, 12, 54, 12, tzinfo=UTC))
    assert stamp == "20261226T125412Z"
    assert ":" not in stamp


def test_normalize_text_converts_crlf_and_cr() -> None:
    assert normalize_text("a\r\nb\rc\n") == "a\nb\nc\n"


def test_generate_id_is_sortable_and_unique_within_same_ms() -> None:
    ids = [generate_id(timestamp_ms=1_700_000_000_000) for _ in range(50)]
    assert len(ids) == len(set(ids))
    assert all(len(i) == 26 for i in ids)
    assert ids == sorted(ids)


@pytest.mark.parametrize(
    "bad_name",
    [
        "",
        ".",
        "..",
        "a/b",
        "a\\b",
        "file:stream",
        "trailing.",
        "trailing ",
        "CON",
        "nul.txt",
        "COM1",
        "lpt9.md",
        "bad\x00name",
        "what?",
    ],
)
def test_validate_filename_component_rejects_unsafe_names(bad_name: str) -> None:
    with pytest.raises(ValueError):
        validate_filename_component(bad_name)


def test_validate_filename_component_accepts_safe_names() -> None:
    assert validate_filename_component("2026-12-26.md") == "2026-12-26.md"
    assert validate_filename_component("project_alpha.v2.md") == "project_alpha.v2.md"


def test_safe_slug_handles_reserved_names_and_punctuation() -> None:
    assert safe_slug("My Cool Project!!!") == "my-cool-project"
    assert safe_slug("CON") == "con-item"
    assert safe_slug("   ") == "item"


def test_ensure_layout_creates_tree_and_gitignore(tmp_path: Path) -> None:
    paths = JanusPaths(root=tmp_path / ".janus")
    paths.ensure_layout()

    for directory in paths.all_directories():
        assert directory.is_dir()

    gitignore = paths.gitignore_file.read_text(encoding="utf-8")
    for pattern in (
        ".index/",
        ".env",
        "state/cache/",
        "state/inbox/",
        "state/cursors/",
        "state/BRIEFING.md",
    ):
        assert pattern in gitignore
