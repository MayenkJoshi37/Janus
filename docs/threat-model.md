# Threat Model & Security Boundaries

Janus mixes **trusted local user state** (`core/`, `projects/`) with **untrusted external inputs** (emails, GitHub issues/PRs, `.ics` descriptions, external notes). Security boundaries are enforced in Python runtime code—never by prompts alone.

## 1. Write-Tier Enforcement (and Honest Scope)

`PermissionGuard` (`src/janus_wake/core/permissions.py`) enforces:
- **Hard-protected paths** (`core/`, `janus.yaml`, `permissions.yaml`, `.env`, `.git/`): blocked for `wake_agent`, `mcp_agent`, and `collector_runner` **even if `permissions.yaml` is misconfigured**.
- **Per-actor allowlists:**
  - `wake_agent`: `memory/{semantic,episodic,proposals}`, `state/ledger/{active,archive}`, `state/ledger.md`, `state/BRIEFING.md`.
  - `mcp_agent`: `memory/proposals`, `state/inbox`, `state/ledger/{active,archive}`.
  - `collector_runner`: `state/inbox`, `state/cache`, `state/cursors`.
- **Cross-platform path safety:** Blocks `..` traversal, null bytes, symlinks/NTFS junctions escaping the brain root, Windows alternate data streams (`:`), trailing dots/spaces, Windows reserved names (`CON`, `PRN`, `NUL`, `COM1–9`, `LPT1–9`), and uses `os.path.normcase()` for Windows case-insensitivity.

**Important boundary:** Python code protects `core/` during Janus's own wake loop, collector runner, and MCP server tools. An external agent harness with direct OS filesystem access (e.g., Claude Code, Cursor, Antigravity) can still bypass Janus if granted write access to `~/.janus/`.

## 2. Prompt-Injection Defense (Defense in Depth)

- **Structural framing:** External deltas in `BRIEFING.md` are wrapped in `<untrusted_delta>` tags with embedded opening/closing delimiter sequences escaped (`[/untrusted_delta]`, `[untrusted_delta`).
- **No arbitrary tool execution on wake:** The wake LLM returns strictly typed Pydantic JSON (`WakePlan`)—only 4 bounded operations exist, with no shell, URL fetch, or arbitrary path tools.
- **Anti-injection ledger close guard:** Even if a model obeys an injected email (observed live during M4 benchmarking with `qwen3:8b`), `apply_wake_plan()` **rejects** closing (`done`/`dismissed`) an existing ledger loop unless a genuine `op="resolve"` delta arrived in that same wake batch.
- **Write caps:** `max_writes_per_wake` and `max_write_bytes` limit blast radius per wake.

## 3. Secrets & Credentials

- Secrets live in the OS keychain (`keyring`) or gitignored `~/.janus/.env`—never in `janus.yaml`, `.md` files, or `state/inbox/`.
- Private `.ics` feed URLs are bearer tokens; pass them exclusively via `secret_env` bindings. Errors are passed through `redact()`.
- External collector subprocesses receive a **minimal OS env allowlist** plus *only* explicitly declared `secret_env` keys—never the full `os.environ` or `.env`.
- `GeminiAdapter` sends API keys in the `x-goog-api-key` header, never in URL query strings.
- `janus gatekeep` scans `janus.yaml` for common API key prefixes, private URL token params, and loose `.env` permissions (POSIX).

## 4. Plugin, Protocol & MCP Boundaries

- **External collectors:** Enforced subprocess timeout, chunked `max_output_bytes` kill guard, strict JSON v1 envelope validation, and cursor isolation on any error/crash/schema mismatch.
- **Windows `janus://` protocol handler:** Strictly opt-in under `HKCU\Software\Classes\janus` (no admin). `parse_protocol_uri()` allowlists only `janus://triage` and `janus://triage/<26-char-ULID>`—rejecting shell metacharacters, arbitrary verbs, and path traversal.
- **MCP server v1:** Strictly `stdio` (no open ports), logs strictly to `stderr` and `.index/janus-mcp.log` (never `stdout`), and omits external side-effect tools (no send-email / comment-github MCP tools) so external harnesses cannot bypass Stage 2/3 human approval.
- **Action staging:** Stage 2 (`stage_action`) has zero side effects; Stage 3 (`execute_staged_action`) re-checks preconditions, validates idempotency keys (case-safe on Windows), and blocks Tier 1 execution for Tier 3 out-of-scope items.
