"""Linux systemd --user service/timer generator and systemctl adapter."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from janus_wake.platform.scheduler.base import ScheduleResult, TaskSpec


def build_systemd_units(unit_name: str, spec: TaskSpec) -> tuple[str, str]:
    """Return ``(service_text, timer_text)`` for a systemd user unit."""
    exec_start = " ".join(f'"{a}"' if " " in a else a for a in [spec.executable, *spec.arguments])
    service = (
        "[Unit]\n"
        f"Description={spec.description}\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"ExecStart={exec_start}\n"
    )
    if spec.mode == "daily_times" and spec.times:
        on_calendar = "\n".join(f"OnCalendar=*-*-* {t}:00" for t in spec.times)
        schedule_lines = f"{on_calendar}\nPersistent=true"
    else:
        schedule_lines = (
            f"OnBootSec=2min\nOnUnitActiveSec={max(1, spec.interval_minutes)}min\nPersistent=true"
        )
    timer = (
        "[Unit]\n"
        f"Description=Timer for {unit_name}\n\n"
        "[Timer]\n"
        f"{schedule_lines}\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
    return service, timer


class LinuxScheduler:
    def _unit_dir(self) -> Path:
        return Path.home() / ".config" / "systemd" / "user"

    def preview(self, collect_spec: TaskSpec, wake_spec: TaskSpec) -> dict[str, str]:
        c_svc, c_tmr = build_systemd_units("janus-collect", collect_spec)
        w_svc, w_tmr = build_systemd_units("janus-wake", wake_spec)
        return {
            "janus-collect.service": c_svc,
            "janus-collect.timer": c_tmr,
            "janus-wake.service": w_svc,
            "janus-wake.timer": w_tmr,
        }

    def install(self, collect_spec: TaskSpec, wake_spec: TaskSpec) -> ScheduleResult:
        unit_dir = self._unit_dir()
        unit_dir.mkdir(parents=True, exist_ok=True)
        for name, spec in (("janus-collect", collect_spec), ("janus-wake", wake_spec)):
            svc, tmr = build_systemd_units(name, spec)
            (unit_dir / f"{name}.service").write_text(svc, encoding="utf-8")
            (unit_dir / f"{name}.timer").write_text(tmr, encoding="utf-8")
        if shutil.which("systemctl"):
            subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
            for name in ("janus-collect.timer", "janus-wake.timer"):
                subprocess.run(["systemctl", "--user", "enable", "--now", name], check=False)
        return ScheduleResult(ok=True, message=f"Installed systemd user timers in {unit_dir}")

    def remove(self) -> ScheduleResult:
        unit_dir = self._unit_dir()
        if shutil.which("systemctl"):
            for name in ("janus-collect.timer", "janus-wake.timer"):
                subprocess.run(["systemctl", "--user", "disable", "--now", name], check=False)
        for fname in (
            "janus-collect.service",
            "janus-collect.timer",
            "janus-wake.service",
            "janus-wake.timer",
        ):
            (unit_dir / fname).unlink(missing_ok=True)
        return ScheduleResult(ok=True, message="Removed Janus systemd user units.")

    def status(self) -> str:
        unit_dir = self._unit_dir()
        return "\n".join(
            f"[{u}] {'installed' if (unit_dir / f'{u}.timer').exists() else 'not installed'}"
            for u in ("janus-collect", "janus-wake")
        )
