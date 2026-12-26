"""Hardened runner for built-in and external JSON v1 collectors."""

from __future__ import annotations

import os
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from janus_wake.collectors.builtin.github import collect_github
from janus_wake.collectors.builtin.ics import collect_ics
from janus_wake.collectors.builtin.imap_mail import collect_imap
from janus_wake.collectors.builtin.notes import collect_notes
from janus_wake.collectors.filter import NoiseFilterConfig, compute_salience, filter_and_dedup
from janus_wake.core.config import CollectorConfig, JanusConfig, PermissionsConfig
from janus_wake.core.locking import atomic_write_json
from janus_wake.core.paths import (
    JanusPaths,
    safe_slug,
    safe_utc_stamp,
    utc_now,
    validate_filename_component,
)
from janus_wake.core.permissions import PermissionGuard
from janus_wake.core.secrets import SecretStore, redact
from janus_wake.models.delta import (
    CollectorHealth,
    CollectorRequest,
    CollectorResponse,
)
from janus_wake.storage.cursor_store import CursorStore

MAX_SEEN_HASHES = 1000

_SAFE_ENV_KEYS = (
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "LANG",
    "LC_ALL",
)


@dataclass(frozen=True)
class CollectorRunResult:
    collector_id: str
    health: CollectorHealth
    emitted: int = 0
    accepted: int = 0
    filtered_noise: int = 0
    duplicates: int = 0
    cursor_advanced: bool = False
    error: str | None = None
    written_paths: list[Path] = field(default_factory=list)


def _build_minimal_env(secret_env_values: dict[str, str]) -> dict[str, str]:
    env: dict[str, str] = {}
    for key in _SAFE_ENV_KEYS:
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    # Only explicitly declared secret_env bindings are exposed to the plugin.
    env.update(secret_env_values)
    return env


