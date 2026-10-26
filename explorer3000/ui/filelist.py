"""The main file pane: sortable header + Gtk.ListView of Entry rows.

All mouse behaviour that belongs to a single row (double-click, middle-click,
right-click, dragging out, dropping onto a folder, inline rename) lives in
FileRow. FileList owns the model, sorting, filtering and the pinned group.
The window supplies the callbacks so this widget never touches the
filesystem directly.
"""
import os
import time
import urllib.parse

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, GObject, Graphene, Gtk, Pango

from ..fs.listing import Entry, human_size, human_time

SIZE_WIDTH = 90
TYPE_WIDTH = 100
TIME_WIDTH = 150
PIN_WIDTH = 28
# How long a "Show in folder" target that is not listed yet stays wanted.
PENDING_SECONDS = 5.0
# How long a scrolled-to row is kept in view while a new window settles.
SCROLL_SETTLE_SECONDS = 1.0
SORT_KEYS = ("name", "size", "type", "mtime")


def type_extension(entry: Entry) -> str:
    """Lower-case extension without the dot ('' for folders and bare names)."""
    if entry.is_dir:
        return ""
    return os.path.splitext(entry.name)[1][1:].lower()


def type_label(entry: Entry) -> str:
    if entry.is_symlink:
        return "Pointer (missing)" if entry.dangling else "Pointer"
    if entry.is_dir:
        return "Folder"
    return type_extension(entry).upper() or "File"


def uri_list(paths) -> str:
    return "".join("file://" + urllib.parse.quote(p) + "\r\n" for p in paths)


def point_in(widget, target, x, y):
    """Translates (x, y) from widget to target; PyGObject returns (ok, point)."""
    result = widget.compute_point(target, Graphene.Point(x, y))
    point = result[1] if isinstance(result, tuple) else result
    return point.x, point.y


def paths_from_file_list(file_list: Gdk.FileList) -> list[str]:
    paths = []
    for gfile in file_list.get_files():
        path = gfile.get_path()
        if path:
            paths.append(path)
    return paths


