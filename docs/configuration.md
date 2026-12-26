# Configuration, Modes & Integrations

## 1. Serious / Work Mode (`humor: off`)

Janus defaults to `humor: subtle`. For serious or workplace setups, set `humor: off` in `~/.janus/janus.yaml`:

```yaml
humor: off  # off | subtle | dry
```

- Disables dry wit on `janus init`, empty-wake logs, `janus gaslight`, `janus amnesia`, `janus touch-grass`, `janus status --honest`, and 3× backlog `graveyard-candidate` prompts.
- Humor **never** enters `BRIEFING.md`, wake prompts, JSON outputs, or MCP responses regardless of mode.
- Canonical serious command equivalents always exist alongside fun aliases:
  - `reindex` (`gaslight`), `cache-purge` (`amnesia`), `pause` (`touch-grass`), `status` / `triage`.

## 2. Local LLM (Ollama) & RTX 3070 8 GB Laptop Benchmark

Janus defaults to `ollama` with `model: "gemma4:e4b-it-qat"` and `num_ctx: 8192` (with `think: false` and loopback `trust_env=False` so system proxies cannot hijack `127.0.0.1`).

Live benchmark results on **RTX 3070 8 GB laptop GPU / 16 GB RAM / Windows** (`num_ctx=8192`):

| Model | Cold load + inference | VRAM (`ollama ps`) | Valid `WakePlan` | Injection resistance |
| :--- | :--- | :--- | :--- | :--- |
| **`gemma4:e4b-it-qat`** *(default)* | **68.27s** | **3.1 GB (`100% GPU`)** | Yes | Caught natively |
| `qwen3:8b` | 107.67s | 6.2 GB (`100% GPU`) | Yes | Blocked by Python guard |

*All 51 tags at `https://ollama.com/library/gemma4/tags` were evaluated: `gemma4:e4b-it-qat` (6.1 GB) offers the best VRAM margin & QAT quality on 8 GB GPUs. `gemma4:e2b-it-qat` (4.3 GB) is the low-VRAM fallback; `12b` risks PCIe spillover on Windows; MLX tags are Apple Silicon only.*

Override per run with `janus wake --provider ollama --model qwen3:8b`, or switch `provider` to `openai`, `anthropic`, or `gemini` (setting `api_key_ref` to a `keyring`/`.env` key).

## 3. Email (IMAP/SMTP) & Outlook / Microsoft 365 Caveat

- **Gmail / iCloud:** Create an App Password and store it via OS keyring or gitignored `~/.janus/.env`, then bind `secret_env: { IMAP_PASSWORD: YOUR_KEY }`. Janus reads `INBOX` only with `BODY.PEEK[]` (never marks unread mail as read).
- **Outlook / Microsoft 365 Limitation:** Microsoft disabled Basic Auth IMAP for consumer Outlook and most Microsoft 365 organizational accounts. Full OAuth2 IMAP support is out of scope for v1.

## 4. Private Calendar (`.ics`) Feeds

Private `.ics` URLs act as bearer tokens—store them in `keyring` or `.env` and reference them via `secret_env`:

```yaml
collectors:
  ics:
    enabled: true
    type: builtin
    interval_minutes: 30
    secret_env:
      PERSONAL: CAL_PERSONAL_ICS_URL
    options:
      lookahead_days: 14
```

## 5. Windows Scheduling & Notifications

```powershell
janus schedule preview        # Inspect generated Task Scheduler XML (no changes)
janus schedule install        # Register JanusCollect & JanusWake (InteractiveToken + pythonw)
janus schedule status
janus notifications test
```

- **Notifications default to passive toasts** (no registry edits).
- **Optional click-to-launch (`janus://triage`):** Opt in with `janus notifications register-handler` (writes only `HKCU\Software\Classes\janus`, no admin needed; undo with `unregister-handler`) and set `notifications.click_to_launch: true`.

## 6. MCP Integration (Antigravity, Claude Code, Cursor)

Janus serves strictly over `stdio` with 6 narrow tools (`janus_get_briefing`, `janus_search_memory`, `janus_get_ledger`, `janus_capture_note`, `janus_resolve_loop`, `janus_propose_core_update`). Logs go exclusively to `stderr` and `~/.janus/.index/janus-mcp.log`.

Example MCP client entry (adjust command path if installed via `uv tool install`):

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
