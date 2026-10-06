"""The shared folder on the family PC ("David Podatci").

All the knowledge of where it is and how to sign in lives in the
`david-podatci` command (settings in ~/.config/david-podatci.conf); this
module only asks it. File Tray uses the same command.
"""
import os
import subprocess

CLI = os.path.expanduser("~/.local/bin/david-podatci")
NAME = "David Podatci"


def path() -> str:
    """The folder if it is connected right now, else "". Quick: it never
    touches the network, so it is safe to call while drawing the sidebar."""
    try:
        result = subprocess.run([CLI, "path"], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def connect() -> tuple:
    """Connects the folder (slow: run it off the UI thread).
    Returns (folder, error_message)."""
    try:
        result = subprocess.run([CLI, "mount"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as error:
        return "", f"Could not connect: {error}"
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip(), ""
    return "", result.stderr.strip() or "Could not connect"
