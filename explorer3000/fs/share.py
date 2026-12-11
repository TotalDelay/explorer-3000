"""A shared folder kept in step with another PC (shown as "Shared folder").

It is a normal local folder that a sync command keeps in step with the
other PC in the background. All the knowledge lives in that command
(`path`, `mount`, `status`); this module only asks it. The command is
~/.local/bin/share-sync unless EXPLORER3000_SHARE_CLI names another one.
"""
import os
import subprocess

CLI = os.path.expanduser(os.environ.get("EXPLORER3000_SHARE_CLI", "~/.local/bin/share-sync"))
NAME = "Shared folder"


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
