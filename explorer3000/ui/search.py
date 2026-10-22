"""AI file search: the toolbar box and the results panel.

The panel shares a stack with the file list and replaces it while results
are shown; navigating anywhere (or Escape, or the close button) brings the
folder back. The agent itself lives in fs/search.py.
"""
import os

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango

from ..fs import search as search_mod
from ..fs.listing import ATTRIBUTES, Entry
from .filelist import uri_list
from .menu import ContextMenu

HOME = os.path.expanduser("~")


def entry_for(path: str) -> Entry | None:
    """An Entry for one file (same data the folder listing gives)."""
    try:
        info = Gio.File.new_for_path(path).query_info(ATTRIBUTES, Gio.FileQueryInfoFlags.NONE, None)
    except GLib.Error:
        return None
    entry = Entry()
    entry.name = os.path.basename(path.rstrip("/")) or path
    entry.path = path
    entry.is_dir = os.path.isdir(path)
    entry.is_symlink = info.get_is_symlink()
    entry.is_hidden = entry.name.startswith(".")
    entry.size = 0 if entry.is_dir else info.get_size()
    mtime = info.get_modification_date_time()
    entry.mtime = int(mtime.to_unix()) if mtime else 0
    entry.content_type = info.get_content_type() or ""
    entry.icon = info.get_icon()
    return entry


def short_path(path: str) -> str:
    if path == HOME or path.startswith(HOME + "/"):
        return "~" + path[len(HOME):]
    return path


def short_folder(path: str) -> str:
    return short_path(os.path.dirname(path))


def stage_name(stages, index) -> str:
    paths = stages[index]
    if index == 0:
        return "this folder"
    if index == len(stages) - 1 and len(paths) > 1:
        return "all disks"
    if paths[0] == HOME:
        return "your home folder"
    return os.path.basename(paths[0].rstrip("/")) or paths[0]


class ResultRow(Gtk.ListBoxRow):
    def __init__(self, search, entry: Entry, score: float, reason: str, order: int):
        super().__init__()
        self.search = search
        self.entry = entry
        self.score = score
        self.order = order
        self.set_tooltip_text(entry.path)

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        icon = Gtk.Image(pixel_size=24, valign=Gtk.Align.CENTER)
        if entry.icon is not None:
            icon.set_from_gicon(entry.icon)
        else:
            icon.set_from_icon_name("text-x-generic")
        box.append(icon)

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, hexpand=True)
        first = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        name = Gtk.Label(label=entry.name, xalign=0)
        name.add_css_class("name")
        name.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        first.append(name)
        folder = Gtk.Label(label=short_folder(entry.path), xalign=0, hexpand=True)
        folder.add_css_class("dim")
        folder.add_css_class("folder")
        folder.set_ellipsize(Pango.EllipsizeMode.START)
        first.append(folder)
        text.append(first)
        if reason:
            why = Gtk.Label(label=reason, xalign=0)
            why.add_css_class("dim")
            why.add_css_class("reason")
            why.set_ellipsize(Pango.EllipsizeMode.END)
            text.append(why)
        box.append(text)

        jump = Gtk.Button.new_from_icon_name("folder-open-symbolic")
        jump.add_css_class("e3k-flat")
        jump.add_css_class("rowaction")
        jump.set_valign(Gtk.Align.CENTER)
        jump.set_tooltip_text("Open containing folder")
        jump.connect("clicked", lambda *_: self.search.jump_to(self.entry.path))
        box.append(jump)
        self.set_child(box)

        drag = Gtk.DragSource(actions=Gdk.DragAction.COPY | Gdk.DragAction.MOVE | Gdk.DragAction.LINK)
        drag.connect("prepare", self._drag_prepare)
        drag.connect("drag-begin", self._drag_begin)
        self.add_controller(drag)

        right = Gtk.GestureClick(button=3)
        right.connect("released", self._right_released)
        self.add_controller(right)

    def _drag_prepare(self, source, x, y):
        path = self.entry.path
        if not os.path.exists(path):
            return None
        self.search.window.app.dragging_paths = [path]
        self.search.window.app.drag_button = 1
        return Gdk.ContentProvider.new_union([
            Gdk.ContentProvider.new_for_value(Gdk.FileList.new_from_list([Gio.File.new_for_path(path)])),
            Gdk.ContentProvider.new_for_bytes("text/uri-list", GLib.Bytes.new(uri_list([path]).encode())),
            Gdk.ContentProvider.new_for_bytes("text/plain;charset=utf-8", GLib.Bytes.new(path.encode())),
        ])

    def _drag_begin(self, source, drag):
        label = Gtk.Label(label=self.entry.name)
        label.add_css_class("e3k-dragicon")
        Gtk.DragIcon.get_for_drag(drag).set_child(label)

    def _right_released(self, gesture, n_press, x, y):
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.get_parent().select_row(self)
        self.search.row_menu(self, x, y)


