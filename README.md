# Janus

A local-first memory and context layer for AI coding tools (Antigravity, Claude Code, Cursor, or anything that speaks MCP).

## The Problem

"Always-on" LLM agents burn tokens, money, and attention polling emails, issues, and notes just to find out nothing changed — and dumping huge folders into context wastes even more.

## The Idea

**Scripts collect, filter, and index for $0. The LLM only wakes up when something actually changed.**

Janus sits underneath your existing tools as a plain-text `~/.janus/` brain you own, edit, and version with Git.

## How It Works

```text
Collectors ($0)  -->  Filter + Dedup  -->  Empty-Wake Gate  -->  LLM Wake  -->  You Triage
notes, github,        bots/noise out,       nothing new?         small budget     TUI: approve,
ics, imap, plugins    salience scored       skip (0 tokens)      BRIEFING.md      snooze, backlog,
& `janus note`                                                                    dismiss, handoff
```

- **Markdown is the source of truth.** SQLite FTS5 (`.index/janus.db`) is just a disposable search cache you can wipe and rebuild anytime without losing collector cursors.
- **Background wakes never take external actions.** On wake, the LLM only consolidates episodic/semantic memory, proposes edits to `core/`, and updates open loops.
- **Permissions are enforced in Python, not just prompts.** `core/`, `janus.yaml`, `permissions.yaml`, `.env`, and `.git/` are hard-locked from the wake LLM, collectors, and MCP tools.
- **Human-in-the-loop execution.** In `janus triage`, native actions (project note, GitHub comment, SMTP email) are staged and checked before running; bigger tasks bundle into a handoff for your coding agent; risky ones (deletes, deploys, payments, credentials) escalate automatically.

## What's Included (v0.1.0)

- **Opt-in collectors:** local Markdown vault (`notes`), GitHub via `gh` (`github`), private `.ics` calendars (`ics`), IMAP email (`imap`), manual `janus note`, plus any external script speaking JSON v1 over stdin/stdout.
- **Wake engine:** token-budgeted `BRIEFING.md`, empty-wake short-circuit, daily token cap, `<untrusted_delta>` prompt-injection framing, and thin `httpx` adapters for Ollama (default `gemma4:e4b-it-qat`), OpenAI-compatible, Anthropic, and Gemini.
- **Triage TUI (`Textual`):** keyboard queue (`A` approve, `L` snooze, `B` backlog — flags `graveyard-candidate` after 3x, `D` dismiss, `H` handoff override).
- **`stdio` MCP server (`janus-mcp`):** 6 narrow tools (`get_briefing`, `search_memory`, `get_ledger`, `capture_note`, `resolve_loop`, `propose_core_update`) — no open ports, no direct email/GitHub side effects.
- **OS automation:** native schedulers (`schtasks` on Windows, `launchd` on macOS, `systemd --user` on Linux), passive toasts (opt-in `janus://triage` click handler), quiet hours, cooldown, and `touch-grass` pause.
- **Git-native brain:** path-scoped auto-commits that leave your manual edits untouched, plus `janus diff` and `janus revert`.
- **Configurable tone:** `humor: off | subtle | dry` in `janus.yaml` (never enters `BRIEFING.md`, prompts, JSON, or MCP).

## Quick Start

Requires Python 3.11+ (and Ollama if running wakes locally).

```powershell
uv venv
.\.venv\Scripts\Activate.ps1
uv pip install -e ".[dev]"

# Set up ~/.janus/ (6 short questions, optional README/CLAUDE.md seed)
janus init --from-file README.md

# $0 workflows
janus note "Check Ollama model speed" --project Janus --task
janus search "Ollama"
janus collect
janus gatekeep
janus wake --dry-run

# Wake, triage, and maintenance
janus wake                 # runs LLM only if there's new work
janus triage               # keyboard TUI
janus status --honest      # overdue loops & backlog check
janus procrastinate        # report, snooze, or backlog an item
janus nuke --dry-run       # clear 3x backlog graveyard items
janus touch-grass          # pause wakes & pings for 24h (`pause`)
janus gaslight             # wipe & rebuild FTS5 index (`reindex`)
janus amnesia              # clear ephemeral cache (`cache-purge`)
```

To test safely in a throwaway folder first, set `$env:JANUS_HOME = "$env:TEMP\janus-play"`.

## MCP Setup

Point Antigravity, Claude Code, or Cursor at `janus-mcp`:

```json
{
  "mcpServers": {
    "janus": {
      "command": "janus-mcp",
      "args": []
    }
  }
}
```

## Notes & Current Limitations

- **Not on PyPI yet** — install locally with `uv pip install -e .`. The package name is `janus-wake` (since `janus` is taken on PyPI), while the CLI commands are `janus` and `janus-mcp`.
- **Outlook / Microsoft 365 IMAP:** Gmail and iCloud work with App Passwords. Microsoft disabled Basic Auth IMAP for consumer Outlook and most org accounts; OAuth2 IMAP is out of scope for v1.
- **No web UI or Docker** by design — plain files, SQLite, terminal UI, native schedulers.

## Docs

- [Architecture](docs/architecture.md)
- [Threat Model](docs/threat-model.md)
- [Writing a Collector](docs/writing-a-collector.md)
- [Configuration & Integrations](docs/configuration.md)

## Development

```powershell
ruff check .
pytest -rs
```
