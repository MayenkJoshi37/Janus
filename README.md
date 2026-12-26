# Janus (`janus-wake`)

> Deterministic scripts collect, filter, and index ($0, zero LLM); the LLM only wakes up to reason.

Janus is a local-first, human-editable, harness-agnostic memory runtime and context compiler that sits *underneath* tools like Antigravity, Claude Code, Cursor, or any MCP-compatible harness.

*(Package name `janus-wake` avoids the PyPI collision with `aio-libs/janus`; the import module is `janus_wake` and the CLI command is `janus`.)*

## Status

**Milestone 5 — `.ics` Calendar, IMAP Email, OS Scheduling & Notifications** (complete):
- **M0:** Unified `~/.janus/` layout, Windows-safe paths/ULIDs, `PermissionGuard`, atomic writes & locking, strict Pydantic v2 configs/contracts, `SecretStore`, `CursorStore`, `CacheStore`, and progressive 6-question `janus init` (optional `--from-file` & `--extra`).
- **M1:** Permission-gated `BrainFS` (Markdown + YAML frontmatter), canonical per-item `LedgerStore` + auto-rendered `state/ledger.md`, disposable SQLite FTS5 `IndexDB` (self-check + safe query sanitizer), path-scoped `GitOps`, and core CLI (`note`, `search`, `status --honest`, `diff`, `revert`, `look-back`, `look-ahead`, `gatekeep`, `gaslight`/`reindex`, `amnesia`/`cache-purge`).
- **M2:** Hardened Collector JSON v1 runner (timeouts, bounded stdout, minimal env + scoped `secret_env`, durable dedup ring outside `.index/`), deterministic noise filter & salience scorer, opt-in `notes` (normalized hash vault scan) and `github` (`gh api` + ETag 304 + `resolve` op) collectors, `janus collector` / `janus collect` CLI, and a real non-Python PowerShell fixture plugin test suite.
- **M3:** Local token estimator & JSONL `TokenLedger` (tracks daily spend & short-circuit savings), deterministic `BRIEFING.md` compiler (hard `max_wake_tokens` budget, salience ranking, explicit overflow summary, `<untrusted_delta>` delimiter escaping, project filter), empty-wake gate (also wakes for due snoozed items), and `janus wake --dry-run`.
- **M4:** Thin `httpx` adapters for Ollama (`num_ctx: 8192`, `think: false`, loopback `trust_env=False`), OpenAI-compatible, Anthropic, and Gemini (`x-goog-api-key` header), `<think>`/fence JSON extractor, Loop 2 `run_wake()` orchestrator with strict `WakePlan` validation, anti-injection ledger close guard (requires matching `op="resolve"` delta), daily token cap circuit-breaker, inbox consumption (keeping overflow deltas), FTS5 rebuild, and path-scoped Git auto-commit.
- **M5:** Read-only `.ics` collector (ETag caching, `RRULE`/`EXDATE` + `tzdata` DST expansion, secret feed URL redaction), universal IMAP collector (`UIDVALIDITY` reset lookback cap, `BODY.PEEK[]`, MIME/HTML stripping, attachment metadata-only, bulk-mail tagging), native OS schedulers (Windows Task Scheduler XML with `InteractiveToken`/`StartWhenAvailable`/`IgnoreNew`/`pythonw`, macOS `launchd`, Linux `systemd --user`), passive toast notifier (+ opt-in HKCU `janus://triage` allowlisted handler), quiet hours, cooldown, and `janus touch-grass` (`pause`).

> **Outlook / Microsoft 365 Note:** Gmail and iCloud work with App Passwords over IMAP. Microsoft disabled Basic Auth IMAP for consumer Outlook and most Microsoft 365 org accounts (requiring OAuth2), which is out of scope for v1.

## Locked Architecture Decisions

1. **No persistent daemon (v1):** Native OS schedulers (Task Scheduler / `launchd` / `systemd --user`) invoke `janus collect` and `janus wake`.
2. **Single canonical ledger:** Per-item Markdown+YAML files under `state/ledger/{active,archive}/<id>.md`, rendered into a read-only `state/ledger.md` overview with a disposable SQLite FTS5 index (`.index/janus.db`).
3. **Separate durable cursors:** Collector watermarks live in `state/cursors/`, never inside `.index/`, so wiping `.index/` (`janus gaslight`) never re-ingests old history.
4. **Wake rhythm & guardrails:** Time-of-day anchors (default `09:00`, `13:00`, `17:00`, `21:00`) or interval mode, `quiet_hours`, wake cooldown, `max_wake_tokens`, and `max_daily_tokens`.
5. **MCP v1:** Strictly `stdio`, read + capture/propose/resolve only (6 narrow tools, no direct side effects).
6. **Windows-first UX:** Passive native toast default (+ opt-in `janus://triage` HKCU handler); IMAP App Password only for v1 (Outlook/365 OAuth2 caveat documented).
7. **Git hygiene:** Path-scoped auto-commit enabled by default (commits only exact Janus-modified files; never sweeps manual edits to `core/`).

## Development

```powershell
uv venv
uv pip install -e ".[dev]"
pytest
ruff check .
```