class FileRow(Gtk.Box):
    """One row widget, recycled by the ListView factory."""

    def __init__(self, filelist):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.filelist = filelist
        self.entry: Entry | None = None
        self.position = -1
        self._icon_handler = 0
        self.add_css_class("e3k-filerow")

        self.icon = Gtk.Image(pixel_size=20)
        self.pointer_mark = Gtk.Image.new_from_icon_name("emblem-symbolic-link")
        self.pointer_mark.set_pixel_size(10)
        self.pointer_mark.set_halign(Gtk.Align.END)
        self.pointer_mark.set_valign(Gtk.Align.END)
        self.pointer_mark.add_css_class("pointer-mark")
        self.pointer_mark.set_visible(False)
        icon_overlay = Gtk.Overlay()
        icon_overlay.set_child(self.icon)
        icon_overlay.add_overlay(self.pointer_mark)
        self.append(icon_overlay)

        self.name_label = Gtk.Label(xalign=0, hexpand=True)
        self.name_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.desc_label = Gtk.Label(xalign=0, hexpand=True, visible=False)
        self.desc_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.desc_label.add_css_class("dim")
        self.desc_label.add_css_class("description")
        name_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10, hexpand=True)
        name_box.append(self.name_label)
        name_box.append(self.desc_label)
        self.name_entry = Gtk.Entry(hexpand=True)
        self.name_entry.connect("activate", self._commit_rename)
        self.name_entry.connect("notify::has-focus", self._entry_focus_changed)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._entry_key)
        self.name_entry.add_controller(keys)
        self.name_stack = Gtk.Stack(hexpand=True)
        self.name_stack.set_hhomogeneous(False)
        self.name_stack.add_named(name_box, "label")
        self.name_stack.add_named(self.name_entry, "entry")
        self.append(self.name_stack)

        self.size_label = Gtk.Label(xalign=1, width_request=SIZE_WIDTH)
        self.size_label.add_css_class("dim")
        self.append(self.size_label)
        self.type_label = Gtk.Label(xalign=0, width_request=TYPE_WIDTH)
        self.type_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.type_label.add_css_class("dim")
        self.append(self.type_label)
        self.time_label = Gtk.Label(xalign=0, width_request=TIME_WIDTH)
        self.time_label.add_css_class("dim")
        self.append(self.time_label)

        self.pin_button = self._action_button("non-starred-symbolic", "Pin to top of this folder", lambda e: self.filelist.on_toggle_pin(e))
        self.pin_button.add_css_class("pin")

        self.set_has_tooltip(True)
        self.connect("query-tooltip", self._tooltip)

        # Right button: menu on release (so a right-drag can still start).
        right = Gtk.GestureClick(button=3)
        right.connect("pressed", self._right_pressed)
        right.connect("released", self._right_released)
        self.add_controller(right)
        middle = Gtk.GestureClick(button=2)
        middle.connect("released", self._middle_released)
        self.add_controller(middle)

        for button in (1, 3):
            drag = Gtk.DragSource(actions=Gdk.DragAction.COPY | Gdk.DragAction.MOVE | Gdk.DragAction.LINK)
            drag.set_button(button)
            drag.connect("prepare", self._drag_prepare, button)
            drag.connect("drag-begin", self._drag_begin)
            drag.connect("drag-end", self._drag_end)
            self.add_controller(drag)

        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY | Gdk.DragAction.MOVE | Gdk.DragAction.LINK)
        drop.set_preload(True)
        drop.connect("accept", self._drop_accept)
        drop.connect("enter", self._drop_enter)
        drop.connect("motion", self._drop_motion)
        drop.connect("leave", self._drop_leave)
        drop.connect("drop", self._drop)
        self.add_controller(drop)

    def _action_button(self, icon, tooltip, handler):
        button = Gtk.Button.new_from_icon_name(icon)
        button.add_css_class("e3k-flat")
        button.add_css_class("rowaction")
        button.set_size_request(PIN_WIDTH, -1)
        button.set_valign(Gtk.Align.CENTER)
        button.set_tooltip_text(tooltip)
        button.connect("clicked", lambda *_: self.entry is not None and handler(self.entry))
        self.append(button)
        return button

    # ----- binding ------------------------------------------------------

    def bind(self, entry: Entry, position: int, pinned_last: bool):
        if self.entry is not None and self._icon_handler:
            self.entry.disconnect(self._icon_handler)
        self.entry = entry
        self.position = position
        self._icon_handler = entry.connect("notify::icon", lambda *_: self._show_icon())
        self._show_icon()
        self.name_label.set_text(entry.name)
        self.desc_label.set_text(entry.description)
        self.desc_label.set_visible(bool(entry.description))
        # With a description beside it the name keeps its full width.
        self.name_label.set_hexpand(not entry.description)
        self.name_label.set_ellipsize(Pango.EllipsizeMode.NONE if entry.description else Pango.EllipsizeMode.MIDDLE)
        self.pointer_mark.set_visible(entry.is_symlink)
        self.name_stack.set_visible_child_name("label")
        self.pin_button.set_icon_name("starred-symbolic" if entry.pinned else "non-starred-symbolic")
        self.pin_button.set_tooltip_text("Unpin" if entry.pinned else "Pin to top of this folder")
        if entry.pinned:
            self.pin_button.add_css_class("active")
        else:
            self.pin_button.remove_css_class("active")
        self.size_label.set_text(self.filelist.size_text(entry))
        self.type_label.set_text(type_label(entry))
        self.time_label.set_text(human_time(entry.mtime, self.filelist.now))
        for css, on in (
            ("hidden-file", entry.is_hidden),
            ("pinned-last", pinned_last),
            ("cut", entry.path in self.filelist.cut_paths),
            ("dangling", entry.dangling),
        ):
            if on:
                self.add_css_class(css)
            else:
                self.remove_css_class(css)
        self.remove_css_class("drop-hover")

    def _show_icon(self):
        if self.entry is None:
            return
        if self.entry.icon is not None:
            self.icon.set_from_gicon(self.entry.icon)
        else:
            self.icon.set_from_icon_name("text-x-generic")

    def unbind(self):
        if self.entry is not None and self._icon_handler:
            self.entry.disconnect(self._icon_handler)
        self._icon_handler = 0
        self.entry = None
        self.position = -1

    # ----- tooltips -----------------------------------------------------

    def _tooltip(self, _widget, _x, _y, _keyboard, tooltip):
        if self.entry is None or self.name_stack.get_visible_child_name() == "entry":
            return False
        tooltip.set_text(self.filelist.describe(self.entry))
        return True

    # ----- clicks -------------------------------------------------------

    def _right_pressed(self, gesture, n_press, x, y):
        if self.entry is None:
            return
        if not self.filelist.is_entry_selected(self.entry):
            self.filelist.select_only_entry(self.entry)

    def _right_released(self, gesture, n_press, x, y):
        if self.entry is None:
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        vx, vy = point_in(self, self.filelist.view, x, y)
        self.filelist.on_context_menu(vx, vy)

    def _middle_released(self, gesture, n_press, x, y):
        if self.entry is None:
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        if 0 <= x < self.get_width() and 0 <= y < self.get_height():
            self.filelist.on_middle_click(self.entry)

    # ----- inline rename ------------------------------------------------

    def start_rename(self):
        if self.entry is None:
            return
        self.name_entry.set_text(self.entry.name)
        self.name_stack.set_visible_child_name("entry")
        self.name_entry.grab_focus()
        name = self.entry.name
        stem = name if self.entry.is_dir else name.rsplit(".", 1)[0] if "." in name[1:] else name
        self.name_entry.select_region(0, len(stem))
        self.filelist.renaming_row = self

    def cancel_rename(self):
        if self.filelist.renaming_row is self:
            self.filelist.renaming_row = None
        self.name_stack.set_visible_child_name("label")
        self.filelist.view.grab_focus()

    def _commit_rename(self, *_):
        if self.filelist.renaming_row is not self or self.entry is None:
            return
        new_name = self.name_entry.get_text().strip()
        entry = self.entry
        self.cancel_rename()
        if new_name and new_name != entry.name:
            self.filelist.on_rename(entry, new_name)

    def _entry_key(self, _controller, keyval, _keycode, _state):
        if keyval == Gdk.KEY_Escape:
            self.cancel_rename()
            return True
        return False

    def _entry_focus_changed(self, entry, _pspec):
        if not entry.has_focus() and self.filelist.renaming_row is self:
            self._commit_rename()

    # ----- drag source --------------------------------------------------

    def _drag_prepare(self, source, x, y, button):
        if self.entry is None or self.name_stack.get_visible_child_name() == "entry":
            return None
        if not self.filelist.is_entry_selected(self.entry):
            self.filelist.select_only_entry(self.entry)
        paths = self.filelist.selected_paths()
        if not paths:
            return None
        self.filelist.on_drag_start(paths, button)
        return Gdk.ContentProvider.new_union([
            Gdk.ContentProvider.new_for_value(
                Gdk.FileList.new_from_list([Gio.File.new_for_path(p) for p in paths])
            ),
            Gdk.ContentProvider.new_for_bytes("text/uri-list", GLib.Bytes.new(uri_list(paths).encode())),
            Gdk.ContentProvider.new_for_bytes(
                "text/plain;charset=utf-8", GLib.Bytes.new("\n".join(paths).encode())
            ),
        ])

    def _drag_begin(self, source, drag):
        paths = self.filelist.selected_paths()
        if len(paths) == 1:
            label = Gtk.Label(label=self.entry.name if self.entry else "")
        else:
            label = Gtk.Label(label=f"{len(paths)} items")
        label.add_css_class("e3k-dragicon")
        icon = Gtk.DragIcon.get_for_drag(drag)
        icon.set_child(label)
        source.set_icon(Gtk.WidgetPaintable.new(label), 0, 0)

    def _drag_end(self, source, drag, delete_data):
        self.filelist.on_drag_end()

    # ----- drop target (folders only) -----------------------------------

    def _drop_accept(self, target, drop):
        return self.entry is not None and self.entry.is_dir

    def _drop_enter(self, target, x, y):
        if self.entry is None or not self.entry.is_dir:
            return 0
        self.add_css_class("drop-hover")
        return self.filelist.preferred_action(target, self.entry.path)

    def _drop_motion(self, target, x, y):
        if self.entry is None or not self.entry.is_dir:
            return 0
        return self.filelist.preferred_action(target, self.entry.path)

    def _drop_leave(self, target):
        self.remove_css_class("drop-hover")

    def _drop(self, target, value, x, y):
        self.remove_css_class("drop-hover")
        if self.entry is None or not self.entry.is_dir:
            return False
        paths = paths_from_file_list(value)
        if not paths:
            return False
        vx, vy = point_in(self, self.filelist.view, x, y)
        self.filelist.on_drop(paths, self.entry.path, target.get_current_drop(), vx, vy)
        return True


