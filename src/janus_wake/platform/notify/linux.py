"""Linux notification adapter using notify-send."""

from __future__ import annotations

import shutil
import subprocess


class LinuxNotifier:
    def send(self, title: str, message: str, *, protocol_uri: str | None = None) -> bool:
        del protocol_uri
        if shutil.which("notify-send") is None:
            return False
        proc = subprocess.run(["notify-send", title, message], capture_output=True, check=False)
        return proc.returncode == 0
