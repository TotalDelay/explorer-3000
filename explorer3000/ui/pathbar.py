"""Breadcrumb path bar that turns into an editable entry when clicked."""
import os

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gtk

from .filelist import paths_from_file_list


class PathBar(Gtk.Stack):
    def __init__(self):
        super().__init__()
        self.set_hhomogeneous(False)
        self.set_vhomogeneous(False)
        self.path = ""
        self.on_navigate = lambda path: None
        self.on_crumb_menu = lambda path, widget, x, y: None
        self.on_drop = lambda paths, dest, drop, widget, x, y: None
        self.preferred_action = lambda target, dest: Gdk.DragAction.COPY

        self.crumbs = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0, hexpand=True)
        self.crumbs.add_css_class("e3k-crumbs")
        crumbs_scroller = Gtk.ScrolledWindow(hexpand=True)
        crumbs_scroller.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.NEVER)
        crumbs_scroller.set_child(self.crumbs)
        self.crumbs_scroller = crumbs_scroller
        click = Gtk.GestureClick(button=1)
        click.connect("released", self._background_clicked)
        crumbs_scroller.add_controller(click)
        self.add_named(crumbs_scroller, "crumbs")

        self.entry = Gtk.Entry(hexpand=True)
        self.entry.add_css_class("e3k-pathentry")
        self.entry.connect("activate", self._entry_activate)
        self.entry.connect("notify::has-focus", self._entry_focus)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._entry_key)
        self.entry.add_controller(keys)
        self.add_named(self.entry, "entry")
        self.set_visible_child_name("crumbs")

    def set_path(self, path: str):
        self.path = path
        while (child := self.crumbs.get_first_child()) is not None:
            self.crumbs.remove(child)
        home = os.path.expanduser("~")
        parts = []
        if path == home or path.startswith(home + "/"):
            parts.append(("Home", home))
            rest = path[len(home):].strip("/")
        else:
            parts.append(("/", "/"))
            rest = path.strip("/")
        accum = parts[0][1]
        if rest:
            for piece in rest.split("/"):
                accum = os.path.join(accum, piece)
                parts.append((piece, accum))
        for index, (label, full) in enumerate(parts):
            if index:
                sep = Gtk.Label(label="\u203a")
                sep.add_css_class("sep")
                self.crumbs.append(sep)
            button = Gtk.Button(label=label)
            button.add_css_class("e3k-flat")
            button.add_css_class("crumb")
            if full == path:
                button.add_css_class("current")
            button.connect("clicked", lambda _b, target=full: self.on_navigate(target))
            right = Gtk.GestureClick(button=3)
            right.connect("released", lambda g, n, x, y, target=full, widget=button: self._crumb_menu(g, target, widget, x, y))
            button.add_controller(right)
            drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY | Gdk.DragAction.MOVE | Gdk.DragAction.LINK)
            drop.set_preload(True)
            drop.connect("enter", lambda target, x, y, dest=full, w=button: self._drop_enter(target, dest, w))
            drop.connect("motion", lambda target, x, y, dest=full: self.preferred_action(target, dest))
            drop.connect("leave", lambda target, w=button: w.remove_css_class("drop-hover"))
            drop.connect("drop", lambda target, value, x, y, dest=full, w=button: self._drop(target, value, dest, w, x, y))
            button.add_controller(drop)
            self.crumbs.append(button)
        self.set_visible_child_name("crumbs")
        adjustment = self.crumbs_scroller.get_hadjustment()
        adjustment.set_value(adjustment.get_upper())

    def _crumb_menu(self, gesture, target, widget, x, y):
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.on_crumb_menu(target, widget, x, y)

    def _drop_enter(self, target, dest, widget):
        widget.add_css_class("drop-hover")
        return self.preferred_action(target, dest)

    def _drop(self, target, value, dest, widget, x, y):
        widget.remove_css_class("drop-hover")
        paths = paths_from_file_list(value)
        if not paths:
            return False
        self.on_drop(paths, dest, target.get_current_drop(), widget, x, y)
        return True

    def _background_clicked(self, gesture, n_press, x, y):
        # Only the empty area right of the last crumb switches to editing.
        picked = self.crumbs_scroller.pick(x, y, Gtk.PickFlags.DEFAULT)
        widget = picked
        while widget is not None and widget is not self.crumbs_scroller:
            if isinstance(widget, Gtk.Button):
                return
            widget = widget.get_parent()
        self.edit()

    def edit(self):
        self.entry.set_text(self.path)
        self.set_visible_child_name("entry")
        self.entry.grab_focus()
        self.entry.set_position(-1)

    def _entry_activate(self, entry):
        text = os.path.expanduser(entry.get_text().strip()) or "/"
        self.set_visible_child_name("crumbs")
        self.on_navigate(text)

    def _entry_key(self, _controller, keyval, _keycode, _state):
        if keyval == Gdk.KEY_Escape:
            self.set_visible_child_name("crumbs")
            return True
        return False

    def _entry_focus(self, entry, _pspec):
        if not entry.has_focus():
            self.set_visible_child_name("crumbs")
