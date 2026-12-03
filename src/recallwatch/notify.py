"""Desktop notification (terminal-notifier, falling back to osascript)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


def notify(message: str, report: Path, urgent: bool) -> None:
    tn = shutil.which("terminal-notifier")
    try:
        if tn:
            cmd = [tn, "-title", "Recall Watchdog", "-message", message, "-open", report.resolve().as_uri()]
            if urgent:
                cmd += ["-sound", "Sosumi"]
            subprocess.run(cmd, check=False, timeout=15)
        else:
            safe = message.replace('"', "'")
            sound = ' sound name "Sosumi"' if urgent else ""
            subprocess.run(["osascript", "-e", f'display notification "{safe}" with title "Recall Watchdog"{sound}'],
                           check=False, timeout=15)
    except (OSError, subprocess.SubprocessError):
        pass


def open_file(path: Path) -> None:
    subprocess.run(["open", str(path)], check=False)
