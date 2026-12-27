"""Credential storage backed by OS keyring with gitignored .env fallback."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

import keyring
from keyring.errors import KeyringError

from janus_wake.core.locking import atomic_write_text

KEYRING_SERVICE = "janus-wake"
_KEY_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,95}$")

SecretSource = Literal["keyring", "dotenv", "env", "missing"]


def _validate_secret_key(key: str) -> str:
    if not _KEY_NAME_RE.match(key):
        raise ValueError(f"Invalid secret key name: {key!r}")
    return key


def _unescape_double_quoted(raw: str) -> str:
    out: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == "\\" and i + 1 < n:
            nxt = raw[i + 1]
            if nxt in ("\\", '"'):
                out.append(nxt)
            else:
                out.append("\\" + nxt)
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def parse_dotenv(text: str) -> dict[str, str]:
    """Parse a simple KEY=VALUE .env file without external dependencies."""
    entries: dict[str, str] = {}
    for raw_line in re.split(r"\r\n|\r|\n", text):
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1]:
            if v[0] == "'":
                v = v[1:-1]
            elif v[0] == '"':
                v = _unescape_double_quoted(v[1:-1])
        if k:
            entries[k] = v
    return entries


def format_dotenv(entries: dict[str, str]) -> str:
    """Serialize KEY=VALUE pairs safely for .env."""
    lines = ["# Managed by Janus. Never commit this file."]
    for key, value in entries.items():
        if "\n" in value or "\r" in value:
            raise ValueError(f"Secret value for {key!r} cannot contain newlines")
        needs_quotes = any(ch.isspace() or ch in ("#", '"', "'", "=", "\\") for ch in value)
        escaped = value.replace("\\", "\\\\").replace('"', '\\"') if needs_quotes else value
        rendered = f'"{escaped}"' if needs_quotes else value
        lines.append(f"{key}={rendered}")
    return "\n".join(lines) + "\n"


class SecretStore:
    """Resolves credentials from OS keyring -> gitignored .env -> optional process env."""

    def __init__(
        self,
        env_file: Path,
        *,
        service: str = KEYRING_SERVICE,
        use_keyring: bool = True,
        allow_process_env: bool = True,
    ) -> None:
        self.env_file = env_file
        self.service = service
        self.use_keyring = use_keyring
        self.allow_process_env = allow_process_env

    def _read_dotenv(self) -> dict[str, str]:
        if not self.env_file.exists():
            return {}
        return parse_dotenv(self.env_file.read_text(encoding="utf-8"))

    def _write_dotenv(self, entries: dict[str, str]) -> None:
        atomic_write_text(self.env_file, format_dotenv(entries))
        if os.name != "nt":
            os.chmod(self.env_file, 0o600)

    def get(self, key: str) -> str | None:
        _validate_secret_key(key)
        if self.use_keyring:
            try:
                value = keyring.get_password(self.service, key)
                if value is not None:
                    return value
            except (KeyringError, OSError, RuntimeError):
                pass

        dotenv_val = self._read_dotenv().get(key)
        if dotenv_val is not None:
            return dotenv_val

        if self.allow_process_env:
            return os.environ.get(key)
        return None

    def set(self, key: str, value: str, *, prefer_keyring: bool = True) -> SecretSource:
        _validate_secret_key(key)
        if prefer_keyring and self.use_keyring:
            try:
                keyring.set_password(self.service, key, value)
                return "keyring"
            except (KeyringError, OSError, RuntimeError):
                pass

        entries = self._read_dotenv()
        entries[key] = value
        self._write_dotenv(entries)
        return "dotenv"

    def delete(self, key: str) -> bool:
        _validate_secret_key(key)
        removed = False
        if self.use_keyring:
            try:
                existing = keyring.get_password(self.service, key)
                if existing is not None:
                    keyring.delete_password(self.service, key)
                    removed = True
            except (KeyringError, OSError, RuntimeError):
                pass

        entries = self._read_dotenv()
        if key in entries:
            del entries[key]
            self._write_dotenv(entries)
            removed = True
        return removed

    def has(self, key: str) -> bool:
        return self.get(key) is not None

    def masked_source(self, key: str) -> SecretSource:
        """Report where ``key`` lives without ever exposing its value."""
        _validate_secret_key(key)
        if self.use_keyring:
            try:
                if keyring.get_password(self.service, key) is not None:
                    return "keyring"
            except (KeyringError, OSError, RuntimeError):
                pass
        if key in self._read_dotenv():
            return "dotenv"
        if self.allow_process_env and key in os.environ:
            return "env"
        return "missing"


def redact(text: str, secrets: Iterable[str]) -> str:
    """Replace known secret values (>= 4 chars) with a safe placeholder."""
    result = text
    for secret in sorted({s for s in secrets if s and len(s) >= 4}, key=len, reverse=True):
        result = result.replace(secret, "***REDACTED***")
    return result