def run_external_collector(
    collector_id: str,
    cfg: CollectorConfig,
    request: CollectorRequest,
    secret_env_values: dict[str, str],
) -> CollectorResponse:
    """Execute an external plugin subprocess enforcing timeout, byte cap, and JSON v1 schema."""
    if not cfg.command:
        return CollectorResponse(
            collector_id=collector_id,
            emitted_at=request.now,
            health="error",
            error="External collector has no command configured.",
        )

    env = _build_minimal_env(secret_env_values)
    secret_list = list(secret_env_values.values())
    request_bytes = request.model_dump_json().encode("utf-8")

    try:
        proc = subprocess.Popen(
            cfg.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
    except OSError as exc:
        return CollectorResponse(
            collector_id=collector_id,
            emitted_at=request.now,
            health="error",
            error=redact(f"Failed to launch collector: {exc}", secret_list),
        )

    stdout_chunks: list[bytes] = []
    stderr_chunks: list[bytes] = []
    stdout_overflow = threading.Event()

    def _read_stdout() -> None:
        assert proc.stdout is not None
        total = 0
        limit = cfg.max_output_bytes
        while True:
            chunk = proc.stdout.read(min(65_536, limit - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                stdout_overflow.set()
                proc.kill()
                break
            stdout_chunks.append(chunk)

    def _read_stderr() -> None:
        assert proc.stderr is not None
        data = proc.stderr.read(8192)
        if data:
            stderr_chunks.append(data)

    t_out = threading.Thread(target=_read_stdout, daemon=True)
    t_err = threading.Thread(target=_read_stderr, daemon=True)
    t_out.start()
    t_err.start()

    try:
        assert proc.stdin is not None
        try:
            proc.stdin.write(request_bytes)
            proc.stdin.close()
        except OSError:
            pass
        proc.wait(timeout=cfg.timeout_seconds)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
        t_out.join(timeout=2)
        t_err.join(timeout=2)
        return CollectorResponse(
            collector_id=collector_id,
            emitted_at=request.now,
            health="error",
            error=f"Collector timed out after {cfg.timeout_seconds}s.",
        )

    t_out.join(timeout=2)
    t_err.join(timeout=2)

    if stdout_overflow.is_set():
        return CollectorResponse(
            collector_id=collector_id,
            emitted_at=request.now,
            health="error",
            error=f"Collector stdout exceeded max_output_bytes ({cfg.max_output_bytes}).",
        )

    raw_stderr = b"".join(stderr_chunks).decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        detail = redact(raw_stderr[:500] or f"Exit code {proc.returncode}", secret_list)
        return CollectorResponse(
            collector_id=collector_id,
            emitted_at=request.now,
            health="error",
            error=f"Collector failed (exit {proc.returncode}): {detail}",
        )

    raw_stdout = b"".join(stdout_chunks).decode("utf-8", errors="replace").strip()
    if not raw_stdout:
        return CollectorResponse(
            collector_id=collector_id,
            emitted_at=request.now,
            health="error",
            error="Collector produced empty stdout (expected JSON v1 envelope).",
        )

    try:
        response = CollectorResponse.model_validate_json(raw_stdout)
    except (ValidationError, ValueError) as exc:
        return CollectorResponse(
            collector_id=collector_id,
            emitted_at=request.now,
            health="error",
            error=redact(f"Invalid CollectorResponse JSON: {exc}", secret_list)[:800],
        )

    if response.collector_id != collector_id:
        return CollectorResponse(
            collector_id=collector_id,
            emitted_at=request.now,
            health="error",
            error=(
                f"collector_id mismatch: expected {collector_id!r}, got {response.collector_id!r}"
            ),
        )
    return response


class CollectorRunner:
    """Orchestrates built-in and external collectors with durable dedup and strict isolation."""

    def __init__(
        self,
        paths: JanusPaths,
        config: JanusConfig,
        permissions: PermissionsConfig | None = None,
        secrets: SecretStore | None = None,
    ) -> None:
        self.paths = paths
        self.config = config
        self.permissions = permissions or PermissionsConfig()
        self.guard = PermissionGuard(paths.root, self.permissions)
        self.cursors = CursorStore(paths.cursors_dir)
        self.secrets = secrets or SecretStore(paths.env_file)

    def _resolve_secret_env(self, cfg: CollectorConfig) -> dict[str, str]:
        resolved: dict[str, str] = {}
        for env_name, secret_key in cfg.secret_env.items():
            val = self.secrets.get(secret_key)
            if val is not None:
                resolved[env_name] = val
        return resolved

    def _dispatch(
        self,
        collector_id: str,
        cfg: CollectorConfig,
        request: CollectorRequest,
        secret_env_values: dict[str, str],
    ) -> CollectorResponse:
        if cfg.type == "external":
            return run_external_collector(collector_id, cfg, request, secret_env_values)

        if collector_id == "notes":
            return collect_notes(request)
        if collector_id == "github":
            return collect_github(
                request,
                env_overrides=secret_env_values or None,
                timeout_seconds=cfg.timeout_seconds,
            )
        if collector_id == "ics":
            return collect_ics(
                request,
                env_overrides=secret_env_values or None,
                timeout_seconds=cfg.timeout_seconds,
            )
        if collector_id == "imap":
            return collect_imap(
                request,
                env_overrides=secret_env_values or None,
                timeout_seconds=cfg.timeout_seconds,
            )

        return CollectorResponse(
            collector_id=collector_id,
            emitted_at=request.now,
            health="error",
            error=f"Unknown built-in collector: {collector_id!r}",
        )

    def run_one(self, collector_id: str, *, force: bool = False) -> CollectorRunResult:
        validate_filename_component(collector_id, max_length=64)
        cfg = self.config.collectors.get(collector_id)
        if cfg is None:
            return CollectorRunResult(
                collector_id=collector_id,
                health="error",
                error=f"Collector {collector_id!r} not configured in janus.yaml.",
            )
        if not cfg.enabled and not force:
            return CollectorRunResult(collector_id=collector_id, health="ok")

        now = utc_now()
        plugin_cursor = self.cursors.load(collector_id)
        meta = self.cursors.load_meta(collector_id)
        seen_list_raw = meta.get("seen_hashes")
        seen_list: list[str] = (
            [str(h) for h in seen_list_raw] if isinstance(seen_list_raw, list) else []
        )
        seen_set = set(seen_list)

        secret_env_values = self._resolve_secret_env(cfg)
        request = CollectorRequest(
            collector_id=collector_id,
            cursor=plugin_cursor,
            config=cfg.options,
            now=now,
        )

        response = self._dispatch(collector_id, cfg, request, secret_env_values)
        redacted_error = (
            redact(response.error, secret_env_values.values()) if response.error else None
        )

        # On error: never touch state/inbox/ and never advance plugin cursor.
        if response.health == "error":
            self.cursors.save_meta(
                collector_id,
                {
                    **meta,
                    "last_run_at": now.isoformat(),
                    "last_health": "error",
                    "last_error": redacted_error,
                    "seen_hashes": seen_list[-MAX_SEEN_HASHES:],
                },
            )
            return CollectorRunResult(
                collector_id=collector_id,
                health="error",
                cursor_advanced=False,
                error=redacted_error,
            )

        noise_cfg = NoiseFilterConfig.model_validate(cfg.options.get("noise_filter") or {})
        accepted, dropped_noise, duplicates = filter_and_dedup(
            response.items,
            seen_hashes=seen_set,
            noise_config=noise_cfg,
        )

        stamp = safe_utc_stamp(now)
        safe_cid = safe_slug(collector_id, fallback="collector", max_length=32)
        written_paths: list[Path] = []
        new_hashes: list[str] = []

        for item in accepted:
            digest = item.dedup_hash or item.compute_dedup_hash()
            enriched = item.model_copy(
                update={
                    "dedup_hash": digest,
                    "metadata": {
                        **item.metadata,
                        "collector_id": collector_id,
                        "salience": compute_salience(item),
                    },
                }
            )
            rel_path = f"state/inbox/{stamp}-{safe_cid}-{digest[:12]}.json"
            payload = enriched.model_dump(mode="json")
            target = self.guard.check_write("collector_runner", rel_path)
            atomic_write_json(target, payload)
            written_paths.append(target)
            new_hashes.append(digest)

        for noisy_item, _reason in dropped_noise:
            new_hashes.append(noisy_item.dedup_hash or noisy_item.compute_dedup_hash())

        merged_seen = seen_list + [h for h in new_hashes if h not in seen_set]
        updated_meta = {
            "last_run_at": now.isoformat(),
            "last_health": response.health,
            "last_error": redacted_error,
            "last_accepted": len(accepted),
            "last_filtered_noise": len(dropped_noise),
            "last_duplicates": duplicates,
            "seen_hashes": merged_seen[-MAX_SEEN_HASHES:],
        }

        cursor_advanced = response.next_cursor is not None
        if cursor_advanced:
            assert response.next_cursor is not None
            self.cursors.save(collector_id, response.next_cursor, meta=updated_meta)
        else:
            self.cursors.save_meta(collector_id, updated_meta)

        return CollectorRunResult(
            collector_id=collector_id,
            health=response.health,
            emitted=len(response.items),
            accepted=len(accepted),
            filtered_noise=len(dropped_noise),
            duplicates=duplicates,
            cursor_advanced=cursor_advanced,
            error=redacted_error,
            written_paths=written_paths,
        )

    def run_all_enabled(self) -> list[CollectorRunResult]:
        results: list[CollectorRunResult] = []
        for collector_id, cfg in sorted(self.config.collectors.items()):
            if cfg.enabled:
                results.append(self.run_one(collector_id))
        return results
