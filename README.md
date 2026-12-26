# Janus (`janus-wake`)

> Deterministic scripts collect, filter, and index ($0, zero LLM); the LLM only wakes up to reason.

Janus is a local-first, human-editable, harness-agnostic memory runtime and context compiler that sits *underneath* tools like Antigravity, Claude Code, Cursor, or any MCP-compatible harness.

*(Package name `janus-wake` avoids the PyPI collision with `aio-libs/janus`; the import module is `janus_wake` and the CLI command is `janus`.)*

## Status

**Milestone 0 — Contracts & Guardrails** (in progress/complete):
- Unified `~/.janus/` layout with Windows-safe filenames, colon-free UTC stamps, and ULIDs
- Code-enforced write-tier `PermissionGuard` (symlink/junction, traversal, ADS, reserved-name, and case-sensitivity safe)
- Cross-platform lockfile and Windows-safe atomic file writes
- `janus.yaml` & `permissions.yaml` strict Pydantic v2 schemas
- `SecretStore` (`keyring` first, gitignored `.env` fallback, log redaction)
- Versioned Collector JSON v1, Ledger, Memory, and Wake structured-output contracts
- Durable `CursorStore` (separate from disposable `.index/`) and TTL `CacheStore`
- Progressive 5-question `janus init` with optional local `.md`/`.txt` doc seeding and Git initialization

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
