"""Code-enforced write tiers and security audit helpers for ~/.janus/."""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal

from janus_wake.core.config import JanusConfig, PermissionsConfig
from janus_wake.core.paths import is_within, validate_filename_component

WriteActor = Literal["human", "wake_agent", "mcp_agent", "collector_runner", "system"]

# Hard invariants enforced in Python regardless of permissions.yaml contents.
HARD_PROTECTED_PREFIXES: tuple[str, ...] = (
    "core",
    "janus.yaml",
    "permissions.yaml",
    ".env",
    ".git",
)

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("OpenAI/Anthropic-style key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")),
    ("GitHub classic PAT", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("GitHub fine-grained PAT", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")),
    (
        "Private URL token parameter",
        re.compile(r"https?://\S+[?&](?:token|key|secret|sig|auth)=[^&\s]+", re.IGNORECASE),
    ),
    (
        "Private ICS bearer path",
        re.compile(r"https?://\S+(?:/private-[^/\s]+|/secret/[^/\s]+).*\.ics\b", re.IGNORECASE),
    ),
)

_SUSPICIOUS_OPTION_KEYS = frozenset({"password", "api_key", "token", "secret", "ics_url", "url"})


class PermissionDeniedError(PermissionError):
    """Raised when an actor attempts a disallowed write or unsafe path access."""


@dataclass(frozen=True)
class AuditFinding:
    severity: Literal["warning", "error"]
    code: str
    message: str


def _normalize_policy_prefix(prefix: str) -> str:
    cleaned = prefix.strip().replace("\\", "/").strip("/")
    if not cleaned or cleaned in {".", ".."}:
        raise ValueError(f"Invalid policy path prefix: {prefix!r}")
    parts = PurePosixPath(cleaned).parts
    if any(p in {".", ".."} for p in parts):
        raise ValueError(f"Policy path prefix cannot contain traversal: {prefix!r}")
    return "/".join(parts)


class PermissionGuard:
    """Enforces read/write boundaries inside the Janus brain root.

    Note: Guards Janus's own runtime (wake loop, collector runner, MCP tools).
    External harnesses with direct OS filesystem access remain outside Python's sandbox.
    """

    def __init__(self, root: Path, permissions: PermissionsConfig) -> None:
        self.root = Path(os.path.realpath(root))
        self.permissions = permissions

    def _canonicalize_and_validate(self, target: Path | str) -> tuple[Path, str]:
        """Resolve ``target`` relative to ``self.root`` and reject unsafe segments/escapes."""
        raw_str = str(target)
        if "\x00" in raw_str:
            raise PermissionDeniedError(f"Path contains null byte: {target!r}")

        candidate = Path(target)
        if not candidate.is_absolute():
            candidate = self.root / candidate

        # Lexical traversal check before realpath resolution.
        lex_rel_parts: tuple[str, ...]
        try:
            lex_rel_parts = candidate.relative_to(self.root).parts
        except ValueError:
            # Also handle un-resolved symlinked root aliases (e.g. macOS /var -> /private/var).
            real_candidate = Path(os.path.realpath(candidate))
            if not is_within(real_candidate, self.root):
                raise PermissionDeniedError(f"Write outside Janus root denied: {target}") from None
            lex_rel_parts = real_candidate.relative_to(self.root).parts

        # Validate every relative path component against Windows/POSIX hazards.
        for segment in lex_rel_parts:
            if segment in {".", ".."}:
                raise PermissionDeniedError(f"Path traversal denied: {target}")
            try:
                validate_filename_component(segment)
            except ValueError as exc:
                raise PermissionDeniedError(str(exc)) from exc

        # Realpath resolution catches symlinks and Windows NTFS junctions escaping root
        # or redirecting into hard-protected directories such as core/.
        real_candidate = Path(os.path.realpath(candidate))
        if not is_within(real_candidate, self.root):
            raise PermissionDeniedError(
                f"Resolved path escapes Janus root (symlink/junction): {target}"
            )

        real_rel = real_candidate.relative_to(self.root).as_posix()
        for segment in PurePosixPath(real_rel).parts:
            if segment == ".":
                continue
            try:
                validate_filename_component(segment)
            except ValueError as exc:
                raise PermissionDeniedError(f"Resolved path unsafe: {exc}") from exc

        return real_candidate, real_rel

    @staticmethod
    def _matches_prefix(rel_posix: str, prefix: str) -> bool:
        norm_rel = os.path.normcase(rel_posix.replace("/", os.sep))
        norm_pref = os.path.normcase(_normalize_policy_prefix(prefix).replace("/", os.sep))
        return norm_rel == norm_pref or norm_rel.startswith(norm_pref + os.sep)

    def _allowed_prefixes_for(self, actor: WriteActor) -> tuple[str, ...] | None:
        if actor in {"human", "system"}:
            return None  # Unrestricted within root (still checked for containment/safety).
        if actor == "wake_agent":
            return tuple(self.permissions.agent_writable_paths)
        if actor == "mcp_agent":
            return tuple(self.permissions.mcp_writable_paths)
        if actor == "collector_runner":
            return tuple(self.permissions.collector_writable_paths)
        raise PermissionDeniedError(f"Unknown write actor: {actor!r}")

    def check_write(
        self,
        actor: WriteActor,
        target: Path | str,
        *,
        byte_length: int | None = None,
    ) -> Path:
        """Verify ``actor`` may write to ``target`` and return the canonical safe Path."""
        real_path, rel_posix = self._canonicalize_and_validate(target)

        if actor not in {"human", "system"}:
            for protected in HARD_PROTECTED_PREFIXES:
                if self._matches_prefix(rel_posix, protected):
                    raise PermissionDeniedError(
                        f"Actor {actor!r} cannot write to hard-protected path '{rel_posix}'"
                    )

            for ro_prefix in self.permissions.read_only_paths:
                if self._matches_prefix(rel_posix, ro_prefix):
                    raise PermissionDeniedError(
                        f"Actor {actor!r} cannot write to read-only path '{rel_posix}'"
                    )

            allowed = self._allowed_prefixes_for(actor) or ()
            if not any(self._matches_prefix(rel_posix, p) for p in allowed):
                raise PermissionDeniedError(
                    f"Actor {actor!r} is not permitted to write to '{rel_posix}'"
                )

            if byte_length is not None and byte_length > self.permissions.max_write_bytes:
                raise PermissionDeniedError(
                    f"Write of {byte_length} bytes exceeds max_write_bytes "
                    f"({self.permissions.max_write_bytes})"
                )

        return real_path

    def is_native_action_allowed(self, action_type: str) -> bool:
        return action_type in self.permissions.allowed_native_actions

    def audit(
        self,
        *,
        config: JanusConfig | None = None,
        config_text: str | None = None,
        env_file: Path | None = None,
    ) -> list[AuditFinding]:
        """Run static boundary checks used by ``janus gatekeep``."""
        findings: list[AuditFinding] = []

        writable_lists = (
            ("agent_writable_paths", self.permissions.agent_writable_paths),
            ("mcp_writable_paths", self.permissions.mcp_writable_paths),
            ("collector_writable_paths", self.permissions.collector_writable_paths),
        )
        for field_name, prefixes in writable_lists:
            for prefix in prefixes:
                norm = _normalize_policy_prefix(prefix)
                for protected in HARD_PROTECTED_PREFIXES:
                    if self._matches_prefix(norm, protected):
                        findings.append(
                            AuditFinding(
                                severity="error",
                                code="protected_path_in_writable_list",
                                message=(
                                    f"permissions.{field_name} includes protected path '{prefix}' "
                                    "(still blocked at runtime by code invariant)."
                                ),
                            )
                        )

        if config_text:
            for label, pattern in _SECRET_PATTERNS:
                if pattern.search(config_text):
                    findings.append(
                        AuditFinding(
                            severity="error",
                            code="secret_in_config",
                            message=(
                                f"Possible {label} found in janus.yaml; "
                                "move it to keyring or gitignored .env."
                            ),
                        )
                    )

        if config is not None:
            for name, collector in config.collectors.items():
                for opt_key, opt_val in collector.options.items():
                    if (
                        opt_key.lower() in _SUSPICIOUS_OPTION_KEYS
                        and isinstance(opt_val, str)
                        and opt_val.strip()
                    ):
                        findings.append(
                            AuditFinding(
                                severity="warning",
                                code="secret_like_collector_option",
                                message=(
                                    f"Collector '{name}' has non-empty option '{opt_key}'; "
                                    "prefer secret_env referencing keyring/.env."
                                ),
                            )
                        )

        if env_file is not None and env_file.exists() and os.name != "nt":
            mode = stat.S_IMODE(env_file.stat().st_mode)
            if mode & (stat.S_IRWXG | stat.S_IRWXO):
                findings.append(
                    AuditFinding(
                        severity="warning",
                        code="env_file_permissions",
                        message=f"{env_file} has loose permissions ({oct(mode)}); chmod 600.",
                    )
                )

        core_dir = self.root / "core"
        if core_dir.exists():
            real_core = Path(os.path.realpath(core_dir))
            if not is_within(real_core, self.root):
                findings.append(
                    AuditFinding(
                        severity="error",
                        code="core_symlink_escape",
                        message="core/ resolves outside the Janus root directory.",
                    )
                )

        return findings
