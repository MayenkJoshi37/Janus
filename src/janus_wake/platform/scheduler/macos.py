"""macOS launchd plist generator and launchctl adapter."""

from __future__ import annotations

import plistlib
import shutil
import subprocess
from pathlib import Path

from janus_wake.platform.scheduler.base import ScheduleResult, TaskSpec

_LABELS = ("com.janus.collect", "com.janus.wake")


def build_launchd_plist(label: str, spec: TaskSpec) -> bytes:
    """Serialize a launchd agent plist for ``spec``."""
    data: dict[str, object] = {
        "Label": label,
        "ProgramArguments": [spec.executable, *spec.arguments],
        "RunAtLoad": False,
        "LowPriorityIO": True,
    }
    if spec.mode == "daily_times" and spec.times:
        intervals = []
        for hhmm in spec.times:
            hh, mm = hhmm.split(":")
            intervals.append({"Hour": int(hh), "Minute": int(mm)})
        data["StartCalendarInterval"] = intervals
    else:
        data["StartInterval"] = max(60, spec.interval_minutes * 60)
    return plistlib.dumps(data)


class MacOSScheduler:
    def _agents_dir(self) -> Path:
        return Path.home() / "Library" / "LaunchAgents"

    def preview(self, collect_spec: TaskSpec, wake_spec: TaskSpec) -> dict[str, str]:
        return {
            f"{_LABELS[0]}.plist": build_launchd_plist(_LABELS[0], collect_spec).decode("utf-8"),
            f"{_LABELS[1]}.plist": build_launchd_plist(_LABELS[1], wake_spec).decode("utf-8"),
        }

    def install(self, collect_spec: TaskSpec, wake_spec: TaskSpec) -> ScheduleResult:
        agents = self._agents_dir()
        agents.mkdir(parents=True, exist_ok=True)
        for label, spec in zip(_LABELS, (collect_spec, wake_spec), strict=True):
            plist_path = agents / f"{label}.plist"
            plist_path.write_bytes(build_launchd_plist(label, spec))
            if shutil.which("launchctl"):
                subprocess.run(["launchctl", "unload", str(plist_path)], check=False)
                subprocess.run(["launchctl", "load", str(plist_path)], check=False)
        return ScheduleResult(ok=True, message=f"Installed launchd agents in {agents}")

    def remove(self) -> ScheduleResult:
        agents = self._agents_dir()
        for label in _LABELS:
            plist_path = agents / f"{label}.plist"
            if plist_path.exists():
                if shutil.which("launchctl"):
                    subprocess.run(["launchctl", "unload", str(plist_path)], check=False)
                plist_path.unlink(missing_ok=True)
        return ScheduleResult(ok=True, message="Removed Janus launchd agents.")

    def status(self) -> str:
        agents = self._agents_dir()
        return "\n".join(
            f"[{label}] {'installed' if (agents / f'{label}.plist').exists() else 'not installed'}"
            for label in _LABELS
        )
