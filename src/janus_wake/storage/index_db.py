"""Disposable SQLite FTS5 index (.index/janus.db), rebuilt deterministically from disk."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from janus_wake.core.paths import JanusPaths, normalize_text, utc_now
from janus_wake.storage.brain_fs import parse_frontmatter
from janus_wake.storage.ledger_store import LedgerStore

INDEX_SCHEMA_VERSION = "1"
_TOKEN_RE = re.compile(r"[^\s]+")


@dataclass(frozen=True)
class SearchResult:
    doc_id: str
    kind: str
    title: str
    project: str | None
    snippet: str
    score: float


@dataclass(frozen=True)
class RebuildStats:
    documents_indexed: int
    ledger_indexed: int
    rebuilt_at: str


def check_fts5_support() -> None:
    """Verify the Python runtime's sqlite3 supports FTS5."""
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE VIRTUAL TABLE _fts_check USING fts5(x)")
        conn.execute("DROP TABLE _fts_check")
    except sqlite3.OperationalError as exc:
        raise RuntimeError(
            "This Python build's sqlite3 lacks FTS5 support. "
            "Install an official Python 3.11+ build with SQLite FTS5 enabled."
        ) from exc
    finally:
        conn.close()


def sanitize_fts_query(raw_query: str) -> str:
    """Quote user tokens so special characters (#, :, ++, quotes) never break FTS5 syntax."""
    tokens = _TOKEN_RE.findall(raw_query.strip())
    if not tokens:
        return ""
    quoted = ['"' + tok.replace('"', '""') + '"' for tok in tokens]
    return " ".join(quoted)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _extract_title(meta: dict[str, Any], body: str, fallback: str) -> str:
    for key in ("title", "name"):
        val = meta.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            heading = stripped.lstrip("#").strip()
            if heading:
                return heading[:200]
    return fallback


def _iter_indexable_docs(paths: JanusPaths) -> Iterable[tuple[str, str, Path]]:
    roots = (
        ("core", paths.core_dir),
        ("project", paths.projects_dir),
        ("semantic", paths.semantic_dir),
        ("episodic", paths.episodic_dir),
        ("proposal", paths.proposals_dir),
        ("ledger_active", paths.ledger_active_dir),
        ("ledger_archive", paths.ledger_archive_dir),
    )
    for kind, base in roots:
        if not base.exists():
            continue
        for md_path in sorted(base.rglob("*.md")):
            if any(part.startswith(".") for part in md_path.relative_to(paths.root).parts):
                continue
            yield kind, md_path.relative_to(paths.root).as_posix(), md_path

    if paths.inbox_dir.exists():
        for json_path in sorted(paths.inbox_dir.glob("*.json")):
            if json_path.name.startswith("."):
                continue
            yield "inbox", json_path.relative_to(paths.root).as_posix(), json_path


