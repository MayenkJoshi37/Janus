"""Shared scheduler specification, launcher resolution, and OS factory."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from janus_wake.core.config import JanusConfig


@dataclass(frozen=True)
class ScheduleResult:
    ok: bool
    message: str


@dataclass(frozen=True)
class TaskSpec:
    name: str
    description: str
    executable: str
    arguments: list[str]
    mode: str  # "daily_times" | "interval_minutes"
    times: list[str]
    interval_minutes: int


class SchedulerAdapter(Protocol):
    def preview(self, collect_spec: TaskSpec, wake_spec: TaskSpec) -> dict[str, str]: ...
    def install(self, collect_spec: TaskSpec, wake_spec: TaskSpec) -> ScheduleResult: ...
    def remove(self) -> ScheduleResult: ...
    def status(self) -> str: ...


def resolve_python_launcher(*, windowless: bool = True) -> str:
    """Resolve the absolute Python executable inside the current venv (pythonw on Windows)."""
    exe = Path(sys.executable).resolve()
    if windowless and os.name == "nt":
        pythonw = exe.with_name("pythonw.exe")
        if pythonw.exists():
            return str(pythonw)
    return str(exe)


def build_task_specs(config: JanusConfig, home: Path) -> tuple[TaskSpec, TaskSpec]:
    """Build deterministic TaskSpecs for ``collect`` and ``wake`` jobs."""
    launcher = resolve_python_launcher(windowless=True)
    home_str = str(home.resolve())

    enabled_intervals = [c.interval_minutes for c in config.collectors.values() if c.enabled]
    collect_interval = min(enabled_intervals) if enabled_intervals else 15

    collect_spec = TaskSpec(
        name="JanusCollect",
        description="Run Janus deterministic collectors ($0, zero LLM).",
        executable=launcher,
        arguments=["-m", "janus_wake.cli.app", "collect", "--home", home_str],
        mode="interval_minutes",
        times=[],
        interval_minutes=max(1, collect_interval),
    )

    if config.wake.mode == "schedule":
        wake_spec = TaskSpec(
            name="JanusWake",
            description="Run Janus scheduled wake cycle with empty-wake gate.",
            executable=launcher,
            arguments=["-m", "janus_wake.cli.app", "wake", "--scheduled", "--home", home_str],
            mode="daily_times",
            times=list(config.wake.times),
            interval_minutes=int(config.wake.every_hours * 60),
        )
    else:
        wake_spec = TaskSpec(
            name="JanusWake",
            description="Run Janus scheduled wake cycle with empty-wake gate.",
            executable=launcher,
            arguments=["-m", "janus_wake.cli.app", "wake", "--scheduled", "--home", home_str],
            mode="interval_minutes",
            times=[],
            interval_minutes=max(30, int(config.wake.every_hours * 60)),
        )

    return collect_spec, wake_spec


def get_scheduler() -> SchedulerAdapter:
    if os.name == "nt":
        from janus_wake.platform.scheduler.windows import WindowsScheduler

        return WindowsScheduler()
    if sys.platform == "darwin":
        from janus_wake.platform.scheduler.macos import MacOSScheduler

        return MacOSScheduler()
    from janus_wake.platform.scheduler.linux import LinuxScheduler

    return LinuxScheduler()
