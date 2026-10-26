"""Main window: toolbar, sidebar, file list, text viewer, status bar.

Everything that touches the filesystem or shows a dialog is routed through
here; the child widgets only report what the mouse did.
"""
import os
import subprocess
import threading
import urllib.parse

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk

from .fs import descriptions, exeicon
from .fs import mounts as mounts_mod
from .fs import operations as ops
from .fs import share as share_mod
from .fs.listing import human_size, list_dir
from .fs.textprobe import is_text_file
from .ui import dialogs
from .ui.filelist import FileList
from .ui.menu import ContextMenu
from .ui.pathbar import PathBar
from .ui.search import FileSearch
from .ui.sidebar import Sidebar
from .ui.viewer import TextViewer

ACTION_NAMES = {
    Gdk.DragAction.COPY: "copy",
    Gdk.DragAction.MOVE: "move",
    Gdk.DragAction.LINK: "link",
}


class ExplorerWindow(Gtk.ApplicationWindow):
    def __init__(self, app, path: str):
        super().__init__(application=app)
        self.app = app
        self.pins = app.pins
        self.settings = app.settings
        self.path = ""
        self.back_stack: list[str] = []
        self.forward_stack: list[str] = []
        self.transfer: ops.Transfer | None = None
        self.drag_button = 1
        self.dragging_paths: list[str] = []
        self._monitor = None
        self._refresh_source = 0
        self._menu_popover = None
        self._size_cancel = threading.Event()
        self._sizes_pending = 0
        self._resort_source = 0

        self.add_css_class("e3k")
        self.set_title("Explorer 3000")
        size = self.settings.get("window", {})
        self.set_default_size(size.get("width", 1100), size.get("height", 700))

        self._build_actions()
        self._build_layout()
        self._build_shortcuts()

        mouse = Gtk.GestureClick(button=0)
        mouse.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        mouse.connect("pressed", self._mouse_button)
        self.add_controller(mouse)
        self.connect("close-request", self._closing)

        self.navigate(path, record=False)

    # ----- layout -------------------------------------------------------

    def _build_layout(self):
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.set_child(root)

        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        toolbar.add_css_class("e3k-toolbar")
        self.back_button = self._tool_button(toolbar, "go-previous-symbolic", "Back", "win.back")
        self.forward_button = self._tool_button(toolbar, "go-next-symbolic", "Forward", "win.forward")
        self.up_button = self._tool_button(toolbar, "go-up-symbolic", "Up", "win.up")
        self._tool_button(toolbar, "edit-copy-symbolic", "Copy folder path", "win.copy-current-path")
        self._tool_button(toolbar, "folder-new-symbolic", "New folder", "win.new-folder")
        self._tool_button(toolbar, "document-new-symbolic", "New file", "win.new-file")
        self.pathbar = PathBar()
        self.pathbar.on_navigate = self.navigate
        self.pathbar.on_crumb_menu = self._crumb_menu
        self.pathbar.on_drop = lambda paths, dest, drop, widget, x, y: self.handle_drop(paths, dest, drop, widget, x, y)
        self.pathbar.preferred_action = self.preferred_action
        self.pathbar.set_margin_start(6)
        self.pathbar.set_margin_end(6)
        toolbar.append(self.pathbar)
        self._tool_button(toolbar, "utilities-terminal-symbolic", "Open terminal here", "win.terminal")
        hidden = Gtk.ToggleButton()
        hidden.set_icon_name("view-reveal-symbolic")
        hidden.set_tooltip_text("Show hidden files")
        hidden.add_css_class("e3k-flat")
        hidden.set_action_name("win.show-hidden")
        toolbar.append(hidden)
        self._tool_button(toolbar, "window-new-symbolic", "New window", "win.new-window")
        self.search = FileSearch(self)
        toolbar.append(self.search.entry)
        root.append(toolbar)

        self.sidebar = Sidebar(self.settings)
        self.sidebar.on_pin = lambda paths: [self.sidebar.pin(p) for p in paths if os.path.isdir(p)]
        self.sidebar.on_navigate = self.navigate
        self.sidebar.on_middle_click = lambda path: self.app.new_window(path)
        self.sidebar.on_context_menu = self._sidebar_menu
        self.sidebar.on_drop = lambda paths, dest, drop, row, x, y: self.handle_drop(paths, dest, drop, row, x, y)
        self.sidebar.on_eject = self._eject
        self.sidebar.on_mount = self._mount_drive
        self.sidebar.on_open_share = self._open_share
        self.sidebar.preferred_action = self.preferred_action

        self.filelist = FileList()
        self.filelist.show_hidden = bool(self.settings.get("show_hidden"))
        sort = self.settings.get("sort", {})
        self.filelist.set_sort(sort.get("key", "name"), bool(sort.get("descending")))
        self.filelist.on_activate = self.activate_entry
        self.filelist.on_middle_click = self._middle_click_entry
        self.filelist.on_context_menu = self._entry_menu
        self.filelist.on_background_menu = self._background_menu
        self.filelist.on_rename = self._rename_entry
        self.filelist.on_drop = lambda paths, dest, drop, x, y: self.handle_drop(paths, dest, drop, self.filelist.view, x, y)
        self.filelist.on_drag_start = self._drag_start
        self.filelist.on_drag_end = self._drag_end
        self.filelist.on_toggle_pin = self._toggle_pin_entry
        self.filelist.describe = self._describe
        self.filelist.preferred_action = self.preferred_action
        self.filelist.connect("selection-changed", lambda *_: self._update_status())
        self.filelist.connect("sort-changed", self._sort_changed)

        self.viewer = TextViewer(self.hide_viewer, bool(self.settings.get("viewer_wrap", True)),
                                 lambda wrap: self.settings.set("viewer_wrap", wrap))
        self.viewer.on_open_external = ops.open_default
        self.viewer.set_visible(False)

        self.inner_paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        self.inner_paned.set_start_child(self.search.wrap(self.filelist))
        self.inner_paned.set_end_child(self.viewer)
        self.inner_paned.set_resize_start_child(True)
        self.inner_paned.set_resize_end_child(False)
        self.inner_paned.set_shrink_start_child(False)
        self.inner_paned.set_shrink_end_child(False)

        self.outer_paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, vexpand=True)
        self.outer_paned.set_start_child(self.sidebar)
        self.outer_paned.set_end_child(self.inner_paned)
        self.outer_paned.set_resize_start_child(False)
        self.outer_paned.set_shrink_start_child(False)
        self.outer_paned.set_shrink_end_child(False)
        self.outer_paned.set_position(int(self.settings.get("sidebar_width", 190)))
        root.append(self.outer_paned)

        status = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        status.add_css_class("e3k-statusbar")
        self.status_label = Gtk.Label(xalign=0, hexpand=True)
        self.status_label.add_css_class("dim")
        self.status_label.set_ellipsize(3)
        status.append(self.status_label)
        self.progress_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.progress_label = Gtk.Label()
        self.progress_label.add_css_class("dim")
        self.progress_bar = Gtk.ProgressBar(width_request=160, valign=Gtk.Align.CENTER)
        cancel = Gtk.Button.new_from_icon_name("process-stop-symbolic")
        cancel.add_css_class("e3k-flat")
        cancel.set_tooltip_text("Cancel")
        cancel.connect("clicked", lambda *_: self.transfer and self.transfer.cancel())
        self.progress_box.append(self.progress_label)
        self.progress_box.append(self.progress_bar)
        self.progress_box.append(cancel)
        self.progress_box.set_visible(False)
        status.append(self.progress_box)
        root.append(status)

    def _tool_button(self, box, icon, tooltip, action):
        button = Gtk.Button.new_from_icon_name(icon)
        button.add_css_class("e3k-flat")
        button.set_tooltip_text(tooltip)
        button.set_action_name(action)
        box.append(button)
        return button

    def _build_actions(self):
        def add(name, callback, param=None):
            action = Gio.SimpleAction.new(name, param)
            action.connect("activate", callback)
            self.add_action(action)
            return action

        add("back", lambda *_: self.go_back())
        add("forward", lambda *_: self.go_forward())
        add("up", lambda *_: self.go_up())
        add("new-window", lambda *_: self.app.new_window(self.path))
        add("terminal", lambda *_: ops.open_terminal(self.path))
        add("terminal-at", lambda a, p: ops.open_terminal(p.get_string()), GLib.VariantType("s"))
        add("open", lambda *_: self._open_selected())
        add("open-with", lambda *_: self._open_with())
        add("view", lambda *_: self._view_selected())
        add("cut", lambda *_: self._copy_selected(cut=True))
        add("copy", lambda *_: self._copy_selected(cut=False))
        add("paste", lambda *_: self.paste())
        add("paste-pointer", lambda *_: self.paste(as_pointer=True))
        add("describe", lambda *_: self._describe_selected())
        add("go-to-original", lambda *_: self._go_to_original())
        add("rename", lambda *_: self._start_rename())
        add("trash", lambda *_: self._trash_selected())
        add("pin", lambda *_: self._toggle_pin())
        add("copy-path", lambda *_: self._copy_path())
        add("copy-current-path", lambda *_: self._set_clipboard_text(self.path))
        add("copy-path-at", lambda a, p: self._set_clipboard_text(p.get_string()), GLib.VariantType("s"))
        add("new-folder", lambda *_: self._new_folder())
        add("new-file", lambda *_: self._new_file())
        add("refresh", lambda *_: self.reload())
        add("edit-path", lambda *_: self.pathbar.edit())
        add("open-in-new-window", lambda a, p: self.app.new_window(p.get_string()), GLib.VariantType("s"))
        add("empty-trash", lambda *_: self._empty_trash())
        add("pin-sidebar", lambda a, p: self.sidebar.pin(p.get_string()), GLib.VariantType("s"))
        add("unpin-sidebar", lambda a, p: self.sidebar.unpin(p.get_string()), GLib.VariantType("s"))
        add("select-all", lambda *_: self.filelist.selection.select_all())
        add("drop-as", lambda a, p: self._drop_as(p.get_string()), GLib.VariantType("s"))

        self.show_hidden_action = Gio.SimpleAction.new_stateful(
            "show-hidden", None, GLib.Variant.new_boolean(bool(self.settings.get("show_hidden")))
        )
        self.show_hidden_action.connect("change-state", self._toggle_hidden)
        self.add_action(self.show_hidden_action)

        self.sort_action = Gio.SimpleAction.new_stateful(
            "sort-by", GLib.VariantType("s"), GLib.Variant.new_string("name")
        )
        self.sort_action.connect("change-state", self._sort_by)
        self.add_action(self.sort_action)

    def _build_shortcuts(self):
        # Minimal: the user works with the mouse; these are just the basics.
        controller = Gtk.ShortcutController()
        controller.set_scope(Gtk.ShortcutScope.LOCAL)
        for trigger, action in (
            ("F5", "win.refresh"),
            ("<Control>l", "win.edit-path"),
            ("<Alt>Up", "win.up"),
            ("<Alt>Left", "win.back"),
            ("<Alt>Right", "win.forward"),
            ("F2", "win.rename"),
            ("Delete", "win.trash"),
            ("<Control>c", "win.copy"),
            ("<Control>x", "win.cut"),
            ("<Control>v", "win.paste"),
            ("<Control>a", "win.select-all"),
            ("<Control>h", "win.show-hidden"),
            ("<Control>n", "win.new-window"),
        ):
            controller.add_shortcut(Gtk.Shortcut.new(
                Gtk.ShortcutTrigger.parse_string(trigger), Gtk.NamedAction.new(action)
            ))
        self.add_controller(controller)

    # ----- navigation ---------------------------------------------------

    def navigate(self, path: str, record: bool = True):
        path = os.path.abspath(os.path.expanduser(path)) if path else os.path.expanduser("~")
        if os.path.isfile(path):
            self.navigate(os.path.dirname(path), record)
            self.filelist.select_paths([path])
            return
        try:
            entries = list_dir(path)
        except OSError as error:
            dialogs.error(self, "Cannot open folder", str(error))
            if not self.path:
                self.navigate(os.path.expanduser("~"), record=False)
            return
        if record and self.path and self.path != path:
            self.back_stack.append(self.path)
            self.forward_stack.clear()
        self.path = path
        self.search.hide_results()
        self._apply_entries(entries, keep_selection=False)
        self.pathbar.set_path(path)
        self.sidebar.set_current(path)
        self.set_title(f"{os.path.basename(path) or '/'} \u2014 Explorer 3000")
        self._watch(path)
        self._update_nav_buttons()
        if self.filelist.renaming_row is not None:
            self.filelist.renaming_row.cancel_rename()

    def reload(self, keep_selection=True):
        if not self.path:
            return
        try:
            entries = list_dir(self.path)
        except OSError as error:
            self.status_label.set_text(str(error))
            return
        self._apply_entries(entries, keep_selection)

    def _apply_entries(self, entries, keep_selection):
        pinned = self.pins.names(self.path)
        for entry in entries:
            if entry.name in pinned:
                entry.pinned = True
                entry.pin_order = pinned.index(entry.name)
        for entry in entries:
            if entry.is_dir:
                verified = self.app.sizer.verified(entry.path)
                if verified is not None:
                    entry.folder_size = verified
                else:
                    estimate = self.app.sizer.estimate(entry.path)
                    entry.folder_size = estimate if estimate is not None else -1
                    entry.size_estimated = estimate is not None
        for entry in entries:
            if not entry.is_dir and exeicon.is_exe(entry.name):
                known, icon = exeicon.cached(entry.path)
                if icon is not None:
                    entry.icon = icon
                elif not known:
                    exeicon.request(entry.path, lambda icon, e=entry: e.set_property("icon", icon))
        self.filelist.set_entries(self.path, entries, keep_selection)
        self._update_status()
        self._start_folder_sizes()

    # ----- folder sizes -------------------------------------------------

    def _start_folder_sizes(self):
        """When sorting by size, folders count their full contents.

        Estimates from earlier runs are shown (dimmed) and sorted on right
        away; verified counts replace them in place. The list is reordered
        at most once, after the counts settle, and only if the order changed.
        """
        self._size_cancel.set()
        self._size_cancel = threading.Event()
        self._sizes_pending = 0
        if self._resort_source:
            GLib.source_remove(self._resort_source)
            self._resort_source = 0
        cancel = self._size_cancel
        folder = self.path
        for entry in self.filelist.entries:
            if entry.is_dir and (entry.folder_size < 0 or entry.size_estimated):
                if entry.folder_size < 0:
                    entry.folder_size = -2
                self._sizes_pending += 1
                self.app.sizer.request(
                    entry.path, cancel,
                    lambda path, size, e=entry, c=cancel, f=folder: self._folder_size_ready(e, size, c, f),
                )
        self.filelist.refresh_rows()
        self._update_status()

    def _folder_size_ready(self, entry, size, cancel, folder):
        if cancel.is_set() or folder != self.path:
            return
        entry.folder_size = size if size >= 0 else -1
        entry.size_estimated = False
        self._sizes_pending = max(0, self._sizes_pending - 1)
        self.filelist.update_size(entry.path)
        self._update_status()
        self._schedule_resort(settled=self._sizes_pending == 0)

    def _schedule_resort(self, settled: bool):
        if self._resort_source:
            GLib.source_remove(self._resort_source)
        # A short quiet period groups a burst of results into one reorder.
        self._resort_source = GLib.timeout_add(150 if settled else 1500, self._resort_if_needed)

    def _resort_if_needed(self):
        self._resort_source = 0
        if self.filelist.sort_key == "size" and not self.filelist.order_is_current():
            self.filelist.refresh_rows()
        return False

    def go_back(self):
        if self.back_stack:
            self.forward_stack.append(self.path)
            self.navigate(self.back_stack.pop(), record=False)

    def go_forward(self):
        if self.forward_stack:
            self.back_stack.append(self.path)
            self.navigate(self.forward_stack.pop(), record=False)

    def go_up(self):
        if self.path and self.path != "/":
            child = self.path
            self.navigate(os.path.dirname(self.path))
            self.filelist.select_paths([child])

    def _update_nav_buttons(self):
        self.lookup_action("back").set_enabled(bool(self.back_stack))
        self.lookup_action("forward").set_enabled(bool(self.forward_stack))
        self.lookup_action("up").set_enabled(self.path != "/")

    def _mouse_button(self, gesture, n_press, x, y):
        button = gesture.get_current_button()
        if button == 8:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self.go_back()
        elif button == 9:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self.go_forward()

    def _watch(self, path):
        if self._monitor is not None:
            self._monitor.cancel()
        try:
            self._monitor = Gio.File.new_for_path(path).monitor_directory(Gio.FileMonitorFlags.NONE, None)
            self._monitor.connect("changed", self._folder_changed)
        except GLib.Error:
            self._monitor = None

    def _folder_changed(self, monitor, file, other, event):
        if event in (Gio.FileMonitorEvent.CHANGES_DONE_HINT, Gio.FileMonitorEvent.DELETED,
                     Gio.FileMonitorEvent.CREATED, Gio.FileMonitorEvent.MOVED_IN, Gio.FileMonitorEvent.MOVED_OUT):
            changed = file.get_path() if file is not None else None
            self.app.sizer.forget(changed or self.path)
        if self._refresh_source:
            GLib.source_remove(self._refresh_source)
        self._refresh_source = GLib.timeout_add(250, self._delayed_refresh)

    def _delayed_refresh(self):
        self._refresh_source = 0
        if self.filelist.renaming_row is None:
            self.reload()
        return False

    # ----- status -------------------------------------------------------

    def _update_status(self):
        selected = self.filelist.selected_entries()
        total = self.filelist.store.get_n_items()
        hidden = sum(1 for e in self.filelist.entries if e.is_hidden)
        if selected:
            size = sum(e.size if not e.is_dir else max(e.folder_size, 0) for e in selected)
            folders = sum(1 for e in selected if e.is_dir)
            text = f"{len(selected)} selected"
            if folders and folders != len(selected):
                text += f" ({folders} folders)"
            if size:
                text += f" \u00b7 {human_size(size)}"
        else:
            text = f"{total} items"
            if hidden and not self.filelist.show_hidden:
                text += f" \u00b7 {hidden} hidden"
        if len(selected) == 1:
            if selected[0].is_symlink and selected[0].target:
                text += f" \u00b7 \u2192 {selected[0].target}"
            if selected[0].description:
                text += f" \u00b7 {selected[0].description}"
        if self.path and mounts_mod.is_read_only(self.path):
            text += " \u00b7 read-only drive"
        self.status_label.set_text(text)

    def _describe(self, entry):
        lines = [entry.name]
        if entry.description:
            lines.append(entry.description)
        if entry.is_symlink:
            lines.append("Pointer to the original (missing)" if entry.dangling else "Pointer to the original")
        if entry.is_dir:
            lines.append("Folder")
        else:
            kind = Gio.content_type_get_description(entry.content_type) if entry.content_type else "File"
            lines.append(f"{kind} \u00b7 {human_size(entry.size)}")
            if entry.content_type.startswith("image/"):
                dims = self._image_dimensions(entry.path)
                if dims:
                    lines[-1] += f" \u00b7 {dims[0]} \u00d7 {dims[1]}"
        if entry.mtime:
            lines.append("Modified " + GLib.DateTime.new_from_unix_local(entry.mtime).format("%d %b %Y %H:%M"))
        if entry.is_symlink:
            lines.append("\u2192 " + (entry.target or "?"))
        return "\n".join(lines)

    @staticmethod
    def _image_dimensions(path):
        try:
            gi.require_version("GdkPixbuf", "2.0")
            from gi.repository import GdkPixbuf
            _fmt, width, height = GdkPixbuf.Pixbuf.get_file_info(path)
            return (width, height) if width > 0 else None
        except Exception:
            return None

    # ----- opening things -----------------------------------------------

    def activate_entry(self, entry):
        if entry.is_symlink:
            if entry.dangling:
                dialogs.error(self, "Original is missing", f"This pointer leads to\n{entry.target or entry.path}\nwhich no longer exists.")
                return
            if entry.is_dir:
                self.navigate(entry.target)
            else:
                self.open_file(entry.target)
            return
        if entry.is_dir:
            self.navigate(entry.path)
        else:
            self.open_file(entry.path)

    def _go_to_original(self):
        entries = self.filelist.selected_entries()
        if len(entries) != 1 or not entries[0].is_symlink or not entries[0].target:
            return
        target = entries[0].target
        self.navigate(os.path.dirname(target))
        self.filelist.select_paths([target])

    def _describe_selected(self):
        entries = self.filelist.selected_entries()
        if len(entries) != 1:
            return
        entry = entries[0]

        def apply(text):
            try:
                descriptions.set_description(entry.path, text)
            except OSError as error:
                dialogs.error(self, "Cannot save description", str(error))
                return
            self.app.refresh_all([self.path])
        dialogs.ask_description(self, entry.name, entry.description, apply)

    def open_file(self, path):
        """Text goes to ChatDesk (built-in viewer if the shell won't take it);
        everything else to the default application."""
        if ops.is_runnable_script(path):
            ops.run_script(path)
        elif is_text_file(path):
            if not ops.open_in_chatdesk(path):
                self.show_viewer(path)
        else:
            ops.open_default(path)

    def _middle_click_entry(self, entry):
        if entry.is_dir:
            self.app.new_window(entry.path)
        else:
            self.activate_entry(entry)

    def _open_selected(self):
        for entry in self.filelist.selected_entries():
            if entry.is_dir:
                self.navigate(entry.path)
                return
            self.open_file(entry.path)

    def _view_selected(self):
        for entry in self.filelist.selected_entries():
            if not entry.is_dir:
                self.show_viewer(entry.path)
                return

    def _open_with(self):
        entries = self.filelist.selected_entries()
        if not entries:
            return
        gfile = Gio.File.new_for_path(entries[0].path)
        chooser = Gtk.AppChooserDialog.new(self, Gtk.DialogFlags.MODAL, gfile)
        chooser.add_css_class("e3k")

        def response(dialog, code):
            if code == Gtk.ResponseType.OK:
                app_info = dialog.get_app_info()
                if app_info is not None:
                    try:
                        app_info.launch([Gio.File.new_for_path(e.path) for e in entries], None)
                    except GLib.Error as error:
                        dialogs.error(self, "Could not launch", error.message)
            dialog.destroy()
        chooser.connect("response", response)
        chooser.present()

    def show_viewer(self, path):
        error = self.viewer.load(path)
        if error:
            dialogs.error(self, "Cannot read file", error)
            return
        if not self.viewer.get_visible():
            self.viewer.set_visible(True)
            width = int(self.settings.get("viewer_width", 480))
            GLib.idle_add(lambda: self.inner_paned.set_position(max(200, self.inner_paned.get_width() - width)) and False)

    def hide_viewer(self):
        if self.viewer.get_visible():
            self.settings.set("viewer_width", max(200, self.inner_paned.get_width() - self.inner_paned.get_position()))
        self.viewer.set_visible(False)

    # ----- menus --------------------------------------------------------

    def _show_menu(self, model, parent, x, y):
        if self._menu_popover is not None:
            self._menu_popover.unparent()
        popover = Gtk.PopoverMenu.new_from_model(model)
        popover.add_css_class("e3k-menu")
        popover.set_has_arrow(False)
        popover.set_parent(parent)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        popover.set_pointing_to(rect)
        below = parent.get_height() - y
        popover.set_position(Gtk.PositionType.TOP if below < 340 and y > below else Gtk.PositionType.BOTTOM)
        popover.set_halign(Gtk.Align.START)
        popover.connect("closed", lambda p: GLib.idle_add(self._drop_menu, p))
        self._menu_popover = popover
        popover.popup()

    def _drop_menu(self, popover):
        if popover.get_parent() is not None:
            popover.unparent()
        if self._menu_popover is popover:
            self._menu_popover = None
        return False

    def _entry_menu(self, x, y):
        entries = self.filelist.selected_entries()
        if not entries:
            return
        single = len(entries) == 1
        entry = entries[0]
        paths = [e.path for e in entries]
        pinned_all = all(e.pinned for e in entries)
        menu = ContextMenu().icons([
            ("edit-copy-symbolic", "Copy path" if single else "Copy paths",
             lambda: self._set_clipboard_text("\n".join(paths)), None),
            ("starred-symbolic" if pinned_all else "non-starred-symbolic",
             "Unpin" if pinned_all else "Pin to top of this folder", self._toggle_pin, "pin"),
            ("user-trash-symbolic", "Move to Trash", lambda: self.trash_paths(paths), "trash"),
        ])
        if single and entry.is_symlink:
            menu.item("Open", lambda: self.activate_entry(entry))
            menu.item("Go to original", self._go_to_original)
        elif single and entry.is_dir:
            menu.item("Open", lambda: self.navigate(entry.path))
            menu.item("Open in new window", lambda: self.app.new_window(entry.path))
            menu.item("Open terminal here", lambda: ops.open_terminal(entry.path))
        else:
            menu.item("Open", self._open_selected)
            if single and ops.is_runnable_script(entry.path):
                menu.item("Edit", lambda: ops.open_in_chatdesk(entry.path) or self.show_viewer(entry.path))
            if single and is_text_file(entry.path):
                menu.item("View", self._view_selected)
            menu.item("Open with\u2026", self._open_with)
        if all(ops.is_archive(p) for p in paths):
            menu.item("Extract", lambda: self.extract(paths))
        if ops.phone_bridge_available():
            menu.item("Send to iPhone", lambda: ops.send_to_phone(paths))
        menu.separator()
        menu.item("Cut", lambda: self._copy_selected(cut=True))
        menu.item("Copy", lambda: self._copy_selected(cut=False))
        if single and entry.is_dir:
            menu.item("Paste into folder", self.paste)
        if single:
            menu.separator()
            menu.item("Rename", self._start_rename)
            menu.item("Describe\u2026" if not entry.description else "Edit description\u2026", self._describe_selected)
        menu.popup_at(self.filelist.view, x, y)

    def _background_menu(self, x, y):
        menu = ContextMenu()
        menu.item("New folder", self._new_folder)
        menu.item("New file", self._new_file)
        menu.separator()
        menu.item("Paste", self.paste)
        menu.item("Paste as pointer", lambda: self.paste(as_pointer=True))
        menu.item("Select all", self.filelist.selection.select_all)
        menu.separator()
        menu.item("Open terminal here", lambda: ops.open_terminal(self.path))
        menu.item("Refresh", self.reload)
        menu.popup_at(self.filelist.view, x, y)

    def _crumb_menu(self, path, widget, x, y):
        menu = ContextMenu()
        menu.item("Open in new window", lambda: self.app.new_window(path))
        menu.item("Open terminal here", lambda: ops.open_terminal(path))
        menu.item("Copy path", lambda: self._set_clipboard_text(path))
        menu.popup_at(widget, x, y)

    def _sidebar_menu(self, row, x, y):
        menu = ContextMenu()
        if row.info.get("share"):
            menu.item("Open", lambda: self._open_share(row.info))
            menu.item("Open in new window", lambda: self._open_share(row.info, new_window=True))
            menu.separator()
            menu.item("Unpin from sidebar", lambda: self.sidebar.unpin(row.info["key"]))
            menu.popup_at(row, x, y)
            return
        if row.info.get("unmounted"):
            suffix = "" if row.info.get("removable") else " (read-only)"
            menu.item("Open" + suffix, lambda: self._mount_drive(row.info))
            menu.item("Open in new window" + suffix, lambda: self._mount_drive(row.info, new_window=True))
            menu.popup_at(row, x, y)
            return
        menu.item("Open in new window", lambda: self.app.new_window(row.path))
        menu.item("Open terminal here", lambda: ops.open_terminal(row.path))
        menu.item("Copy path", lambda: self._set_clipboard_text(row.path))
        menu.separator()
        if row.info.get("trash"):
            menu.item("Empty trash", self._empty_trash)
        if "key" in row.info:
            menu.item("Unpin from sidebar", lambda: self.sidebar.unpin(row.info["key"]))
        else:
            menu.item("Pin to sidebar", lambda: self.sidebar.pin(row.path))
        menu.popup_at(row, x, y)

    def _toggle_hidden(self, action, value):
        action.set_state(value)
        self.filelist.set_show_hidden(value.get_boolean())
        self.settings.set("show_hidden", value.get_boolean())
        self._update_status()

    def _sort_by(self, action, value):
        action.set_state(value)
        key = value.get_string()
        self.filelist.set_sort(key, key not in ("name", "type"))
        self._sort_changed(self.filelist)

    def _sort_changed(self, filelist):
        self.settings.set("sort", {"key": filelist.sort_key, "descending": filelist.sort_desc})
        self._start_folder_sizes()

    # ----- clipboard ----------------------------------------------------

    def _copy_selected(self, cut: bool):
        paths = self.filelist.selected_paths()
        if not paths:
            return
        self.app.clipboard_paths = paths
        self.app.clipboard_cut = cut
        self.app.mark_cut(set(paths) if cut else set())
        uris = "".join("file://" + urllib.parse.quote(p) + "\r\n" for p in paths)
        gnome = ("cut" if cut else "copy") + "\n" + "\n".join("file://" + urllib.parse.quote(p) for p in paths)
        provider = Gdk.ContentProvider.new_union([
            Gdk.ContentProvider.new_for_bytes("x-special/gnome-copied-files", GLib.Bytes.new(gnome.encode())),
            Gdk.ContentProvider.new_for_bytes("text/uri-list", GLib.Bytes.new(uris.encode())),
            Gdk.ContentProvider.new_for_bytes("text/plain;charset=utf-8", GLib.Bytes.new("\n".join(paths).encode())),
        ])
        self.get_clipboard().set_content(provider)
        self.status_label.set_text(f"{'Cut' if cut else 'Copied'} {len(paths)} item{'s' if len(paths) != 1 else ''}")

    def paste(self, as_pointer=False):
        dest = self.path
        selected = self.filelist.selected_entries()
        if len(selected) == 1 and selected[0].is_dir:
            dest = selected[0].path
        if self.app.clipboard_paths:
            paths = list(self.app.clipboard_paths)
            move = self.app.clipboard_cut
            if as_pointer:
                self.make_pointers(paths, dest)
                return
            if move:
                self.app.clipboard_paths = []
                self.app.clipboard_cut = False
                self.app.mark_cut(set())
            self.start_transfer(paths, dest, move)
            return
        clipboard = self.get_clipboard()

        def got(clip, result):
            try:
                value = clip.read_value_finish(result)
            except GLib.Error:
                self.status_label.set_text("Nothing to paste")
                return
            paths = [f.get_path() for f in value.get_files() if f.get_path()]
            if paths and as_pointer:
                self.make_pointers(paths, dest)
            elif paths:
                self.start_transfer(paths, dest, move=False)
        clipboard.read_value_async(Gdk.FileList, GLib.PRIORITY_DEFAULT, None, got)

    def make_pointers(self, paths, dest):
        """Creates a pointer (symbolic link) to each path inside dest."""
        errors, created = [], []
        for path in paths:
            name = ops.unique_name(dest, os.path.basename(path))
            try:
                os.symlink(path, os.path.join(dest, name))
                created.append(os.path.join(dest, name))
            except OSError as error:
                errors.append(f"{name}: {error.strerror}")
        if errors:
            dialogs.error(self, "Could not create pointer", "\n".join(errors))
        self.app.refresh_all([dest])
        if created and dest == self.path:
            self.filelist.select_paths(created, wait_for_missing=True)
        if created and not errors:
            self.status_label.set_text(f"Created {len(created)} pointer{'s' if len(created) != 1 else ''}")

    def _copy_path(self):
        paths = self.filelist.selected_paths()
        if paths:
            self._set_clipboard_text("\n".join(paths))

    def _set_clipboard_text(self, text):
        self.get_clipboard().set(text)
        self.status_label.set_text("Path copied")

    # ----- simple operations --------------------------------------------

    def _start_rename(self):
        entries = self.filelist.selected_entries()
        if len(entries) == 1:
            self.filelist.start_rename(entries[0].path)

    def _rename_entry(self, entry, new_name):
        try:
            target = ops.rename(entry.path, new_name)
        except OSError as error:
            dialogs.error(self, "Cannot rename", str(error))
            return
        if entry.pinned:
            self.pins.rename(self.path, entry.name, new_name)
        descriptions.moved(entry.path, target)
        self.reload()
        self.filelist.select_paths([target])

    def _new_folder(self):
        def create(name):
            try:
                target = ops.make_dir(self.path, name)
            except OSError as error:
                dialogs.error(self, "Cannot create folder", str(error))
                return
            self.reload()
            self.filelist.select_paths([target])
        dialogs.ask_name(self, "New folder", None, "New folder", create)

    def _new_file(self):
        def create(name):
            try:
                target = ops.make_file(self.path, name)
            except OSError as error:
                dialogs.error(self, "Cannot create file", str(error))
                return
            self.reload()
            self.filelist.select_paths([target])
        dialogs.ask_name(self, "New file", None, "New file.txt", create)

    def _trash_selected(self):
        self.trash_paths(self.filelist.selected_paths())

    def _trash_entry(self, entry):
        selected = self.filelist.selected_paths()
        if entry.path in selected and len(selected) > 1:
            self.trash_paths(selected)
        else:
            self.trash_paths([entry.path])

    def trash_paths(self, paths):
        if not paths:
            return
        if len(paths) == 1:
            body = f"\u201c{os.path.basename(paths[0])}\u201d will be moved to the trash."
        else:
            body = f"{len(paths)} items will be moved to the trash."

        def finish():
            for path in paths:
                if not os.path.lexists(path):
                    descriptions.forget(path)
                if os.path.dirname(path) == self.path and not os.path.lexists(path):
                    self.pins.unpin(self.path, os.path.basename(path))
            self.app.refresh_all()

        def go(ok):
            if not ok:
                return
            try:
                unsupported = ops.trash(paths)
            except OSError as error:
                dialogs.error(self, "Cannot delete", str(error))
                finish()
                return
            if unsupported:
                names = ", ".join(os.path.basename(p) for p in unsupported[:5])
                if len(unsupported) > 5:
                    names += f" and {len(unsupported) - 5} more"
                dialogs.confirm(
                    self, "No trash here",
                    f"This location has no trash, so {names} cannot be recovered afterwards. Delete permanently?",
                    "Delete Permanently", lambda ok2: ok2 and self._delete_permanently(unsupported, finish),
                    destructive=True,
                )
                return
            finish()
        dialogs.confirm(self, "Move to trash?", body, "Move to Trash", go, destructive=True)

    def _delete_permanently(self, paths, finish):
        try:
            ops.delete_permanently(paths)
        except OSError as error:
            dialogs.error(self, "Cannot delete", str(error))
        finish()

    def _toggle_pin_entry(self, entry):
        self.pins.toggle(self.path, entry.name)
        self.reload()

    def _toggle_pin(self):
        entries = self.filelist.selected_entries()
        if not entries:
            return
        unpin = all(e.pinned for e in entries)
        for entry in entries:
            if unpin:
                self.pins.unpin(self.path, entry.name)
            else:
                self.pins.pin(self.path, entry.name)
        self.reload()

    def _empty_trash(self):
        def go(ok):
            if ok:
                subprocess.run(["gio", "trash", "--empty"], capture_output=True)
                self.reload(keep_selection=False)
        dialogs.confirm(self, "Empty trash?", "Everything in the trash will be permanently deleted.",
                        "Empty Trash", go, destructive=True)

    def _mount_drive(self, info, new_window=False):
        """Mounts a drive (removable: read-write, internal: read-only), then opens it."""
        self.status_label.set_text(f"Opening {info['name']}\u2026")

        def done(path, error, note=None):
            if error:
                self.status_label.set_text("")
                dialogs.error(self, f"Cannot open {info['name']}", error)
                return
            self.sidebar.rebuild_devices()
            target = self.app.new_window(path) if new_window else self
            if not new_window:
                self.navigate(path)
            if note:
                dialogs.error(target, f"{info['name']} opened read-only", note)
        mounts_mod.mount_drive(info["device"], done, read_only=not info.get("removable"))

    def _open_share(self, info, new_window=False):
        """Opens the local copy of the shared folder on the family PC and
        asks the background sync to run now (it never waits for that PC)."""

        def done(path, error, tries=0):
            if error:
                self.status_label.set_text("")
                dialogs.error(self, f"Cannot open {info['name']}", error)
                return GLib.SOURCE_REMOVE
            # A connection that was just renewed (the other PC was restarted)
            # is not known to this window for a moment; give it a few
            # short retries before calling it a failure.
            try:
                list_dir(path)
            except OSError:
                if tries < 10:
                    GLib.timeout_add(300, done, path, error, tries + 1)
                    return GLib.SOURCE_REMOVE
            self.status_label.set_text("")
            self.sidebar.rebuild_pins()
            if new_window:
                self.app.new_window(path)
            else:
                self.navigate(path)
            return GLib.SOURCE_REMOVE

        def work():
            path, error = share_mod.connect()
            GLib.idle_add(done, path, error)

        threading.Thread(target=work, daemon=True).start()

    def _eject(self, info):
        verb = "unmounted" if info.get("device") else "ejected"

        def done(error):
            if error:
                dialogs.error(self, "Cannot eject", error)
            else:
                self.status_label.set_text(f"{info['name']} {verb}")
                if self.path.startswith(info["path"]):
                    self.navigate(os.path.expanduser("~"))
        mounts_mod.eject(info["mount"], done)

    # ----- drag and drop ------------------------------------------------

    def _drag_start(self, paths, button):
        self.drag_button = button
        self.dragging_paths = paths
        self.app.dragging_paths = paths
        self.app.drag_button = button

    def _drag_end(self):
        self.dragging_paths = []

    def preferred_action(self, target, dest):
        drop = target.get_current_drop()
        if drop is None:
            return Gdk.DragAction.COPY
        actions = drop.get_actions()
        if actions in ACTION_NAMES:
            return actions
        if drop.get_drag() is not None:
            return Gdk.DragAction.MOVE if actions & Gdk.DragAction.MOVE else Gdk.DragAction.COPY
        return Gdk.DragAction.COPY if actions & Gdk.DragAction.COPY else Gdk.DragAction.MOVE

    def handle_drop(self, paths, dest, drop, parent, x, y):
        if isinstance(parent, Gtk.ListBoxRow) and getattr(parent, "info", {}).get("trash"):
            self.trash_paths(paths)
            return
        if not os.path.isdir(dest):
            return
        local = drop is not None and drop.get_drag() is not None
        if local and self.app.drag_button == 3:
            menu = ContextMenu()
            for label, action in (("Move here", "move"), ("Copy here", "copy"), ("Pointer here", "link")):
                menu.item(label, lambda a=action: self._perform_drop(paths, dest, a))
            menu.separator()
            menu.item("Cancel", lambda: None)
            menu.popup_at(parent, x, y)
            return
        actions = drop.get_actions() if drop is not None else Gdk.DragAction.COPY
        if actions in ACTION_NAMES:
            action = ACTION_NAMES[actions]
        elif local:
            action = "move"
        else:
            action = "copy"
        self._perform_drop(paths, dest, action)

    def _drop_as(self, action):
        pending = getattr(self, "_pending_drop", None)
        self._pending_drop = None
        if pending and action != "cancel":
            self._perform_drop(pending[0], pending[1], action)

    def _perform_drop(self, paths, dest, action):
        if action == "link":
            self.make_pointers(paths, dest)
            return
        if action == "move" and all(os.path.dirname(p) == dest for p in paths):
            return
        self.start_transfer(paths, dest, move=(action == "move"))

    # ----- transfers ----------------------------------------------------

    def start_transfer(self, paths, dest, move):
        if self.transfer is not None:
            dialogs.error(self, "Busy", "Wait for the current operation to finish.")
            return
        self.transfer = ops.Transfer(
            paths, dest, move, self._progress, self._collision, self._finished
        )
        self.progress_label.set_text("Moving\u2026" if move else "Copying\u2026")
        self.progress_bar.set_fraction(0)
        self.progress_box.set_visible(True)
        self._transfer_move = move
        self._transfer_verb = "Moving" if move else "Copying"
        self._transfer_dest = dest
        self._transfer_sources = list(paths)
        self.transfer.start()

    def extract(self, archives):
        if self.transfer is not None:
            dialogs.error(self, "Busy", "Wait for the current operation to finish.")
            return
        self.transfer = ops.Extract(
            archives, self._progress, self._extract_finished, self._extract_password)
        self._transfer_verb = "Extracting"
        self.progress_label.set_text("Extracting\u2026")
        self.progress_bar.set_fraction(0)
        self.progress_box.set_visible(True)
        self._transfer_dest = os.path.dirname(archives[0])
        self._transfer_sources = []
        self.transfer.start()

    def _extract_password(self, archive_name, wrong, prompt):
        dialogs.ask_password(self, archive_name, wrong, lambda password: prompt.answer(password))

    def _extract_finished(self, errors, cancelled, created):
        self.transfer = None
        self.progress_box.set_visible(False)
        self.app.refresh_all([self._transfer_dest])
        if created and self.path == self._transfer_dest:
            self.reload()
            self.filelist.select_paths(created)
        if errors:
            dialogs.error(self, "Some archives could not be extracted", "\n".join(errors[:12]))
        elif cancelled:
            self.status_label.set_text("Cancelled")
        else:
            self._update_status()

    def _progress(self, done_bytes, total_bytes, current, done_files, total_files):
        verb = self._transfer_verb
        if total_bytes:
            self.progress_bar.set_fraction(min(1.0, done_bytes / total_bytes))
        elif total_files:
            self.progress_bar.set_fraction(min(1.0, done_files / total_files))
        self.progress_label.set_text(f"{verb} {done_files}/{total_files}" + (f" \u00b7 {current}" if current else ""))

    def _collision(self, name, is_dir, prompt):
        def answer(choice, apply_all):
            if choice == "cancel":
                self.transfer and self.transfer.cancel()
                prompt.answer("skip")
            else:
                prompt.answer(choice, apply_all)
        dialogs.collision(self, name, is_dir, answer)

    def _finished(self, errors, cancelled):
        self.transfer = None
        self.progress_box.set_visible(False)
        for source in self._transfer_sources:
            target = os.path.join(self._transfer_dest, os.path.basename(source))
            if not os.path.lexists(target):
                continue
            if self._transfer_move and not os.path.lexists(source):
                descriptions.moved(source, target)
            elif not self._transfer_move:
                descriptions.copied(source, target)
        self.app.refresh_all([self._transfer_dest] + self._transfer_sources)
        if errors:
            dialogs.error(self, "Some items could not be transferred", "\n".join(errors[:12]))
        elif cancelled:
            self.status_label.set_text("Cancelled")
        else:
            self._update_status()

    # ----- shutdown -----------------------------------------------------

    def _closing(self, *_):
        self._size_cancel.set()
        self.search.cancel()
        if self._resort_source:
            GLib.source_remove(self._resort_source)
            self._resort_source = 0
        self.settings.data["window"] = {"width": self.get_width(), "height": self.get_height()}
        self.settings.data["sidebar_width"] = self.outer_paned.get_position()
        self.settings.save()
        if self._monitor is not None:
            self._monitor.cancel()
        return False
