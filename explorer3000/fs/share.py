"""The shared folder on the family PC ("David Podatci").

It is a normal local folder (~/David Podatci) that `david-podatci-sync`
keeps in step with the family PC in the background. All the knowledge
lives in the `david-podatci` command; this module only asks it. File Tray
uses the same command.
"""
import os
import subprocess

CLI = os.path.expanduser("~/.local/bin/david-podatci")
NAME = "David Podatci"


def path() -> str:
    """The local folder. Quick: it never touches the network."""
    try:
        result = subprocess.run([CLI, "path"], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def connect() -> tuple:
    """Asks for a sync now (without waiting) and returns (folder, error)."""
    try:
        result = subprocess.run([CLI, "mount"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as error:
        return "", f"Could not connect: {error}"
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip(), ""
    return "", result.stderr.strip() or "Could not connect"


def status() -> str:
    """One line about the background sync, e.g. 'synced 2 min ago'."""
    try:
        result = subprocess.run([CLI, "status"], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip()
