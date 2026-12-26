"""Unit tests for deterministic noise filter, salience scoring, and dedup."""

from __future__ import annotations

from datetime import UTC, datetime

from janus_wake.collectors.filter import NoiseFilterConfig, compute_salience, filter_and_dedup
from janus_wake.models.delta import DeltaItem


def _item(**overrides: object) -> DeltaItem:
    defaults: dict[str, object] = {
        "id": "x1",
        "op": "upsert",
        "kind": "github_issue",
        "title": "Fix login redirect",
        "summary": "Users hit 404 after SSO.",
        "timestamp": datetime(2026, 12, 26, 12, 0, tzinfo=UTC),
    }
    defaults.update(overrides)
    return DeltaItem(**defaults)  # type: ignore[arg-type]


def test_filter_drops_bots_muted_projects_and_duplicates() -> None:
    cfg = NoiseFilterConfig(ignore_projects=["noisy-repo"], ignore_title_patterns=[r"^chore:"])
    bot_item = _item(id="b1", author="dependabot[bot]", title="Bump pytest")
    muted_proj = _item(id="p1", project="noisy-repo", title="Normal title")
    chore_item = _item(id="c1", title="chore: update lockfile")
    good_a = _item(id="g1", title="Real bug", author="alice")
    good_dup = _item(id="g1", title="Real bug", author="alice")

    accepted, dropped, dups = filter_and_dedup(
        [bot_item, muted_proj, chore_item, good_a, good_dup],
        seen_hashes=set(),
        noise_config=cfg,
    )
    assert [i.id for i in accepted] == ["g1"]
    assert len(dropped) == 3
    assert dups == 1


def test_salience_boosts_resolve_and_mentions_and_penalizes_bulk() -> None:
    plain = compute_salience(_item(priority_hint=3))
    review = compute_salience(_item(priority_hint=3, tags=["review-requested"]))
    resolved = compute_salience(_item(priority_hint=3, op="resolve"))
    bulk = compute_salience(_item(priority_hint=3, tags=["bulk", "newsletter"]))

    assert review > plain
    assert resolved > plain
    assert bulk < plain
