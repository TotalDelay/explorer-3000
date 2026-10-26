"""Directory listing into Entry objects usable directly by a Gtk.ListView."""
import os
import time

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, GObject

from . import descriptions

ATTRIBUTES = ",".join([
    Gio.FILE_ATTRIBUTE_STANDARD_NAME,
    Gio.FILE_ATTRIBUTE_STANDARD_DISPLAY_NAME,
    Gio.FILE_ATTRIBUTE_STANDARD_TYPE,
    Gio.FILE_ATTRIBUTE_STANDARD_SIZE,
    Gio.FILE_ATTRIBUTE_STANDARD_ICON,
    Gio.FILE_ATTRIBUTE_STANDARD_CONTENT_TYPE,
    Gio.FILE_ATTRIBUTE_STANDARD_IS_HIDDEN,
    Gio.FILE_ATTRIBUTE_STANDARD_IS_SYMLINK,
    Gio.FILE_ATTRIBUTE_TIME_MODIFIED,
])


class Entry(GObject.Object):
    __gtype_name__ = "E3kEntry"

    name = GObject.Property(type=str, default="")
    path = GObject.Property(type=str, default="")
    is_dir = GObject.Property(type=bool, default=False)
    is_hidden = GObject.Property(type=bool, default=False)
    is_symlink = GObject.Property(type=bool, default=False)
    size = GObject.Property(type=GObject.TYPE_INT64, default=0)
    # Folders: -1 = not calculated, -2 = calculating, >= 0 = total size.
    folder_size = GObject.Property(type=GObject.TYPE_INT64, default=-1)
    size_estimated = GObject.Property(type=bool, default=False)
    mtime = GObject.Property(type=GObject.TYPE_INT64, default=0)
    content_type = GObject.Property(type=str, default="")
    pinned = GObject.Property(type=bool, default=False)
    pin_order = GObject.Property(type=int, default=0)
    icon = GObject.Property(type=Gio.Icon)
    # Pointers (symbolic links): where they point; "" for ordinary entries.
    target = GObject.Property(type=str, default="")
    # True for a pointer whose original no longer exists.
    dangling = GObject.Property(type=bool, default=False)
    # Optional one-line description from the folder's .descriptions.json.
    description = GObject.Property(type=str, default="")


def list_dir(path: str) -> list[Entry]:
    """Returns entries (unsorted). Raises OSError with a readable message."""
    folder = Gio.File.new_for_path(path)
    try:
        enumerator = folder.enumerate_children(
            ATTRIBUTES, Gio.FileQueryInfoFlags.NONE, None
        )
    except GLib.Error as error:
        raise OSError(error.message)
    entries = []
    failures = 0
    while True:
        try:
            info = enumerator.next_file(None)
        except GLib.Error as error:
            # one unreadable entry is skipped; a folder that keeps failing
            # (e.g. a network folder whose connection died) is given up on
            failures += 1
            if failures > 50:
                raise OSError(error.message)
            continue
        failures = 0
        if info is None:
            break
        if descriptions.is_sidecar(info.get_name()):
            continue
        entry = Entry()
        entry.name = info.get_name()
        entry.path = os.path.join(path, entry.name)
        file_type = info.get_file_type()
        entry.is_dir = file_type == Gio.FileType.DIRECTORY or (
            file_type == Gio.FileType.SYMBOLIC_LINK and os.path.isdir(entry.path)
        )
        entry.is_symlink = info.get_is_symlink()
        if entry.is_symlink:
            try:
                entry.target = os.path.realpath(entry.path)
            except OSError:
                entry.target = ""
            entry.dangling = not os.path.exists(entry.path)
        entry.is_hidden = info.get_is_hidden() or entry.name.startswith(".")
        entry.size = 0 if entry.is_dir else info.get_size()
        if entry.is_symlink and not entry.is_dir:
            try:
                entry.size = os.stat(entry.path).st_size
            except OSError:
                entry.size = 0
        mtime = info.get_modification_date_time()
        entry.mtime = int(mtime.to_unix()) if mtime else 0
        entry.content_type = info.get_content_type() or ""
        entry.icon = info.get_icon()
        entries.append(entry)
    enumerator.close(None)
    described = descriptions.load(path)
    if described:
        for entry in entries:
            entry.description = described.get(entry.name, "")
    return entries


def human_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    value = float(size)
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1024
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}" if value < 100 else f"{value:.0f} {unit}"
    return f"{size} B"


def human_time(stamp: int, now: float | None = None) -> str:
    if not stamp:
        return ""
    now = now or time.time()
    local = time.localtime(stamp)
    today = time.localtime(now)
    if local[:3] == today[:3]:
        return "today " + time.strftime("%H:%M", local)
    yesterday = time.localtime(now - 86400)
    if local[:3] == yesterday[:3]:
        return "yesterday " + time.strftime("%H:%M", local)
    if local.tm_year == today.tm_year:
        return time.strftime("%d %b %H:%M", local)
    return time.strftime("%d %b %Y", local)

