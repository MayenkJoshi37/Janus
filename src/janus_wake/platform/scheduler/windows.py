"""Windows Task Scheduler adapter generating clean XML definitions.

Uses LogonType=InteractiveToken (required for Windows Credential Manager / keyring access),
StartWhenAvailable=true (catches missed wakes after laptop sleep),
MultipleInstancesPolicy=IgnoreNew, and pythonw.exe (zero flashing console windows).
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

from janus_wake.platform.scheduler.base import ScheduleResult, TaskSpec


def _quote_win_args(args: list[str]) -> str:
    return subprocess.list2cmdline(args)


def build_task_xml(spec: TaskSpec, *, start_boundary: str = "2026-01-01T00:00:00") -> str:
    """Render a Windows Task Scheduler 1.2 XML definition for ``spec``."""
    triggers: list[str] = []
    if spec.mode == "daily_times" and spec.times:
        for hhmm in spec.times:
            triggers.append(
                "    <CalendarTrigger>\n"
                f"      <StartBoundary>2026-01-01T{escape(hhmm)}:00</StartBoundary>\n"
                "      <Enabled>true</Enabled>\n"
                "      <ScheduleByDay>\n"
                "        <DaysInterval>1</DaysInterval>\n"
                "      </ScheduleByDay>\n"
                "    </CalendarTrigger>"
            )
    else:
        interval = max(1, spec.interval_minutes)
        triggers.append(
            "    <TimeTrigger>\n"
            "      <Repetition>\n"
            f"        <Interval>PT{interval}M</Interval>\n"
            "        <StopAtDurationEnd>false</StopAtDurationEnd>\n"
            "      </Repetition>\n"
            f"      <StartBoundary>{escape(start_boundary)}</StartBoundary>\n"
            "      <Enabled>true</Enabled>\n"
            "    </TimeTrigger>"
        )

    args_str = _quote_win_args(spec.arguments)
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        "  <RegistrationInfo>\n"
        f"    <Description>{escape(spec.description)}</Description>\n"
        "  </RegistrationInfo>\n"
        "  <Triggers>\n"
        + "\n".join(triggers)
        + "\n  </Triggers>\n"
        "  <Principals>\n"
        '    <Principal id="Author">\n'
        "      <LogonType>InteractiveToken</LogonType>\n"
        "      <RunLevel>LeastPrivilege</RunLevel>\n"
        "    </Principal>\n"
        "  </Principals>\n"
        "  <Settings>\n"
        "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n"
        "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n"
        "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n"
        "    <StartWhenAvailable>true</StartWhenAvailable>\n"
        "    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>\n"
        "    <AllowHardTerminate>true</AllowHardTerminate>\n"
        "    <Enabled>true</Enabled>\n"
        "    <Hidden>true</Hidden>\n"
        "    <ExecutionTimeLimit>PT10M</ExecutionTimeLimit>\n"
        "  </Settings>\n"
        '  <Actions Context="Author">\n'
        "    <Exec>\n"
        f"      <Command>{escape(spec.executable)}</Command>\n"
        f"      <Arguments>{escape(args_str)}</Arguments>\n"
        "    </Exec>\n"
        "  </Actions>\n"
        "</Task>\n"
    )


class WindowsScheduler:
    """Installs and manages Janus tasks via ``schtasks``."""

    def preview(self, collect_spec: TaskSpec, wake_spec: TaskSpec) -> dict[str, str]:
        return {
            f"{collect_spec.name}.xml": build_task_xml(collect_spec),
            f"{wake_spec.name}.xml": build_task_xml(wake_spec),
        }

    def install(self, collect_spec: TaskSpec, wake_spec: TaskSpec) -> ScheduleResult:
        if shutil.which("schtasks") is None:
            return ScheduleResult(ok=False, message="schtasks.exe not found on PATH.")

        messages: list[str] = []
        for spec in (collect_spec, wake_spec):
            xml = build_task_xml(spec)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-16", suffix=".xml", delete=False
            ) as tmp:
                tmp_path = Path(tmp.name)
                tmp.write(xml)
            try:
                proc = subprocess.run(
                    ["schtasks", "/Create", "/TN", spec.name, "/XML", str(tmp_path), "/F"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                )
            finally:
                tmp_path.unlink(missing_ok=True)
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout).strip()
                return ScheduleResult(
                    ok=False,
                    message=f"Failed to register {spec.name}: {detail}",
                )
            messages.append(f"Registered {spec.name}")

        return ScheduleResult(ok=True, message="; ".join(messages))

    def remove(self) -> ScheduleResult:
        if shutil.which("schtasks") is None:
            return ScheduleResult(ok=False, message="schtasks.exe not found on PATH.")
        removed: list[str] = []
        for name in ("JanusCollect", "JanusWake"):
            proc = subprocess.run(
                ["schtasks", "/Delete", "/TN", name, "/F"],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0:
                removed.append(name)
        return ScheduleResult(
            ok=True,
            message=f"Removed: {', '.join(removed)}" if removed else "No Janus tasks installed.",
        )

    def status(self) -> str:
        if shutil.which("schtasks") is None:
            return "schtasks.exe unavailable."
        lines: list[str] = []
        for name in ("JanusCollect", "JanusWake"):
            proc = subprocess.run(
                ["schtasks", "/Query", "/TN", name, "/FO", "LIST"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            if proc.returncode == 0:
                lines.append(f"[{name}] installed")
            else:
                lines.append(f"[{name}] not installed")
        return "\n".join(lines)
