# Writing a Janus Collector (20-Line Guide)

Any executable (Python, Node, PowerShell, Bash, Go, Rust) that speaks the **Collector JSON v1** `stdin`/`stdout` contract can be registered as a Janus collector—no SDK required.

## Minimal Example (Python)

```python
import json, sys
from datetime import datetime, timezone

req = json.load(sys.stdin)
last_seq = int(req.get("cursor", {}).get("seq", 0))
now = datetime.now(timezone.utc).isoformat()

items = []
if last_seq < 1:
    items.append({
        "id": "demo-1",
        "op": "upsert",          # "upsert" | "resolve" | "delete"
        "kind": "demo_event",
        "title": "Hello from custom collector",
        "summary": "Emitted without calling any LLM.",
        "timestamp": now,
        "tags": ["demo"],
        "priority_hint": 3,      # 1 (low) .. 5 (critical)
    })

json.dump({
    "schema_version": "1",
    "collector_id": req["collector_id"],
    "emitted_at": now,
    "health": "ok",              # "ok" | "partial" | "error"
    "next_cursor": {"seq": last_seq + 1},
    "items": items,
}, sys.stdout)
```

## Register & Run

```powershell
janus collector add-external my-demo --cmd python --cmd C:\path\to\my_collector.py --interval 15
janus collect my-demo
janus collector health
```

## Contract Rules

- **Request (`stdin`):** `{schema_version, collector_id, cursor, config, now, max_items}`.
- **Response (`stdout`):** Valid JSON matching `CollectorResponse` (`schema_version: "1"`, matching `collector_id`).
- **Errors & safety:** Non-zero exit code, invalid JSON, timeout, stdout exceeding `max_output_bytes`, or `health: "error"` leaves `state/inbox/` and `state/cursors/<id>.json` completely untouched.
- **Deduplication:** Janus stores durable `seen_hashes` in `state/cursors/<id>.json` (separate from disposable `.index/`). Omitting `dedup_hash` lets Janus compute a normalized semantic SHA-256 automatically.
- **Secrets:** Never read `~/.janus/.env` directly. Bind keys in `janus.yaml` under `collectors.<id>.secret_env` (e.g., `API_TOKEN: MY_KEYRING_KEY`); Janus passes only declared keys to your subprocess.
- **Non-Python example:** See `tests/fixtures/fake_collector.ps1` for a full PowerShell 5.1 implementation.
