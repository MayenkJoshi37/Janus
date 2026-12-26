"""Core memory, search, ledger, Git, and status CLI commands."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Annotated

import typer

from janus_wake.core.config import HumorMode, load_config
from janus_wake.core.paths import JanusPaths, utc_now
from janus_wake.core.persona import say
from janus_wake.engine.tokens import TokenLedger
from janus_wake.models.ledger import LedgerItem
from janus_wake.storage.brain_fs import BrainFS
from janus_wake.storage.cache_store import CacheStore
from janus_wake.storage.cursor_store import CursorStore
from janus_wake.storage.git_ops import GitOps
from janus_wake.storage.index_db import IndexDB
from janus_wake.storage.ledger_store import LedgerStore

HomeOpt = Annotated[
    Path | None,
    typer.Option("--home", help="Target Janus directory (defaults to $JANUS_HOME or ~/.janus)."),
]


def _require_paths(home: Path | None) -> JanusPaths:
    paths = JanusPaths.from_env(home)
    if not paths.root.exists():
        typer.echo(
            f"Janus brain not found at {paths.root}. Run `janus init` first.",
            err=True,
        )
        raise typer.Exit(code=1)
    return paths


def _humor_mode(paths: JanusPaths) -> HumorMode:
    if paths.config_file.exists():
        try:
            return load_config(paths.config_file).humor
        except ValueError:
            return "off"
    return "subtle"


def note_command(
    text: Annotated[str, typer.Argument(help="Note or quick-capture text.")],
    home: HomeOpt = None,
    project: Annotated[str | None, typer.Option("--project", "-p", help="Project tag.")] = None,
    tags: Annotated[
        str | None, typer.Option("--tags", "-t", help="Comma-separated tags.")
    ] = None,
    task: Annotated[
        bool,
        typer.Option("--task", help="Also create an active open-loop item in the ledger."),
    ] = False,
    priority: Annotated[
        int,
        typer.Option("--priority", min=1, max=5, help="Priority 1 (low) to 5 (critical)."),
    ] = 3,
) -> None:
    """Capture a quick note into state/inbox/ (and optionally open a ledger loop)."""
    paths = _require_paths(home)
    tag_list = [t.strip() for t in (tags or "").split(",") if t.strip()]
    fs = BrainFS(paths)
    delta, delta_path = fs.write_manual_capture(
        text,
        project=project,
        tags=tag_list,
        priority_hint=priority,
    )

    ledger_id: str | None = None
    if task:
        store = LedgerStore(paths)
        item = LedgerItem(
            title=delta.title,
            priority=priority,
            project=project,
            source="manual",
            source_id=delta.id,
            tags=tag_list,
            body=delta.summary,
        )
        store.save(item, actor="human")
        ledger_id = item.id

    IndexDB(paths.index_db_file).rebuild_from_disk(paths)

    msg = f"Captured note {delta.id} -> {delta_path.relative_to(paths.root).as_posix()}"
    if ledger_id:
        msg += f" (opened ledger loop {ledger_id})"
    typer.echo(msg)


def search_command(
    query: Annotated[str, typer.Argument(help="Search query (FTS5).")],
    home: HomeOpt = None,
    kind: Annotated[
        str | None,
        typer.Option(
            "--kind",
            help="Filter kind: core|project|semantic|episodic|proposal|ledger_active|inbox.",
        ),
    ] = None,
    project: Annotated[str | None, typer.Option("--project", "-p", help="Project tag.")] = None,
    limit: Annotated[int, typer.Option("--limit", "-n", min=1, max=100)] = 20,
) -> None:
    """Search Markdown truth, ledger items, and inbox captures via SQLite FTS5."""
    paths = _require_paths(home)
    db = IndexDB(paths.index_db_file)
    db.ensure_built(paths)
    results = db.search(query, kind=kind, project=project, limit=limit)
    if not results:
        typer.echo("No matches found.")
        return
    for res in results:
        proj = f" [project:{res.project}]" if res.project else ""
        typer.echo(f"{res.doc_id} ({res.kind}){proj} — {res.title}")
        if res.snippet:
            clean_snip = " ".join(res.snippet.split())
            typer.echo(f"  {clean_snip}")


def look_back_command(
    home: HomeOpt = None,
    days: Annotated[int, typer.Option("--days", "-d", min=1, max=365)] = 7,
) -> None:
    """Inspect recent consolidated episodic memory logs."""
    paths = _require_paths(home)
    if not paths.episodic_dir.exists():
        typer.echo("No episodic memory logs yet.")
        return

    cutoff = (utc_now() - timedelta(days=days)).date()
    entries = sorted(paths.episodic_dir.glob("*.md"), reverse=True)
    shown = 0
    for path in entries:
        stem = path.stem
        try:
            entry_date = utc_now().strptime(stem, "%Y-%m-%d").date()
        except ValueError:
            continue
        if entry_date < cutoff:
            continue
        shown += 1
        typer.echo(f"=== {path.relative_to(paths.root).as_posix()} ===")
        typer.echo(path.read_text(encoding="utf-8").strip())
        typer.echo("")

    if shown == 0:
        typer.echo(f"No episodic memory logs in the last {days} day(s).")


def look_ahead_command(
    home: HomeOpt = None,
    days: Annotated[int, typer.Option("--days", "-d", min=1, max=90)] = 7,
) -> None:
    """Preview active and upcoming snoozed open loops."""
    paths = _require_paths(home)
    store = LedgerStore(paths)
    active_bucket = store.list_active()
    horizon = utc_now() + timedelta(days=days)

    active = [i for i in active_bucket if i.status == "active"]
    snoozed_due = [
        i
        for i in active_bucket
        if i.status == "snoozed" and i.snoozed_until and i.snoozed_until <= horizon
    ]
    backlog = [i for i in active_bucket if i.status == "backlog"]

    typer.echo(f"Active open loops ({len(active)}):")
    if not active:
        typer.echo("  (none)")
    for item in active:
        typer.echo(f"  [{item.id}] P{item.priority} {item.title}")

    if snoozed_due:
        typer.echo(f"\nSnoozed waking within {days} day(s) ({len(snoozed_due)}):")
        for item in snoozed_due:
            when = item.snoozed_until.isoformat() if item.snoozed_until else "?"
            typer.echo(f"  [{item.id}] P{item.priority} {item.title} (until {when})")

    if backlog:
        typer.echo(f"\nBacklog ({len(backlog)}):")
        for item in backlog:
            flag = " [graveyard-candidate]" if item.graveyard_candidate else ""
            typer.echo(f"  [{item.id}] P{item.priority} {item.title} ({item.backlog_count}x){flag}")

    from janus_wake.engine.briefing import load_pending_deltas

    cal_events = [
        d
        for d in load_pending_deltas(paths)
        if d.item.kind == "ics_event" and d.item.timestamp <= horizon
    ]
    if cal_events:
        cal_events.sort(key=lambda d: d.item.timestamp)
        typer.echo(f"\nUpcoming calendar events ({len(cal_events)}):")
        for evt in cal_events[:10]:
            when = evt.item.timestamp.strftime("%Y-%m-%d %H:%M UTC")
            typer.echo(f"  - {when}: {evt.item.title}")


def reindex_command(home: HomeOpt = None) -> None:
    """Delete .index/janus.db and rebuild cleanly from Markdown truth (cursors untouched)."""
    paths = _require_paths(home)
    mode = _humor_mode(paths)
    stats = IndexDB(paths.index_db_file).wipe_and_rebuild(paths)
    typer.echo(
        say(
            "gaslight_done",
            mode,
            docs=stats.documents_indexed,
            ledger=stats.ledger_indexed,
        )
    )


def cache_purge_command(home: HomeOpt = None) -> None:
    """Purge all ephemeral collector cache files in state/cache/."""
    paths = _require_paths(home)
    mode = _humor_mode(paths)
    removed = CacheStore(paths.cache_dir).purge()
    typer.echo(say("amnesia_done", mode, count=removed))


def diff_command(
    home: HomeOpt = None,
    rev: Annotated[str | None, typer.Option("--rev", help="Compare against Git revision.")] = None,
) -> None:
    """Show Git diff inside the Janus brain repository."""
    paths = _require_paths(home)
    git = GitOps(paths.root)
    if not git.is_repo():
        typer.echo("Janus brain is not a Git repository.", err=True)
        raise typer.Exit(code=1)
    res = git.diff(rev=rev)
    if not res.ok:
        typer.echo(res.stderr.strip() or "git diff failed", err=True)
        raise typer.Exit(code=res.returncode or 1)
    typer.echo(res.stdout or "No uncommitted differences.")


def revert_command(
    ref: Annotated[str, typer.Argument(help="Git commit/ref to revert.")] = "HEAD",
    home: HomeOpt = None,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip confirmation prompt.")] = False,
) -> None:
    """Safely revert a commit in the Janus brain repository (non-destructive)."""
    paths = _require_paths(home)
    git = GitOps(paths.root)
    if not git.is_repo():
        typer.echo("Janus brain is not a Git repository.", err=True)
        raise typer.Exit(code=1)
    if not yes and not typer.confirm(f"Revert commit '{ref}' in {paths.root}?"):
        typer.echo("Aborted.")
        raise typer.Exit()
    res = git.revert(ref)
    if not res.ok:
        typer.echo(res.stderr.strip() or "git revert failed", err=True)
        raise typer.Exit(code=res.returncode or 1)
    IndexDB(paths.index_db_file).rebuild_from_disk(paths)
    typer.echo(f"Reverted '{ref}' and refreshed search index.")


def status_command(
    home: HomeOpt = None,
    honest: Annotated[
        bool,
        typer.Option("--honest", help="Blunt summary of overdue loops and backlog graveyard."),
    ] = False,
) -> None:
    """Show Janus brain health, counts, and open-loop summary."""
    paths = _require_paths(home)
    mode = _humor_mode(paths)
    db = IndexDB(paths.index_db_file)
    db.ensure_built(paths)
    counts = db.counts()

    docs = counts["documents_by_kind"]
    ledger = counts["ledger_by_status"]
    total_docs = sum(docs.values())
    cursors = CursorStore(paths.cursors_dir).list_collectors()
    cache_files = len(list(paths.cache_dir.glob("*.json"))) if paths.cache_dir.exists() else 0
    inbox_files = len(list(paths.inbox_dir.glob("*.json"))) if paths.inbox_dir.exists() else 0
    git = GitOps(paths.root)

    typer.echo(f"Brain:   {paths.root}")
    rebuilt = counts["last_rebuild_at"] or "never"
    typer.echo(f"Index:   {total_docs} doc(s) (last rebuild: {rebuilt})")
    typer.echo(
        "Ledger:  "
        f"{ledger.get('active', 0)} active, "
        f"{ledger.get('snoozed', 0)} snoozed, "
        f"{ledger.get('backlog', 0)} backlog, "
        f"{counts['graveyard_candidates']} graveyard-candidate(s)"
    )
    typer.echo(
        f"Runtime: {inbox_files} inbox delta(s), {len(cursors)} cursor(s), "
        f"{cache_files} cache entry(ies), git={'yes' if git.is_repo() else 'no'}"
    )
    usage = TokenLedger(paths.usage_ledger_file)
    totals = usage.totals()
    spent_today = usage.daily_spent()
    daily_cap = (
        load_config(paths.config_file).wake.max_daily_tokens if paths.config_file.exists() else 0
    )
    cap_label = f"/{daily_cap}" if daily_cap else ""
    typer.echo(
        f"Tokens:  {spent_today}{cap_label} spent today | "
        f"{totals['short_circuits']} empty wake(s) skipped "
        f"(~{totals['total_saved_tokens']} tokens saved)"
    )

    if honest:
        now = utc_now()
        active_items = LedgerStore(paths).list_active()
        stale = [
            i
            for i in active_items
            if i.status == "active" and (now - i.updated_at) >= timedelta(days=7)
        ]
        due_snoozed = [
            i
            for i in active_items
            if i.status == "snoozed"
            and i.snoozed_until is not None
            and i.snoozed_until <= now
        ]
        backlog_items = [
            i for i in active_items if i.status == "backlog" and not i.graveyard_candidate
        ]
        graveyard = [i for i in active_items if i.graveyard_candidate]
        typer.echo("")
        if not stale and not due_snoozed and not backlog_items and not graveyard:
            typer.echo(say("honest_clean", mode))
            return
        if stale:
            typer.echo(f"Stale active loops (untouched 7+ days): {len(stale)}")
            for item in stale:
                age_days = (now - item.updated_at).days
                typer.echo(f"  [{item.id}] P{item.priority} {item.title} ({age_days}d old)")
        if due_snoozed:
            typer.echo(f"Due/overdue snoozed items: {len(due_snoozed)}")
            for item in due_snoozed:
                when = item.snoozed_until.isoformat() if item.snoozed_until else "?"
                typer.echo(f"  [{item.id}] P{item.priority} {item.title} (was due {when})")
        if backlog_items:
            typer.echo(f"Backlog items (1-2x deferred): {len(backlog_items)}")
            for item in backlog_items:
                typer.echo(
                    f"  [{item.id}] P{item.priority} {item.title} ({item.backlog_count}x)"
                )
        if graveyard:
            typer.echo(f"Graveyard candidates (3x+ backlog): {len(graveyard)}")
            for item in graveyard:
                prompt = say("graveyard_prompt", mode, count=item.backlog_count)
                typer.echo(f"  [{item.id}] {item.title} — {prompt}")
        hint = "Next: run `janus triage` to act on open loops"
        if graveyard or backlog_items:
            hint += " or `janus nuke` to dismiss graveyard candidates"
        typer.echo(f"{hint}.")
