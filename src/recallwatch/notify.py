"""macOS desktop notification sent at the end of every run (code only, no agent).

Tells the user a report is ready and how many matches it has, with a sound when something urgent matched.
Prefers terminal-notifier (clicking opens the report) and falls back to the built-in osascript, so nothing
needs installing. Never raises: the report is already written by the time this runs.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


# WHAT: Show a macOS notification for the finished report; urgent matches play a sound.
#       Uses terminal-notifier when installed (click opens the report), otherwise osascript.
# WHY:  The run is on demand / scheduled, so the user needs a nudge, and a louder one when
#       something urgent (stop using / don't eat) matched. Failures are swallowed on purpose:
#       a missing notifier must never fail a run whose report was already written.
# WHO CALLS: main._finish, after the report is rendered and state is recorded.
def notify(message: str, report: Path, urgent: bool) -> None:
    tn = shutil.which("terminal-notifier")
    try:
        if tn:
            cmd = [tn, "-title", "Recall Watchdog", "-message", message, "-open", report.resolve().as_uri()]
            if urgent:
                cmd += ["-sound", "Sosumi"]
            subprocess.run(cmd, check=False, timeout=15)
        else:
            # Double quotes would end the AppleScript string literal, so swap them for single quotes.
            safe = message.replace('"', "'")  # REVIEW(L11): a trailing backslash still breaks the string
            sound = ' sound name "Sosumi"' if urgent else ""
            subprocess.run(
                ["osascript", "-e", f'display notification "{safe}" with title "Recall Watchdog"{sound}'],
                check=False,
                timeout=15,
            )
    except (OSError, subprocess.SubprocessError):
        pass
