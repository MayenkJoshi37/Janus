# Janus (`janus-wake`)

> Deterministic scripts collect, filter, and index ($0, zero LLM); the LLM only wakes up to reason.

Janus is a local-first, human-editable, harness-agnostic memory runtime and context compiler that sits *underneath* tools like Antigravity, Claude Code, Cursor, or any MCP-compatible harness.

*(Package name `janus-wake` avoids the PyPI collision with `aio-libs/janus`; the import module is `janus_wake` and the CLI commands are `janus` and `janus-mcp`.)*

## Documentation

- [Architecture](docs/architecture.md) — directory layout, 3 loops, canonical ledger vs. disposable index, OS schedulers
- [Threat Model](docs/threat-model.md) — write tiers, prompt-injection defenses, secret hygiene, `janus://` & MCP boundaries
- [Writing a Collector](docs/writing-a-collector.md) — 20-line plugin contract guide (JSON v1 over stdin/stdout)
- [Configuration & Integrations](docs/configuration.md) — `humor: off`, Ollama/RTX 3070 benchmark, Outlook/365 IMAP caveat, Windows scheduling, MCP config

## Quick Start

```powershell
# Install locally (or via uv tool install once published)
uv venv
uv pip install -e ".[dev]"

# Initialize ~/.janus/ (6 quick questions, optional resume/README/CLAUDE.md seed)
janus init --from-file README.md

# $0 deterministic workflows
janus note "Benchmark qwen3:8b vs gemma4:e4b-it-qat" --project Janus --task
janus search "gemma4"
janus collect
janus gatekeep
janus wake --dry-run

# Interactive keyboard triage (A/L/B/D/H) & aliases
janus triage
janus status --honest
janus procrastinate
janus touch-grass
janus gaslight
```

## Status — Milestones 0–7 Complete (v0.1.0)

- **M0 — Contracts & Guardrails:** Unified `~/.janus/` layout, Windows-safe paths/ULIDs, `PermissionGuard`, atomic writes & locking, strict Pydantic v2 schemas, `SecretStore`, `CursorStore`, `CacheStore`, and progressive `janus init`.
- **M1 — Brain, FTS5 Index & Core CLI:** Permission-gated `BrainFS`, canonical per-item `LedgerStore` + rendered `state/ledger.md`, disposable SQLite FTS5 `IndexDB`, path-scoped `GitOps`, and core CLI (`note`, `search`, `status`, `diff`, `revert`, `look-back`, `look-ahead`, `gatekeep`, `gaslight`, `amnesia`).
- **M2 — Collector Runtime:** Hardened JSON v1 runner (timeouts, bounded stdout, minimal env + scoped `secret_env`, durable dedup ring), noise filter & salience scorer, `notes` & `github` collectors, and a real non-Python PowerShell fixture plugin test suite.
- **M3 — Briefing Compiler & Empty-Wake Gate:** Fast local token estimator, `state/usage.jsonl` savings ledger, bounded `BRIEFING.md` with `<untrusted_delta>` escaping and overflow manifest, due-snoozed wake detection, and `janus wake --dry-run`.
- **M4 — Wake Engine & LLM Adapters:** Thin `httpx` adapters (Ollama `num_ctx: 8192` + `think: false`, OpenAI-compat, Anthropic, Gemini `x-goog-api-key`), `<think>`/fence JSON extraction, strict `WakePlan`, anti-injection ledger close guard, daily cap circuit-breaker, and path-scoped Git auto-commit.
- **M5 — Calendar, Email & OS Automation:** `.ics` (`RRULE`/`EXDATE` + `tzdata` DST + ETag), universal IMAP (`UIDVALIDITY`, `BODY.PEEK[]`, MIME/HTML stripping, bulk tagging), Windows Task Scheduler XML (`InteractiveToken`/`StartWhenAvailable`/`IgnoreNew`/`pythonw.exe`), macOS `launchd`, Linux `systemd --user`, passive toast (+ opt-in HKCU `janus://triage`), quiet hours, cooldown, and `janus touch-grass`.
- **M6 — Textual Triage TUI & 2-Stage/3-Tier Actions:** `TriageApp` (`[A]`, `[L]`, `[B]`, `[D]`, `[H]` override, 3× `graveyard-candidate`), `classifier.py`, `stage.py` (precondition + idempotency), `native.py` (project note, GitHub comment, SMTP), `handoff.py`, `janus procrastinate`, `janus nuke`, and upgraded `janus status --honest`.
- **M7 — `stdio` MCP Server, Docs & 3-OS CI:** `janus mcp` / `janus-mcp` (`stdio` only, stderr/file logs, Windows UTF-8, 6 narrow tools with `project` filter), architecture/threat-model/collector/config docs, 3-OS GitHub Actions CI matrix (Windows, macOS, Linux), and fresh-wheel install smoke test.

> **Outlook / Microsoft 365 Note:** Gmail and iCloud work with App Passwords over IMAP. Microsoft disabled Basic Auth IMAP for consumer Outlook and most Microsoft 365 org accounts (requiring OAuth2), which is out of scope for v1.

## Development

```powershell
pytest -rs
ruff check .
```