class FileSearch:
    """Owns the toolbar search box, the results panel and the running agent."""

    def __init__(self, window):
        self.window = window
        self.agent: search_mod.AgentSearch | None = None
        self.query = ""
        self.count = 0

        self.entry = Gtk.Entry()
        self.entry.add_css_class("e3k-searchentry")
        self.entry.set_placeholder_text("Ask to find a file\u2026")
        self.entry.set_width_chars(26)
        self.entry.set_valign(Gtk.Align.CENTER)
        self.entry.set_margin_start(6)
        self.entry.set_icon_from_icon_name(Gtk.EntryIconPosition.PRIMARY, "system-search-symbolic")
        self.entry.connect("activate", self._activate)
        self.entry.connect("icon-release", self._icon_release)
        self.entry.connect("changed", lambda *_: self._update_entry_icon())
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._entry_key)
        self.entry.add_controller(keys)

        self.panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.panel.add_css_class("e3k-search")
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        head.add_css_class("e3k-search-head")
        self.spinner = Gtk.Spinner()
        head.append(self.spinner)
        self.title = Gtk.Label(xalign=0)
        self.title.add_css_class("title")
        self.title.set_ellipsize(Pango.EllipsizeMode.END)
        head.append(self.title)
        self.scope_label = Gtk.Label(xalign=0, hexpand=True)
        self.scope_label.add_css_class("dim")
        self.scope_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        head.append(self.scope_label)
        self.stop_button = Gtk.Button.new_from_icon_name("process-stop-symbolic")
        self.stop_button.add_css_class("e3k-flat")
        self.stop_button.set_tooltip_text("Stop searching (Esc)")
        self.stop_button.connect("clicked", lambda *_: self.cancel())
        head.append(self.stop_button)
        close = Gtk.Button.new_from_icon_name("window-close-symbolic")
        close.add_css_class("e3k-flat")
        close.set_tooltip_text("Back to the folder")
        close.connect("clicked", lambda *_: self.close())
        head.append(close)
        self.panel.append(head)

        self.message = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER)
        self.message.add_css_class("e3k-search-message")
        self.message.set_valign(Gtk.Align.START)
        self.message.set_visible(False)
        self.panel.append(self.message)

        self.list = Gtk.ListBox()
        self.list.add_css_class("e3k-search-results")
        self.list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.list.set_activate_on_single_click(False)
        self.list.set_sort_func(lambda a, b: (b.score > a.score) - (b.score < a.score) or a.order - b.order)
        self.list.connect("row-activated", lambda _l, row: self.open(row.entry))
        scroller = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(self.list)
        self.panel.append(scroller)

        panel_keys = Gtk.EventControllerKey()
        panel_keys.connect("key-pressed", self._panel_key)
        self.panel.add_controller(panel_keys)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(120)

    # ----- placement ------------------------------------------------------

    def wrap(self, files_widget):
        """The stack that holds the file list and the results panel."""
        self.stack.add_named(files_widget, "files")
        self.stack.add_named(self.panel, "search")
        self.stack.set_visible_child_name("files")
        return self.stack

    @property
    def showing(self) -> bool:
        return self.stack.get_visible_child_name() == "search"

    def show_results(self):
        self.prune()
        self.stack.set_visible_child_name("search")

    def hide_results(self):
        if self.showing:
            self.stack.set_visible_child_name("files")

    def close(self):
        self.cancel()
        self.hide_results()
        self.window.filelist.view.grab_focus()

    # ----- running ----------------------------------------------------------

    def _activate(self, entry):
        query = entry.get_text().strip()
        if not query:
            return
        if query == self.query and not self.showing and (self.agent is not None or self.count):
            self.show_results()  # same question again: show what was found (or is being found)
            return
        self.start(query)

    def start(self, query: str):
        self.cancel()
        self.query = query
        self.count = 0
        while (row := self.list.get_first_child()) is not None:
            self.list.remove(row)
        self.message.set_visible(False)
        folder = self.window.path or HOME
        agent = search_mod.AgentSearch(query, folder, self._event)
        self.agent = agent
        self._set_running(True)
        self.title.set_text(f"Searching {stage_name(agent.stages, 0)}\u2026")
        self.scope_label.set_text(short_path(agent.stages[0][0]))
        self.show_results()
        agent.start()

    def cancel(self):
        agent, self.agent = self.agent, None
        if agent is not None:
            agent.cancel()
            self._set_running(False)
            self.title.set_text(self._summary("Stopped"))
            self.scope_label.set_text("")
            if not self.count:
                self._show_message("Search stopped.")

    def _set_running(self, running: bool):
        self.spinner.set_visible(running)
        self.spinner.set_spinning(running)
        self.stop_button.set_visible(running)
        self._update_entry_icon()

    def _update_entry_icon(self):
        if self.agent is not None:
            icon, tip = "process-stop-symbolic", "Stop searching"
        elif self.entry.get_text():
            icon, tip = "edit-clear-symbolic", "Clear"
        else:
            icon, tip = None, None
        self.entry.set_icon_from_icon_name(Gtk.EntryIconPosition.SECONDARY, icon)
        self.entry.set_icon_tooltip_text(Gtk.EntryIconPosition.SECONDARY, tip)

    def _icon_release(self, entry, position):
        if position != Gtk.EntryIconPosition.SECONDARY:
            return
        if self.agent is not None:
            self.cancel()
        else:
            entry.set_text("")
            self.close()

    def _event(self, agent, kind, data):
        if agent is not self.agent:
            return  # an older search that was replaced or stopped
        if kind == "result":
            self._add_result(data)
        elif kind == "scope":
            index, paths = data
            self.title.set_text(f"Searching {stage_name(agent.stages, index)}\u2026")
            self.scope_label.set_text("; ".join(short_path(p) for p in paths))
        elif kind == "finished":
            self.agent = None
            self._set_running(False)
            self.scope_label.set_text("")
            self.prune()
            if data.get("error"):
                self.title.set_text(self._summary("Search failed"))
                if not self.count:
                    self._show_message(data["error"], error=True)
                else:
                    self.scope_label.set_text(data["error"])
            elif not self.count:
                self.title.set_text(f"Nothing found for \u201c{self.query}\u201d")
                searched = ", ".join(stage_name(agent.stages, i) for i in range(agent.stage + 1))
                limit = " (some places only partly, to keep it quick)" if data.get("timed_out") else ""
                self._show_message(f"Nothing found.\nSearched {searched}{limit}.")
            else:
                self.title.set_text(self._summary(None))
            self.scope_label.set_text(
                (self.scope_label.get_text() + " \u00b7 " if self.scope_label.get_text() else "")
                + f"{data.get('seconds', 0):.0f} s")

    def _summary(self, prefix):
        if prefix and not self.count:
            return f"{prefix}: \u201c{self.query}\u201d"
        found = f"{self.count} result{'s' if self.count != 1 else ''} for \u201c{self.query}\u201d"
        return f"{prefix} \u00b7 {found}" if prefix else found

    def _add_result(self, hit):
        entry = entry_for(hit["path"])
        if entry is None:
            return
        self.count += 1
        self.list.append(ResultRow(self, entry, hit["score"], hit["reason"], self.count))
        self.message.set_visible(False)
        self.title.set_text(self.title.get_text().split(" \u00b7 ")[0] + f" \u00b7 {self.count} found")
        if self.list.get_selected_row() is None:
            self.list.select_row(self.list.get_row_at_index(0))

    def _show_message(self, text, error=False):
        self.message.set_text(text)
        if error:
            self.message.add_css_class("error")
        else:
            self.message.remove_css_class("error")
        self.message.set_visible(True)

    def prune(self):
        """Results that no longer exist on disk are dropped."""
        row = self.list.get_first_child()
        while row is not None:
            following = row.get_next_sibling()
            if isinstance(row, ResultRow) and not os.path.lexists(row.entry.path):
                self.list.remove(row)
                self.count -= 1
            row = following

    # ----- using a result -----------------------------------------------------

    def open(self, entry):
        if not os.path.exists(entry.path):
            self.prune()
            return
        self.window.activate_entry(entry)

    def jump_to(self, path):
        """Opens the folder that holds the result, with it selected."""
        if not os.path.lexists(path):
            self.prune()
            return
        if os.path.isdir(path):
            self.window.navigate(os.path.dirname(path))
            self.window.filelist.select_paths([path])
        else:
            self.window.navigate(path)  # a file path: opens its folder, selects it

    def row_menu(self, row, x, y):
        path = row.entry.path
        menu = ContextMenu()
        menu.item("Open", lambda: self.open(row.entry))
        menu.item("Open containing folder", lambda: self.jump_to(path))
        menu.separator()
        menu.item("Copy path", lambda: self.window._set_clipboard_text(path))
        menu.popup_at(row, x, y)

    # ----- keys ------------------------------------------------------------------

    def _entry_key(self, _controller, keyval, _keycode, _state):
        if keyval == Gdk.KEY_Escape:
            if self.agent is not None:
                self.cancel()
            elif self.showing:
                self.close()
            else:
                self.window.filelist.view.grab_focus()
            return True
        if keyval == Gdk.KEY_Down and self.showing:
            row = self.list.get_selected_row() or self.list.get_row_at_index(0)
            if row is not None:
                self.list.select_row(row)
                row.grab_focus()
                return True
        return False

    def _panel_key(self, _controller, keyval, _keycode, _state):
        if keyval == Gdk.KEY_Escape:
            if self.agent is not None:
                self.cancel()
            else:
                self.close()
            return True
        return False