class IndexDB:
    """Disposable FTS5 search index and derived ledger query table."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def init_schema(self) -> None:
        check_fts5_support()
        conn = self._connect()
        try:
            with conn:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS meta (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS documents (
                        doc_id TEXT PRIMARY KEY,
                        kind TEXT NOT NULL,
                        title TEXT NOT NULL,
                        project TEXT,
                        status TEXT,
                        tags_json TEXT NOT NULL,
                        content_hash TEXT NOT NULL,
                        mtime_ns INTEGER NOT NULL,
                        body TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts USING fts5(
                        doc_id UNINDEXED,
                        kind,
                        title,
                        body,
                        tags,
                        project,
                        tokenize='unicode61'
                    );
                    CREATE TABLE IF NOT EXISTS ledger_items (
                        id TEXT PRIMARY KEY,
                        title TEXT NOT NULL,
                        status TEXT NOT NULL,
                        priority INTEGER NOT NULL,
                        tier TEXT NOT NULL,
                        action_type TEXT,
                        project TEXT,
                        source TEXT NOT NULL,
                        source_id TEXT,
                        snoozed_until TEXT,
                        backlog_count INTEGER NOT NULL,
                        graveyard_candidate INTEGER NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        closed_at TEXT,
                        tags_json TEXT NOT NULL,
                        path TEXT NOT NULL
                    );
                    """
                )
        finally:
            conn.close()

    def is_initialized(self) -> bool:
        if not self.db_path.exists():
            return False
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT value FROM meta WHERE key = 'schema_version'"
            ).fetchone()
            return row is not None and row["value"] == INDEX_SCHEMA_VERSION
        except sqlite3.OperationalError:
            return False
        finally:
            conn.close()

    def ensure_built(self, paths: JanusPaths) -> None:
        if not self.is_initialized():
            self.rebuild_from_disk(paths)

    def rebuild_from_disk(self, paths: JanusPaths) -> RebuildStats:
        """Rebuild all tables deterministically from disk without touching cursors or cache."""
        self.init_schema()
        rebuilt_at = utc_now().isoformat()

        doc_rows: list[tuple[Any, ...]] = []
        fts_rows: list[tuple[Any, ...]] = []

        for kind, rel_posix, full_path in _iter_indexable_docs(paths):
            stat = full_path.stat()
            raw = normalize_text(full_path.read_text(encoding="utf-8", errors="replace"))
            content_hash = _sha256_text(raw)

            if kind == "inbox":
                try:
                    data = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(data, dict):
                    continue
                title = str(data.get("title") or full_path.stem)
                body = str(data.get("summary") or "")
                project = str(data["project"]) if data.get("project") else None
                status = str(data.get("op") or "upsert")
                raw_tags = data.get("tags")
                tags = [str(t) for t in raw_tags] if isinstance(raw_tags, list) else []
                updated_at = str(data.get("timestamp") or rebuilt_at)
            else:
                try:
                    meta, body = parse_frontmatter(raw)
                except ValueError:
                    meta, body = {}, raw
                title = _extract_title(meta, body, full_path.stem)
                project = str(meta["project"]) if meta.get("project") else None
                status = str(meta["status"]) if meta.get("status") else None
                raw_tags = meta.get("tags")
                tags = [str(t) for t in raw_tags] if isinstance(raw_tags, list) else []
                updated_at = str(meta.get("updated_at") or rebuilt_at)

            doc_rows.append(
                (
                    rel_posix,
                    kind,
                    title,
                    project,
                    status,
                    json.dumps(tags, ensure_ascii=False),
                    content_hash,
                    stat.st_mtime_ns,
                    body,
                    updated_at,
                )
            )
            fts_rows.append((rel_posix, kind, title, body, " ".join(tags), project or ""))

        ledger_store = LedgerStore(paths)
        ledger_rows: list[tuple[Any, ...]] = []
        for item in ledger_store.list_all():
            bucket = "archive" if item.status in {"done", "dismissed"} else "active"
            rel_path = f"state/ledger/{bucket}/{item.id}.md"
            ledger_rows.append(
                (
                    item.id,
                    item.title,
                    item.status,
                    item.priority,
                    item.tier,
                    item.action_type,
                    item.project,
                    item.source,
                    item.source_id,
                    item.snoozed_until.isoformat() if item.snoozed_until else None,
                    item.backlog_count,
                    1 if item.graveyard_candidate else 0,
                    item.created_at.isoformat(),
                    item.updated_at.isoformat(),
                    item.closed_at.isoformat() if item.closed_at else None,
                    json.dumps(item.tags, ensure_ascii=False),
                    rel_path,
                )
            )

        conn = self._connect()
        try:
            with conn:
                conn.execute("DELETE FROM documents")
                conn.execute("DELETE FROM documents_fts")
                conn.execute("DELETE FROM ledger_items")
                conn.executemany(
                    """
                    INSERT INTO documents
                    (doc_id, kind, title, project, status, tags_json, content_hash,
                     mtime_ns, body, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    doc_rows,
                )
                conn.executemany(
                    """
                    INSERT INTO documents_fts (doc_id, kind, title, body, tags, project)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    fts_rows,
                )
                conn.executemany(
                    """
                    INSERT INTO ledger_items
                    (id, title, status, priority, tier, action_type, project, source, source_id,
                     snoozed_until, backlog_count, graveyard_candidate, created_at, updated_at,
                     closed_at, tags_json, path)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    ledger_rows,
                )
                conn.execute(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', ?)",
                    (INDEX_SCHEMA_VERSION,),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES ('last_rebuild_at', ?)",
                    (rebuilt_at,),
                )
        finally:
            conn.close()

        return RebuildStats(
            documents_indexed=len(doc_rows),
            ledger_indexed=len(ledger_rows),
            rebuilt_at=rebuilt_at,
        )

    def wipe_and_rebuild(self, paths: JanusPaths) -> RebuildStats:
        """Delete ``.index/janus.db`` (plus WAL/SHM) and rebuild from disk truth."""
        for suffix in ("", "-wal", "-shm"):
            target = Path(f"{self.db_path}{suffix}")
            target.unlink(missing_ok=True)
        return self.rebuild_from_disk(paths)

    def search(
        self,
        query: str,
        *,
        kind: str | None = None,
        project: str | None = None,
        limit: int = 20,
    ) -> list[SearchResult]:
        safe_query = sanitize_fts_query(query)
        if not safe_query:
            return []

        sql_parts = [
            """
            SELECT
                f.doc_id,
                f.kind,
                f.title,
                NULLIF(f.project, '') AS project,
                snippet(documents_fts, 3, '[', ']', '...', 16) AS snippet,
                bm25(documents_fts) AS score
            FROM documents_fts f
            WHERE documents_fts MATCH ?
            """
        ]
        params: list[Any] = [safe_query]
        if kind:
            sql_parts.append("AND f.kind = ?")
            params.append(kind)
        if project:
            sql_parts.append("AND LOWER(f.project) = LOWER(?)")
            params.append(project)
        sql_parts.append("ORDER BY score LIMIT ?")
        params.append(max(1, min(limit, 100)))

        conn = self._connect()
        try:
            rows = conn.execute(" ".join(sql_parts), params).fetchall()
            return [
                SearchResult(
                    doc_id=row["doc_id"],
                    kind=row["kind"],
                    title=row["title"],
                    project=row["project"],
                    snippet=row["snippet"] or "",
                    score=float(row["score"]),
                )
                for row in rows
            ]
        finally:
            conn.close()

    def query_ledger(
        self,
        *,
        statuses: tuple[str, ...] | None = None,
        project: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        sql_parts = ["SELECT * FROM ledger_items WHERE 1=1"]
        params: list[Any] = []
        if statuses:
            placeholders = ", ".join("?" for _ in statuses)
            sql_parts.append(f"AND status IN ({placeholders})")
            params.extend(statuses)
        if project:
            sql_parts.append("AND LOWER(COALESCE(project, '')) = LOWER(?)")
            params.append(project)
        sql_parts.append("ORDER BY priority DESC, updated_at DESC LIMIT ?")
        params.append(max(1, min(limit, 500)))

        conn = self._connect()
        try:
            rows = conn.execute(" ".join(sql_parts), params).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def counts(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            doc_rows = conn.execute(
                "SELECT kind, COUNT(*) AS cnt FROM documents GROUP BY kind"
            ).fetchall()
            ledger_rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM ledger_items GROUP BY status"
            ).fetchall()
            graveyard = conn.execute(
                "SELECT COUNT(*) AS cnt FROM ledger_items "
                "WHERE graveyard_candidate = 1 AND status NOT IN ('done', 'dismissed')"
            ).fetchone()["cnt"]
            rebuilt = conn.execute(
                "SELECT value FROM meta WHERE key = 'last_rebuild_at'"
            ).fetchone()
            return {
                "documents_by_kind": {row["kind"]: int(row["cnt"]) for row in doc_rows},
                "ledger_by_status": {row["status"]: int(row["cnt"]) for row in ledger_rows},
                "graveyard_candidates": int(graveyard),
                "last_rebuild_at": rebuilt["value"] if rebuilt else None,
            }
        finally:
            conn.close()