class FileList(Gtk.Box):
    __gsignals__ = {
        "selection-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "sort-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.entries: list[Entry] = []
        self.show_hidden = False
        self.sort_key = "name"
        self.sort_desc = False
        self.cut_paths: set[str] = set()
        self.renaming_row: FileRow | None = None
        self.rows: set[FileRow] = set()
        self.now = time.time()

        # Callbacks the window wires up.
        self.on_activate = lambda entry: None
        self.on_middle_click = lambda entry: None
        self.on_context_menu = lambda x, y: None
        self.on_background_menu = lambda x, y: None
        self.on_rename = lambda entry, new_name: None
        self.on_drop = lambda paths, dest, drop, x, y: None
        self.on_drag_start = lambda paths, button: None
        self.on_drag_end = lambda: None
        self.on_toggle_pin = lambda entry: None
        self.describe = lambda entry: entry.path
        self.preferred_action = lambda target, dest: Gdk.DragAction.COPY

        self.header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.header.add_css_class("e3k-header")
        self.header_buttons = {}
        self.header.append(Gtk.Box(width_request=20))
        for key, label, width, xalign in (
            ("name", "Name", -1, 0),
            ("size", "Size", SIZE_WIDTH, 1),
            ("type", "Type", TYPE_WIDTH, 0),
            ("mtime", "Modified", TIME_WIDTH, 0),
        ):
            button = Gtk.Button()
            button.add_css_class("e3k-flat")
            inner = Gtk.Label(label=label, xalign=xalign)
            button.set_child(inner)
            if width > 0:
                button.set_size_request(width, -1)
            else:
                button.set_hexpand(True)
            button.connect("clicked", self._header_clicked, key)
            self.header_buttons[key] = (button, inner, label)
            self.header.append(button)
        self.header.append(Gtk.Box(width_request=PIN_WIDTH))
        self.append(self.header)

        self.store = Gio.ListStore.new(Entry)
        self.selection = Gtk.MultiSelection.new(self.store)
        self.selection.connect("selection-changed", lambda *_: self.emit("selection-changed"))
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._setup)
        factory.connect("bind", self._bind)
        factory.connect("unbind", self._unbind)
        factory.connect("teardown", self._teardown)
        self.view = Gtk.ListView.new(self.selection, factory)
        self.view.add_css_class("e3k-files")
        self.view.set_enable_rubberband(True)
        self._tame_rubberband()
        self.view.set_single_click_activate(False)
        self.view.set_vexpand(True)
        self.view.connect("activate", self._activated)

        background = Gtk.GestureClick(button=3)
        background.connect("released", self._background_right)
        self.view.add_controller(background)
        deselect = Gtk.GestureClick(button=1)
        deselect.connect("pressed", self._background_left)
        self.view.add_controller(deselect)

        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY | Gdk.DragAction.MOVE | Gdk.DragAction.LINK)
        drop.set_preload(True)
        drop.connect("enter", lambda target, x, y: self.preferred_action(target, self.current_folder))
        drop.connect("motion", lambda target, x, y: self.preferred_action(target, self.current_folder))
        drop.connect("drop", self._background_drop)
        self.view.add_controller(drop)
        self.current_folder = ""
        # "Show in folder" requests: paths to select once they are listed.
        self._pending: set[str] = set()
        self._pending_folder = ""
        self._pending_until = 0.0
        self._scroll_path = ""
        self._scroll_tick = 0
        self._scroll_height = -1
        self._scroll_until = 0.0

        self.scroller = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        self.scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.scroller.set_child(self.view)
        self.append(self.scroller)
        self._update_header()

    # ----- factory ------------------------------------------------------

    def _setup(self, factory, item):
        row = FileRow(self)
        item.set_child(row)
        self.rows.add(row)

    def _bind(self, factory, item):
        row = item.get_child()
        entry = item.get_item()
        position = item.get_position()
        pinned_last = entry.pinned and (
            position + 1 >= self.store.get_n_items() or not self.store.get_item(position + 1).pinned
        )
        row.bind(entry, position, pinned_last)

    def _unbind(self, factory, item):
        row = item.get_child()
        if self.renaming_row is row:
            row.cancel_rename()
        row.unbind()

    def _teardown(self, factory, item):
        self.rows.discard(item.get_child())

    # ----- population ---------------------------------------------------

    def set_entries(self, folder: str, entries: list[Entry], keep_selection=True):
        if folder != self.current_folder:
            self._pending.clear()
        self.current_folder = folder
        selected = set(self.selected_paths()) if keep_selection else set()
        pending = self._take_pending(entries)
        selected |= pending
        self.entries = entries
        self.now = time.time()
        self._refill(selected)
        if pending:
            self._scroll_into_view(min(pending, key=self._index_of_path))

    def _visible_sorted(self) -> list[Entry]:
        rows = [e for e in self.entries if self.show_hidden or not e.is_hidden]
        key = self.sort_key
        desc = self.sort_desc

        def sort_value(entry):
            if key == "size":
                return entry.folder_size if entry.is_dir else entry.size
            if key == "mtime":
                return entry.mtime
            if key == "type":
                return (type_extension(entry), entry.name.lower())
            return entry.name.lower()

        rows.sort(key=lambda e: (e.name.lower(),))
        rows.sort(key=sort_value, reverse=desc)
        if key != "size":
            rows.sort(key=lambda e: not e.is_dir)
        rows.sort(key=lambda e: (not e.pinned, e.pin_order if e.pinned else 0))
        return rows

    @staticmethod
    def size_text(entry: Entry) -> str:
        if not entry.is_dir:
            return human_size(entry.size)
        if entry.folder_size == -2:
            return "\u2026"
        if entry.folder_size >= 0:
            return human_size(entry.folder_size)
        return ""

    def update_size(self, path: str):
        """Refreshes one folder's size cell in place (no reordering)."""
        for row in self.rows:
            if row.entry is not None and row.entry.path == path:
                row.size_label.set_text(self.size_text(row.entry))

    def order_is_current(self) -> bool:
        wanted = [e.path for e in self._visible_sorted()]
        shown = [self.store.get_item(i).path for i in range(self.store.get_n_items())]
        return wanted == shown

    def _refill(self, selected_paths: set[str]):
        rows = self._visible_sorted()
        self.store.splice(0, self.store.get_n_items(), rows)
        if selected_paths:
            bitset = Gtk.Bitset.new_empty()
            for index, entry in enumerate(rows):
                if entry.path in selected_paths:
                    bitset.add(index)
            self.selection.set_selection(bitset, Gtk.Bitset.new_range(0, len(rows)))
        self.emit("selection-changed")

    def refresh_rows(self):
        """Re-binds visible rows (cut marks, pins) without rebuilding."""
        self._refill(set(self.selected_paths()))

    def scroll_to_top(self):
        if self.store.get_n_items():
            self.view.scroll_to(0, Gtk.ListScrollFlags.NONE, None)
        # The ListView re-lays out after the model change and may restore the
        # old offset; force the top again once that has happened.
        GLib.timeout_add(60, lambda: self.scroller.get_vadjustment().set_value(0) or False)

    def set_show_hidden(self, show: bool):
        self.show_hidden = show
        self._refill(set(self.selected_paths()))
        self.scroll_to_top()

    def set_sort(self, key: str, descending: bool):
        if key not in SORT_KEYS:
            key, descending = "name", False
        self.sort_key = key
        self.sort_desc = descending
        self._update_header()
        self._refill(set(self.selected_paths()))
        self.scroll_to_top()

    def _header_clicked(self, _button, key):
        if key == self.sort_key:
            self.sort_desc = not self.sort_desc
        else:
            self.sort_key = key
            self.sort_desc = key not in ("name", "type")
        self._update_header()
        self._refill(set(self.selected_paths()))
        self.scroll_to_top()
        self.emit("sort-changed")

    def _update_header(self):
        for key, (button, inner, label) in self.header_buttons.items():
            if key == self.sort_key:
                inner.set_text(f"{label} {'\u25bc' if self.sort_desc else '\u25b2'}")
                button.add_css_class("active")
            else:
                inner.set_text(label)
                button.remove_css_class("active")

    # ----- selection helpers --------------------------------------------

    def position_of(self, entry: Entry) -> int:
        """Current index of an entry; row widgets must not cache this, as
        GTK does not rebind rows whose item merely moved during a re-sort."""
        found, position = self.store.find(entry)
        return position if found else -1

    def is_entry_selected(self, entry: Entry) -> bool:
        position = self.position_of(entry)
        return position >= 0 and self.selection.is_selected(position)

    def select_only_entry(self, entry: Entry):
        position = self.position_of(entry)
        if position >= 0:
            self.selection.select_item(position, True)

    def select_paths(self, paths, wait_for_missing=False):
        """Selects these paths and scrolls the first one into view.

        With wait_for_missing, paths not listed yet (a file that appeared a
        moment ago) stay pending for a few seconds and are selected when a
        reload of this folder brings them in.
        """
        wanted = set(paths)
        bitset = Gtk.Bitset.new_empty()
        first = -1
        found = set()
        for index in range(self.store.get_n_items()):
            path = self.store.get_item(index).path
            if path in wanted:
                bitset.add(index)
                found.add(path)
                if first < 0:
                    first = index
        self.selection.set_selection(bitset, Gtk.Bitset.new_range(0, self.store.get_n_items()))
        self._pending = (wanted - found) if wait_for_missing else set()
        self._pending_folder = self.current_folder
        self._pending_until = time.monotonic() + PENDING_SECONDS
        if first >= 0:
            self._scroll_into_view(self.store.get_item(first).path)

    def _take_pending(self, entries) -> set[str]:
        """Pending paths that this listing now contains (and forgets them)."""
        if not self._pending:
            return set()
        if self.current_folder != self._pending_folder or time.monotonic() > self._pending_until:
            self._pending.clear()
            return set()
        listed = {e.path for e in entries if self.show_hidden or not e.is_hidden}
        found = self._pending & listed
        self._pending -= found
        return found

    def _index_of_path(self, path: str) -> int:
        for index in range(self.store.get_n_items()):
            if self.store.get_item(index).path == path:
                return index
        return -1

    def _scroll_into_view(self, path: str):
        """Scrolls to a row, also in a window that is not laid out yet.

        A ListView without a size (a window just created) mishandles
        scroll_to: it ends up showing a single row at the top and the target
        is nowhere in sight. So the scroll waits for the first frame with a
        real height, and is redone if the height changes in the next second
        (a new window settling into its tile), looking the row up again each
        time (a re-sort may move it).
        """
        self._scroll_path = path
        self._scroll_height = -1
        self._scroll_until = 0.0
        if self.view.get_mapped() and self.view.get_height() > 0:
            self._scroll_height = self.view.get_height()
            self._scroll_until = time.monotonic() + SCROLL_SETTLE_SECONDS
            self._do_scroll()
        if not self._scroll_tick:
            self._scroll_tick = self.view.add_tick_callback(self._keep_scrolled)

    def _keep_scrolled(self, view, clock):
        height = view.get_height()
        if height <= 0:
            return GLib.SOURCE_CONTINUE
        if not self._scroll_until:
            self._scroll_until = time.monotonic() + SCROLL_SETTLE_SECONDS
        if height != self._scroll_height:
            self._scroll_height = height
            self._do_scroll()
        if time.monotonic() < self._scroll_until:
            return GLib.SOURCE_CONTINUE
        self._scroll_tick = 0
        return GLib.SOURCE_REMOVE

    def _do_scroll(self):
        index = self._index_of_path(self._scroll_path)
        if index >= 0:
            self.view.scroll_to(index, Gtk.ListScrollFlags.NONE, None)

    def selected_entries(self) -> list[Entry]:
        result = []
        bitset = self.selection.get_selection()
        found, iterator, value = Gtk.BitsetIter.init_first(bitset)
        while found:
            result.append(self.store.get_item(value))
            found, value = iterator.next()
        return result

    def selected_paths(self) -> list[str]:
        return [e.path for e in self.selected_entries()]

    def entry_at(self, path: str) -> Entry | None:
        for entry in self.entries:
            if entry.path == path:
                return entry
        return None

    def row_for(self, path: str) -> FileRow | None:
        for row in self.rows:
            if row.entry is not None and row.entry.path == path:
                return row
        return None

    def start_rename(self, path: str):
        self.select_paths([path])

        def begin():
            row = self.row_for(path)
            if row is not None:
                row.start_rename()
            return False
        GLib.idle_add(begin)

    # ----- events -------------------------------------------------------

    def _activated(self, view, position):
        entry = self.store.get_item(position)
        if entry is not None:
            self.on_activate(entry)

    def _row_at(self, y) -> bool:
        """True when a point of the view (view coordinates) is over a row."""
        for row in self.rows:
            if row.entry is None:
                continue
            bounds = row.compute_bounds(self.view)[1]
            if bounds.get_y() <= y <= bounds.get_y() + bounds.get_height():
                return True
        return False

    def _tame_rubberband(self):
        """GTK's rubberband gesture claims the press as soon as the pointer
        passes the drag threshold, while a row's drag source ignores movement
        during the first 100 ms. A quick grab-and-pull on a file therefore
        started a selection box instead of moving it. The list's own drag
        gesture is refused when the press lands on a row's icon/name column,
        so the row's drag always wins there; the selection box still starts
        from the size/date columns and the empty area below the rows."""
        controllers = self.view.observe_controllers()
        for index in range(controllers.get_n_items()):
            controller = controllers.get_item(index)
            if type(controller) is Gtk.GestureDrag:
                controller.connect("drag-begin", self._rubberband_begin)

    def _rubberband_begin(self, gesture, x, y):
        if gesture.get_current_button() != 1:
            return
        if self._on_name_column(x, y):
            gesture.set_state(Gtk.EventSequenceState.DENIED)

    def _on_name_column(self, x, y) -> bool:
        """True when a view point is over a row, left of its size column."""
        for row in self.rows:
            if row.entry is None:
                continue
            ok, bounds = row.compute_bounds(self.view)
            if not ok or not (bounds.get_y() <= y < bounds.get_y() + bounds.get_height()):
                continue
            ok, name = row.name_stack.compute_bounds(self.view)
            return ok and x < name.get_x() + name.get_width()
        return False

    def _background_right(self, gesture, n_press, x, y):
        if self._row_at(y):
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.on_background_menu(x, y)

    def _background_left(self, gesture, n_press, x, y):
        if not self._row_at(y):
            self.selection.unselect_all()
            if self.renaming_row is not None:
                self.renaming_row.cancel_rename()

    def _background_drop(self, target, value, x, y):
        paths = paths_from_file_list(value)
        if not paths or not self.current_folder:
            return False
        self.on_drop(paths, self.current_folder, target.get_current_drop(), x, y)
        return True
