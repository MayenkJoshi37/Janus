"""Unified ~/.janus/ layout, Windows-safe filenames, UTC timestamps, and ULID generation."""

from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

JANUS_HOME_ENV = "JANUS_HOME"

_CROCKFORD_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
_WINDOWS_ILLEGAL_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_SLUG_STRIP = re.compile(r"[^a-z0-9-]+")
_MULTI_DASH = re.compile(r"-{2,}")

_ULID_LOCK = threading.Lock()
_LAST_ULID_MS = -1
_LAST_ULID_RAND = 0

DEFAULT_GITIGNORE = """# Janus runtime & sensitive files (do NOT commit)
.index/
.env
.env.*
state/cache/
state/inbox/
state/cursors/
state/handoffs/
state/actions/
state/BRIEFING.md
state/usage.jsonl
state/pause.json
*.lock
*.tmp
Thumbs.db
.DS_Store
"""


def utc_now() -> datetime:
    """Return timezone-aware current UTC datetime."""
    return datetime.now(UTC)


def safe_utc_stamp(dt: datetime | None = None) -> str:
    """Return a colon-free UTC timestamp safe for Windows filenames (e.g. 20261226T125412Z)."""
    target = dt if dt is not None else utc_now()
    if target.tzinfo is None:
        target = target.replace(tzinfo=UTC)
    return target.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def normalize_text(text: str) -> str:
    """Normalize CRLF/CR line endings to LF for cross-platform hashing and diffs."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _encode_crockford(value: int, length: int) -> str:
    chars = ["0"] * length
    for idx in range(length - 1, -1, -1):
        chars[idx] = _CROCKFORD_ALPHABET[value & 0x1F]
        value >>= 5
    return "".join(chars)


def generate_id(timestamp_ms: int | None = None) -> str:
    """Generate a lexicographically sortable 26-char Crockford Base32 ULID."""
    global _LAST_ULID_MS, _LAST_ULID_RAND
    now_ms = timestamp_ms if timestamp_ms is not None else time.time_ns() // 1_000_000
    if now_ms < 0 or now_ms >= (1 << 48):
        raise ValueError("timestamp_ms out of 48-bit ULID range")

    with _ULID_LOCK:
        if now_ms == _LAST_ULID_MS:
            rand = (_LAST_ULID_RAND + 1) & ((1 << 80) - 1)
        else:
            rand = int.from_bytes(os.urandom(10), "big")
            _LAST_ULID_MS = now_ms
        _LAST_ULID_RAND = rand

    return _encode_crockford(now_ms, 10) + _encode_crockford(rand, 16)


def validate_filename_component(name: str, *, max_length: int = 120) -> str:
    """Validate a single filename/directory segment for Windows, macOS, and Linux safety."""
    if not name or name in {".", ".."}:
        raise ValueError(f"Invalid filename component: {name!r}")
    if len(name) > max_length:
        raise ValueError(f"Filename component exceeds {max_length} characters: {name!r}")
    if _WINDOWS_ILLEGAL_CHARS.search(name):
        raise ValueError(f"Filename component contains illegal characters: {name!r}")
    if name.endswith(".") or name.endswith(" "):
        raise ValueError(f"Filename component cannot end with dot or space: {name!r}")
    stem = name.split(".", 1)[0].upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        raise ValueError(f"Filename component uses Windows reserved name: {name!r}")
    return name


def safe_slug(text: str, *, fallback: str = "item", max_length: int = 48) -> str:
    """Convert arbitrary text into a lowercase, cross-platform-safe filename slug."""
    cleaned = _SLUG_STRIP.sub("-", text.strip().lower())
    cleaned = _MULTI_DASH.sub("-", cleaned).strip("-")
    if not cleaned:
        cleaned = fallback
    cleaned = cleaned[:max_length].rstrip("-") or fallback
    if cleaned.upper() in _WINDOWS_RESERVED_NAMES:
        cleaned = f"{cleaned}-item"
    return cleaned


def is_within(candidate: Path, base: Path) -> bool:
    """Check containment using OS-appropriate case folding (case-insensitive on Windows)."""
    cand_norm = Path(os.path.normcase(str(candidate)))
    base_norm = Path(os.path.normcase(str(base)))
    return cand_norm.is_relative_to(base_norm)


@dataclass(frozen=True)
class JanusPaths:
    """Canonical paths inside a Janus brain root (default: ~/.janus)."""

    root: Path

    @classmethod
    def from_env(cls, root: Path | str | None = None) -> JanusPaths:
        if root is not None:
            return cls(root=Path(root).expanduser().resolve())
        env_home = os.environ.get(JANUS_HOME_ENV)
        if env_home:
            return cls(root=Path(env_home).expanduser().resolve())
        return cls(root=(Path.home() / ".janus").resolve())

    @property
    def config_file(self) -> Path:
        return self.root / "janus.yaml"

    @property
    def permissions_file(self) -> Path:
        return self.root / "permissions.yaml"

    @property
    def env_file(self) -> Path:
        return self.root / ".env"

    @property
    def gitignore_file(self) -> Path:
        return self.root / ".gitignore"

    @property
    def core_dir(self) -> Path:
        return self.root / "core"

    @property
    def identity_file(self) -> Path:
        return self.core_dir / "identity.md"

    @property
    def preferences_file(self) -> Path:
        return self.core_dir / "preferences.md"

    @property
    def core_imports_dir(self) -> Path:
        return self.core_dir / "imports"

    @property
    def projects_dir(self) -> Path:
        return self.root / "projects"

    @property
    def memory_dir(self) -> Path:
        return self.root / "memory"

    @property
    def semantic_dir(self) -> Path:
        return self.memory_dir / "semantic"

    @property
    def episodic_dir(self) -> Path:
        return self.memory_dir / "episodic"

    @property
    def proposals_dir(self) -> Path:
        return self.memory_dir / "proposals"

    @property
    def state_dir(self) -> Path:
        return self.root / "state"

    @property
    def briefing_file(self) -> Path:
        return self.state_dir / "BRIEFING.md"

    @property
    def usage_ledger_file(self) -> Path:
        return self.state_dir / "usage.jsonl"

    @property
    def pause_file(self) -> Path:
        return self.state_dir / "pause.json"

    @property
    def ledger_overview_file(self) -> Path:
        return self.state_dir / "ledger.md"

    @property
    def ledger_dir(self) -> Path:
        return self.state_dir / "ledger"

    @property
    def ledger_active_dir(self) -> Path:
        return self.ledger_dir / "active"

    @property
    def ledger_archive_dir(self) -> Path:
        return self.ledger_dir / "archive"

    @property
    def inbox_dir(self) -> Path:
        return self.state_dir / "inbox"

    @property
    def cache_dir(self) -> Path:
        return self.state_dir / "cache"

    @property
    def cursors_dir(self) -> Path:
        return self.state_dir / "cursors"

    @property
    def handoffs_dir(self) -> Path:
        return self.state_dir / "handoffs"

    @property
    def actions_dir(self) -> Path:
        return self.state_dir / "actions"

    @property
    def index_dir(self) -> Path:
        return self.root / ".index"

    @property
    def index_db_file(self) -> Path:
        return self.index_dir / "janus.db"

    @property
    def lock_file(self) -> Path:
        return self.index_dir / "janus.lock"

    def all_directories(self) -> tuple[Path, ...]:
        return (
            self.root,
            self.core_dir,
            self.projects_dir,
            self.semantic_dir,
            self.episodic_dir,
            self.proposals_dir,
            self.ledger_active_dir,
            self.ledger_archive_dir,
            self.inbox_dir,
            self.cache_dir,
            self.cursors_dir,
            self.handoffs_dir,
            self.actions_dir,
            self.index_dir,
        )

    def ensure_layout(self, *, write_gitignore: bool = True) -> None:
        """Create the canonical directory tree and optional default .gitignore."""
        for directory in self.all_directories():
            directory.mkdir(parents=True, exist_ok=True)
        if write_gitignore and not self.gitignore_file.exists():
            self.gitignore_file.write_text(DEFAULT_GITIGNORE, encoding="utf-8", newline="\n")
