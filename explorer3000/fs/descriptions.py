"""Descriptions of files, folders and pointers.

Each folder may hold a hidden sidecar file `.descriptions.json` mapping
entry names to one-line descriptions. It travels with the folder when the
folder is copied, so other tools (and agents) can read it too. A folder
without descriptions has no sidecar at all.
"""
import json
import os

SIDECAR = ".descriptions.json"


def _sidecar(folder: str) -> str:
    return os.path.join(folder, SIDECAR)


def load(folder: str) -> dict:
    try:
        with open(_sidecar(folder), "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items() if isinstance(v, str) and v.strip()}


def _save(folder: str, data: dict):
    path = _sidecar(folder)
    if not data:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        return
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False, sort_keys=True)
    os.replace(tmp, path)


def get(path: str) -> str:
    return load(os.path.dirname(path)).get(os.path.basename(path), "")


def set_description(path: str, text: str):
    """Sets (or clears, with empty text) the description of one entry.
    Raises OSError when the folder cannot be written."""
    folder, name = os.path.dirname(path), os.path.basename(path)
    data = load(folder)
    text = " ".join(text.split())
    if text:
        data[name] = text
    else:
        data.pop(name, None)
    _save(folder, data)


def forget(path: str):
    """Drops the description of an entry that no longer exists. Never raises."""
    try:
        set_description(path, "")
    except OSError:
        pass


def moved(old_path: str, new_path: str):
    """Carries a description along with a rename or move. Never raises."""
    try:
        if old_path == new_path:
            return
        text = get(old_path)
        if not text:
            return
        set_description(new_path, text)
        set_description(old_path, "")
    except OSError:
        pass


def copied(source: str, target: str):
    """Gives a copy the description of its original. Never raises."""
    try:
        text = get(source)
        if text:
            set_description(target, text)
    except OSError:
        pass


def is_sidecar(name: str) -> bool:
    return name == SIDECAR or name == SIDECAR + ".tmp"
