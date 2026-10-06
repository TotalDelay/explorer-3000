"""Left sidebar: global pinned folders and mounted devices.

Any folder dragged onto the sidebar's empty space (or the Pinned heading) is
pinned there permanently. Dropping onto an existing pinned folder moves or
copies into it; dropping onto Trash trashes.
"""
import os

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk

from ..fs import mounts as mounts_mod
from ..fs import share as share_mod
from .filelist import paths_from_file_list

TRASH_KEY = "trash:"
SHARE_KEY = "share:david-podatci"   # the folder on the family PC; its path only exists while connected
DEFAULT_PINS = ["~", TRASH_KEY]
DROP_ACTIONS = Gdk.DragAction.COPY | Gdk.DragAction.MOVE | Gdk.DragAction.LINK


def trash_dir() -> str:
    path = os.path.join(GLib.get_user_data_dir(), "Trash", "files")
    os.makedirs(path, exist_ok=True)
    return path


def pin_info(key: str) -> dict:
    if key == TRASH_KEY:
        return {"name": "Trash", "path": trash_dir(), "icon": "user-trash-symbolic", "trash": True, "key": key}
    if key == SHARE_KEY:
        return {"name": share_mod.NAME, "path": share_mod.path(), "icon": "network-server-symbolic",
                "share": True, "key": key}
    path = os.path.expanduser(key)
    home = os.path.expanduser("~")
    if path == home:
        return {"name": "Home", "path": path, "icon": "user-home-symbolic", "key": key}
    return {"name": os.path.basename(path.rstrip("/")) or "/", "path": path, "icon": "folder-symbolic", "key": key}


class SidebarRow(Gtk.ListBoxRow):
    def __init__(self, sidebar, info: dict):
        super().__init__()
        self.sidebar = sidebar
        self.info = info
        self.path = info["path"]
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        if info.get("gicon") is not None:
            icon = Gtk.Image.new_from_gicon(info["gicon"])
        else:
            icon = Gtk.Image.new_from_icon_name(info.get("icon", "folder-symbolic"))
        icon.set_pixel_size(16)
        box.append(icon)
        label = Gtk.Label(label=info["name"], xalign=0, hexpand=True)
        label.set_ellipsize(3)  # Pango.EllipsizeMode.END
        box.append(label)
        if info.get("unmounted") or (info.get("share") and not self.path):
            label.add_css_class("dim")
            icon.add_css_class("dim")
        if info.get("read_only"):
            lock = Gtk.Image.new_from_icon_name("changes-prevent-symbolic")
            lock.set_pixel_size(12)
            lock.add_css_class("dim")
            lock.set_tooltip_text("Read-only")
            box.append(lock)
        if info.get("ejectable"):
            eject = Gtk.Button.new_from_icon_name("media-eject-symbolic")
            eject.add_css_class("e3k-flat")
            eject.set_tooltip_text("Unmount" if info.get("device") else "Eject")
            eject.connect("clicked", lambda *_: sidebar.on_eject(info))
            box.append(eject)
        self.set_child(box)
        if info.get("share"):
            self.set_tooltip_text(f"{info['name']} \u00b7 click to " + ("open" if self.path else "connect"))
        elif info.get("unmounted"):
            mode = "open" if info.get("removable") else "open read-only"
            self.set_tooltip_text(f"{info['device']} \u00b7 click to {mode}")
        elif info.get("read_only"):
            self.set_tooltip_text(f"{self.path} (read-only)")
        else:
            self.set_tooltip_text(self.path)

        right = Gtk.GestureClick(button=3)
        right.connect("released", self._right)
        self.add_controller(right)
        middle = Gtk.GestureClick(button=2)
        middle.connect("released", lambda *_: self.path and sidebar.on_middle_click(self.path))
        self.add_controller(middle)

        if not self.path or info.get("read_only"):
            return
        drop = Gtk.DropTarget.new(Gdk.FileList, DROP_ACTIONS)
        drop.set_preload(True)
        drop.connect("enter", self._enter)
        drop.connect("motion", lambda target, x, y: self._action(target))
        drop.connect("leave", lambda *_: self.remove_css_class("drop-hover"))
        drop.connect("drop", self._drop)
        self.add_controller(drop)

    def _action(self, target):
        if self.info.get("trash"):
            return Gdk.DragAction.MOVE
        return self.sidebar.preferred_action(target, self.path)

    def _right(self, gesture, n_press, x, y):
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.sidebar.on_context_menu(self, x, y)

    def _enter(self, target, x, y):
        self.add_css_class("drop-hover")
        return self._action(target)

    def _drop(self, target, value, x, y):
        self.remove_css_class("drop-hover")
        paths = paths_from_file_list(value)
        if not paths:
            return False
        self.sidebar.on_drop(paths, self.path, target.get_current_drop(), self, x, y)
        return True


