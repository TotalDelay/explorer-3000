"""Compact context menu: an optional row of icon buttons, then text items.

Built on a plain Gtk.Popover so the content is never wrapped in a scroller;
it opens upward when there is more room above the pointer than below.
"""
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gtk


class ContextMenu(Gtk.Popover):
    def __init__(self):
        super().__init__()
        self.add_css_class("e3k-ctx")
        self.set_has_arrow(False)
        self.set_autohide(True)
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        self.set_child(self.box)
        self.connect("closed", lambda p: p.unparent())

    def icons(self, buttons):
        """buttons: [(icon_name, tooltip, callback, css_class_or_None), ...]"""
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2, homogeneous=True)
        row.add_css_class("icons")
        for icon, tooltip, callback, css in buttons:
            button = Gtk.Button.new_from_icon_name(icon)
            button.add_css_class("e3k-flat")
            if css:
                button.add_css_class(css)
            button.set_tooltip_text(tooltip)
            button.connect("clicked", self._run, callback)
            row.append(button)
        self.box.append(row)
        return self

    def item(self, label, callback, enabled=True):
        button = Gtk.Button()
        button.add_css_class("e3k-flat")
        button.add_css_class("item")
        button.set_child(Gtk.Label(label=label, xalign=0))
        button.set_sensitive(enabled)
        button.connect("clicked", self._run, callback)
        self.box.append(button)
        return self

    def separator(self):
        self.box.append(Gtk.Separator())
        return self

    def _run(self, _button, callback):
        self.popdown()
        callback()

    def popup_at(self, parent, x, y):
        self.set_parent(parent)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        self.set_pointing_to(rect)
        below = parent.get_height() - y
        self.set_position(Gtk.PositionType.TOP if y > below else Gtk.PositionType.BOTTOM)
        self.set_halign(Gtk.Align.START)
        self.popup()
