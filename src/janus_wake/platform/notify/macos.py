"""macOS notification adapter using osascript."""

from __future__ import annotations

import shutil
import subprocess


class MacOSNotifier:
    def send(self, title: str, message: str, *, protocol_uri: str | None = None) -> bool:
        del protocol_uri
        if shutil.which("osascript") is None:
            return False
        safe_title = title.replace("\\", "\\\\").replace('"', '\\"')
        safe_msg = message.replace("\\", "\\\\").replace('"', '\\"')
        script = f'display notification "{safe_msg}" with title "{safe_title}"'
        proc = subprocess.run(["osascript", "-e", script], capture_output=True, check=False)
        return proc.returncode == 0
