"""Windows Toast notifier (passive default + opt-in HKCU janus://triage handler)."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape

from janus_wake.platform.notify.base import parse_protocol_uri

_POWERSHELL_AUMID = (
    r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}"
    r"\WindowsPowerShell\v1.0\powershell.exe"
)


def _send_via_windows_toasts(title: str, message: str, protocol_uri: str | None) -> bool | None:
    try:
        from windows_toasts import Toast, WindowsToaster
    except ImportError:
        return None
    toaster = WindowsToaster("Janus")
    toast = Toast()
    toast.text_fields = [title, message]
    if protocol_uri:
        parse_protocol_uri(protocol_uri)
        toast.launch_action = protocol_uri
    toaster.show_toast(toast)
    return True


def _send_via_powershell(title: str, message: str, protocol_uri: str | None) -> bool:
    ps_bin = shutil.which("powershell")
    if ps_bin is None:
        return False

    launch_attr = ""
    if protocol_uri:
        parse_protocol_uri(protocol_uri)
        launch_attr = f' activationType="protocol" launch="{escape(protocol_uri)}"'

    xml = (
        f"<toast{launch_attr}>"
        "<visual><binding template='ToastGeneric'>"
        f"<text>{escape(title)}</text>"
        f"<text>{escape(message)}</text>"
        "</binding></visual></toast>"
    )
    # Pass XML safely via single-quoted PowerShell literal (double any single quotes).
    xml_ps = xml.replace("'", "''")
    script = (
        "[Windows.UI.Notifications.ToastNotificationManager, "
        "Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; "
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, "
        "ContentType = WindowsRuntime] | Out-Null; "
        f"$xml = New-Object Windows.Data.Xml.Dom.XmlDocument; $xml.LoadXml('{xml_ps}'); "
        "$toast = New-Object Windows.UI.Notifications.ToastNotification $xml; "
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
        f"'{_POWERSHELL_AUMID}').Show($toast)"
    )
    proc = subprocess.run(
        [ps_bin, "-NoProfile", "-WindowStyle", "Hidden", "-Command", script],
        capture_output=True,
        timeout=10,
        check=False,
    )
    return proc.returncode == 0


def build_protocol_command(python_exe: str | None = None) -> str:
    """Build the HKCU protocol command invoking Janus's allowlisted URI parser."""
    exe = python_exe or str(Path(sys.executable).resolve())
    return subprocess.list2cmdline([exe, "-m", "janus_wake.cli.app", "protocol", "%1"])


def register_protocol_handler(python_exe: str | None = None) -> tuple[bool, str]:
    """Register ``janus://`` under HKCU\\Software\\Classes\\janus (no admin required)."""
    if sys.platform != "win32":
        return False, "Protocol handler registration is Windows-only."
    import winreg

    cmd = build_protocol_command(python_exe)
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\janus") as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "URL:Janus Protocol")
            winreg.SetValueEx(key, "URL Protocol", 0, winreg.REG_SZ, "")
        with winreg.CreateKey(
            winreg.HKEY_CURRENT_USER, r"Software\Classes\janus\shell\open\command"
        ) as cmd_key:
            winreg.SetValueEx(cmd_key, "", 0, winreg.REG_SZ, cmd)
    except OSError as exc:
        return False, f"Failed to register HKCU protocol handler: {exc}"
    return True, f"Registered janus:// protocol handler -> {cmd}"


def unregister_protocol_handler() -> tuple[bool, str]:
    """Remove ``HKCU\\Software\\Classes\\janus``."""
    if sys.platform != "win32":
        return False, "Protocol handler removal is Windows-only."
    import winreg

    subkeys = (
        r"Software\Classes\janus\shell\open\command",
        r"Software\Classes\janus\shell\open",
        r"Software\Classes\janus\shell",
        r"Software\Classes\janus",
    )
    removed_any = False
    for sub in subkeys:
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, sub)
            removed_any = True
        except FileNotFoundError:
            continue
        except OSError as exc:
            return False, f"Failed deleting HKCU\\{sub}: {exc}"
    return True, "Removed janus:// handler." if removed_any else "Handler was not registered."


def launch_triage_terminal(item_id: str | None = None) -> bool:
    """Open Windows Terminal (if installed) or default console host running ``janus triage``."""
    exe = str(Path(sys.executable).resolve())
    args = [exe, "-m", "janus_wake.cli.app", "look-ahead"]
    if item_id:
        args.extend(["--days", "7"])
    wt = shutil.which("wt")
    try:
        if wt:
            subprocess.Popen([wt, "new-tab", *args])
        else:
            subprocess.Popen(args, creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        return True
    except OSError:
        return False


class WindowsNotifier:
    """Sends passive Windows Toast notifications (optional click-to-launch URI)."""

    def send(self, title: str, message: str, *, protocol_uri: str | None = None) -> bool:
        try:
            used_sdk = _send_via_windows_toasts(title, message, protocol_uri)
            if used_sdk is not None:
                return used_sdk
            return _send_via_powershell(title, message, protocol_uri)
        except Exception:
            return False