class Sidebar(Gtk.ScrolledWindow):
    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.add_css_class("e3k-sidebar")
        self.on_navigate = lambda path: None
        self.on_middle_click = lambda path: None
        self.on_context_menu = lambda row, x, y: None
        self.on_drop = lambda paths, dest, drop, row, x, y: None
        self.on_eject = lambda info: None
        self.on_mount = lambda info: None
        self.on_open_share = lambda info: None
        self.on_pin = lambda paths: None
        self.preferred_action = lambda target, dest: Gdk.DragAction.COPY

        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, vexpand=True)
        self.set_child(self.box)
        self.pinned = self._section("Pinned")
        self.devices = self._section("Devices")
        self._current = ""
        self.rebuild()

        # Empty space below the lists (and the Pinned heading) accept folders to pin.
        for widget in (self, self.pinned.heading):
            drop = Gtk.DropTarget.new(Gdk.FileList, DROP_ACTIONS)
            drop.set_preload(True)
            drop.connect("enter", self._pin_enter)
            drop.connect("motion", lambda *_: Gdk.DragAction.LINK)
            drop.connect("leave", lambda *_: self.remove_css_class("drop-hover"))
            drop.connect("drop", self._pin_drop)
            widget.add_controller(drop)

        monitor = Gio.VolumeMonitor.get()
        for signal in ("mount-added", "mount-removed", "mount-changed",
                       "volume-added", "volume-removed", "volume-changed"):
            monitor.connect(signal, lambda *_: self.rebuild_devices())
        self._monitor = monitor

    def _section(self, title):
        heading = Gtk.Label(label=title.upper(), xalign=0)
        heading.add_css_class("heading")
        self.box.append(heading)
        listbox = Gtk.ListBox()
        listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        listbox.connect("row-activated", self._activated)
        listbox.heading = heading
        self.box.append(listbox)
        return listbox

    def _activated(self, listbox, row):
        if row.info.get("share"):
            # always through the window: it checks the other PC answers first,
            # so a switched-off PC cannot freeze the file list
            self.on_open_share(row.info)
        elif row.info.get("unmounted"):
            self.on_mount(row.info)
        else:
            self.on_navigate(row.path)

    # ----- pins ---------------------------------------------------------

    def pin_keys(self) -> list:
        keys = self.settings.get("sidebar_pins")
        return list(keys) if isinstance(keys, list) else list(DEFAULT_PINS)

    def pin(self, path: str):
        keys = self.pin_keys()
        key = path if path != os.path.expanduser("~") else "~"
        if path == share_mod.path():
            key = SHARE_KEY     # pin the share itself, not this session's mount point
        if key not in keys:
            keys.append(key)
            self.settings.set("sidebar_pins", keys)
            self.rebuild_pins()

    def unpin(self, key: str):
        keys = self.pin_keys()
        if key in keys:
            keys.remove(key)
            self.settings.set("sidebar_pins", keys)
            self.rebuild_pins()

    def _pin_enter(self, target, x, y):
        self.add_css_class("drop-hover")
        return Gdk.DragAction.LINK

    def _pin_drop(self, target, value, x, y):
        self.remove_css_class("drop-hover")
        paths = [p for p in paths_from_file_list(value) if os.path.isdir(p)]
        if not paths:
            return False
        self.on_pin(paths)
        return True

    # ----- building -----------------------------------------------------

    def rebuild(self):
        self.rebuild_pins()
        self.rebuild_devices()

    def rebuild_pins(self):
        self._fill(self.pinned, [pin_info(key) for key in self.pin_keys()])
        self.set_current(self._current)

    def rebuild_devices(self):
        rows = mounts_mod.mounts()
        self._fill(self.devices, rows)
        self.devices.heading.set_visible(bool(rows))
        self.devices.set_visible(bool(rows))
        self.set_current(self._current)

    def _fill(self, listbox, infos):
        while (child := listbox.get_first_child()) is not None:
            listbox.remove(child)
        for info in infos:
            listbox.append(SidebarRow(self, info))

    def set_current(self, path: str):
        self._current = path
        for listbox in (self.pinned, self.devices):
            match = None
            child = listbox.get_first_child()
            while child is not None:
                if child.path == path:
                    match = child
                child = child.get_next_sibling()
            if match is not None:
                listbox.select_row(match)
            else:
                listbox.unselect_all()
