"""Configurable personality copy strictly for human-facing CLI/TUI output.

Never import this module into BRIEFING.md compilation, wake prompts, JSON output, or MCP responses.
"""

from __future__ import annotations

from janus_wake.core.config import HumorMode

_MESSAGES: dict[str, dict[HumorMode, str]] = {
    "init_done": {
        "off": "Initialized Janus brain at {root}.",
        "subtle": "Janus brain initialized at {root}. Quietly watching the door.",
        "dry": "Brain initialized at {root}. Two faces online, zero tokens burned yet.",
    },
    "empty_wake": {
        "off": "No meaningful deltas since last wake. Skipped LLM call.",
        "subtle": "Nothing meaningful changed. Going back to sleep (0 tokens).",
        "dry": (
            "Nothing happened in the last {window}. Going back to sleep. "
            "Don't wake me unless something's on fire."
        ),
    },
    "graveyard_prompt": {
        "off": "Item has been moved to backlog {count} times. Consider dismissing it.",
        "subtle": "Moved to backlog {count} times. Keep it or let it go?",
        "dry": "We both know you're not doing this ({count}x backlog). Kill it?",
    },
}


def say(key: str, mode: HumorMode, **kwargs: object) -> str:
    """Return a mode-appropriate human message formatted with ``kwargs``."""
    template = _MESSAGES[key][mode]
    return template.format(**kwargs)
