"""Persistent user state: per-folder pins and window settings.

Stored under ~/.config/explorer3000/ as small JSON files. Nothing is ever
written into the browsed folders themselves.
"""
import json
import os

CONFIG_DIR = os.path.expanduser("~/.config/explorer3000")
PINS_FILE = os.path.join(CONFIG_DIR, "pins.json")
SETTINGS_FILE = os.path.join(CONFIG_DIR, "settings.json")

DEFAULT_SETTINGS = {
    "window": {"width": 1100, "height": 700},
    "sidebar_width": 190,
    "viewer_width": 480,
    "show_hidden": False,
    "sort": {"key": "name", "descending": False},
    "viewer_wrap": True,
}


def _read(path, default):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return default
    return data if isinstance(data, type(default)) else default


def _write(path, data):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


class Pins:
    """Per-folder pins: {folder_path: [entry_name, ...]} in pin order."""

    def __init__(self):
        self.data = _read(PINS_FILE, {})

    def names(self, folder: str) -> list:
        return list(self.data.get(folder, []))

    def is_pinned(self, folder: str, name: str) -> bool:
        return name in self.data.get(folder, [])

    def pin(self, folder: str, name: str):
        names = self.data.setdefault(folder, [])
        if name not in names:
            names.append(name)
            self.save()

    def unpin(self, folder: str, name: str):
        names = self.data.get(folder)
        if names and name in names:
            names.remove(name)
            if not names:
                del self.data[folder]
            self.save()

    def toggle(self, folder: str, name: str):
        if self.is_pinned(folder, name):
            self.unpin(folder, name)
        else:
            self.pin(folder, name)

    def rename(self, folder: str, old: str, new: str):
        names = self.data.get(folder)
        if names and old in names:
            names[names.index(old)] = new
            self.save()

    def move(self, folder: str, name: str, before: str | None):
        """Reorder within the pinned group; before=None appends at the end."""
        names = self.data.get(folder)
        if not names or name not in names:
            return
        names.remove(name)
        if before is None or before not in names:
            names.append(name)
        else:
            names.insert(names.index(before), name)
        self.save()

    def save(self):
        _write(PINS_FILE, self.data)


class Settings:
    def __init__(self):
        self.data = dict(DEFAULT_SETTINGS)
        self.data.update(_read(SETTINGS_FILE, {}))

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value
        self.save()

    def save(self):
        _write(SETTINGS_FILE, self.data)
