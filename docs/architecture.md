# Architecture

Janus flips the "always-on LLM agent" model: **deterministic scripts collect, filter, and index ($0, zero LLM); the LLM only wakes up to reason.**

## Unified Brain Layout (`~/.janus/`)

Override via `JANUS_HOME` or `--home`.

```text
~/.janus/
├── janus.yaml                # Global config: wake rhythm, token caps, LLM, humor, collectors
├── permissions.yaml          # Code-enforced write tiers & allowed native actions
├── .env                      # Optional gitignored fallback secrets (keyring preferred)
├── .gitignore                # Ignores .index/, .env, cache, inbox, cursors, BRIEFING.md, usage
├── core/                     # [LOCKED: Human-only] identity.md, preferences.md, imports/
├── projects/                 # [SHARED BRAIN] Per-project goals, repo links, notes
├── memory/
│   ├── semantic/             # Distilled durable facts (YAML frontmatter + MD)
│   ├── episodic/             # Daily logs (YYYY-MM-DD.md)
│   └── proposals/            # Suggested patches to core/ awaiting human review
├── state/
│   ├── BRIEFING.md           # Auto-compiled compact wake briefing (token-budgeted)
│   ├── ledger.md             # Auto-rendered read-only overview of the ledger
│   ├── ledger/
│   │   ├── active/           # Canonical open/snoozed/backlog items (<ULID>.md)
│   │   └── archive/          # Closed/dismissed items (<ULID>.md)
│   ├── inbox/                # Deduplicated JSON v1 deltas waiting for wake
│   ├── cursors/              # Durable collector watermarks & dedup ring (NOT in .index/)
│   ├── cache/                # TTL-expiring ephemeral cache (`janus amnesia`)
│   ├── handoffs/             # Non-secret Tier 2/3 context bundles for agent harnesses
│   ├── actions/              # Staged & executed action records (idempotency & audit)
│   ├── usage.jsonl           # Token spend & empty-wake savings ledger
│   └── pause.json            # Active `janus touch-grass` pause expiry
└── .index/
    └── janus.db              # Disposable SQLite FTS5 index (`janus gaslight` rebuilds)
```

## Key Design Choices

1. **No persistent daemon (v1):** Native OS schedulers (`schtasks` XML on Windows with `InteractiveToken`/`StartWhenAvailable`/`IgnoreNew`/`pythonw.exe`, `launchd` on macOS, `systemd --user` on Linux) invoke `janus collect` and `janus wake --scheduled`.
2. **Single canonical ledger:** Per-item Markdown+YAML files under `state/ledger/{active,archive}/<ULID>.md` are the source of truth. `state/ledger.md` is a rendered read-only overview, and `.index/janus.db` is strictly derived (unidirectional: Disk -> SQLite).
3. **Separate durable cursors:** Collector watermarks live in `state/cursors/<id>.json`, completely separate from `.index/`. Wiping `.index/` via `janus gaslight` never triggers an inbox flood.
4. **Empty-wake short-circuiting:** `compile_briefing()` returns `should_wake=False` (0 LLM calls) when `state/inbox/` has no deltas and no snoozed items are due. Savings are logged in `state/usage.jsonl`.
5. **Path-scoped Git commits:** `GitOps.commit_paths()` stages and commits *only* the exact relative paths Janus modified—leaving uncommitted manual edits in `core/` untouched.

## The Three Operational Loops

### Loop 1 — Deterministic Collectors (`$0`, zero LLM)
- Built-in opt-in collectors: `notes` (normalized SHA-256 vault scan), `github` (`gh api` + ETag 304 + `op="resolve"` on closure), `ics` (`RRULE`/`EXDATE` + `tzdata` DST expansion + ETag), `imap` (`UIDVALIDITY` + `BODY.PEEK[]` + MIME hygiene), and manual quick capture (`janus note`).
- Any executable speaking the JSON v1 `stdin`/`stdout` envelope can be registered via `janus collector add-external`.
- Deterministic noise filter drops `[bot]` authors, muted repos/projects/tags, ignored title regexes, and duplicates, and assigns a 0–100 salience score.

### Loop 2 — Periodic Wake & Consolidation
- Gated by: `touch-grass` pause -> `quiet_hours` -> `cooldown_minutes` -> empty-wake short-circuit -> `max_daily_tokens` circuit breaker.
- Compiles bounded `state/BRIEFING.md` within `max_wake_tokens`, wrapping external deltas in escaped `<untrusted_delta>` blocks with an explicit `### Overflow` ID manifest.
- Calls a thin `httpx` LLM adapter (Ollama, OpenAI-compatible, Anthropic, or Gemini) expecting a strict `WakePlan` JSON object with 4 typed ops (`append_episodic`, `upsert_semantic`, `propose_core_diff`, `update_ledger`).
- Executes validated ops through `PermissionGuard`, consumes only included inbox deltas (overflow deltas stay for next wake), rebuilds SQLite FTS5, runs path-scoped Git auto-commit, and optionally sends one quiet digest toast.

### Loop 3 — Human-in-the-Loop Triage & Harness Integration
- **Textual TUI (`janus triage`):** Keyboard-driven queue (`[A]` Act, `[L]` Snooze, `[B]` Backlog, `[D]` Dismiss, `[H]` Handoff override). Items backlogged 3× are tagged `graveyard-candidate`.
- **2-Stage / 3-Tier Execution:**
  - *Tier 1 (Native bounded):* Project note edit, GitHub comment, SMTP send — Stage 1 (Triage) -> Stage 2 (Preview/stage with precondition hash & idempotency key) -> Stage 3 (Explicit approve & commit).
  - *Tier 2 (Harness handoff):* Builds a non-secret context bundle under `state/handoffs/`, optionally copies to clipboard or invokes a configured harness command (`shell=False`).
  - *Tier 3 (Out-of-scope escalation):* Blocks Tier 1 execution and auto-routes to harness handoff.
- **MCP Server (`janus mcp` / `janus-mcp`):** Strictly `stdio`, read + capture/resolve/propose only (6 narrow tools, zero direct external side effects).
