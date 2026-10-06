"""Built-in text viewer pane. Read-only for now; grows into the editor later."""
import os

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from ..fs.listing import human_size
from ..fs.textprobe import read_text


class TextViewer(Gtk.Box):
    def __init__(self, on_close, wrap: bool, on_wrap_changed):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("e3k-viewer")
        self.path = ""
        self.on_wrap_changed = on_wrap_changed

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        bar.add_css_class("e3k-toolbar")
        self.title = Gtk.Label(xalign=0, hexpand=True)
        self.title.add_css_class("viewer-title")
        self.title.set_ellipsize(3)
        bar.append(self.title)
        self.info = Gtk.Label()
        self.info.add_css_class("dim")
        bar.append(self.info)
        self.wrap_button = Gtk.ToggleButton()
        self.wrap_button.set_icon_name("format-justify-fill-symbolic")
        self.wrap_button.set_tooltip_text("Wrap long lines")
        self.wrap_button.add_css_class("e3k-flat")
        self.wrap_button.set_active(wrap)
        self.wrap_button.connect("toggled", self._wrap_toggled)
        bar.append(self.wrap_button)
        open_button = Gtk.Button.new_from_icon_name("document-edit-symbolic")
        open_button.set_tooltip_text("Open in default application")
        open_button.add_css_class("e3k-flat")
        open_button.connect("clicked", lambda *_: self.on_open_external(self.path))
        bar.append(open_button)
        close = Gtk.Button.new_from_icon_name("window-close-symbolic")
        close.add_css_class("e3k-flat")
        close.set_tooltip_text("Close viewer")
        close.connect("clicked", lambda *_: on_close())
        bar.append(close)
        self.append(bar)
        self.on_open_external = lambda path: None

        self.textview = Gtk.TextView()
        self.textview.set_editable(False)
        self.textview.set_cursor_visible(False)
        self.textview.set_monospace(True)
        self.textview.set_left_margin(10)
        self.textview.set_right_margin(10)
        self.textview.set_top_margin(8)
        self.textview.set_bottom_margin(8)
        self._apply_wrap(wrap)
        scroller = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        scroller.set_child(self.textview)
        self.append(scroller)

    def load(self, path: str) -> str | None:
        try:
            text = read_text(path)
        except OSError as error:
            return error.strerror or str(error)
        self.path = path
        self.title.set_text(os.path.basename(path))
        self.title.set_tooltip_text(path)
        lines = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
        try:
            size = human_size(os.path.getsize(path))
        except OSError:
            size = ""
        self.info.set_text(f"{lines} lines \u00b7 {size}")
        self.textview.get_buffer().set_text(text)
        return None

    def _wrap_toggled(self, button):
        self._apply_wrap(button.get_active())
        self.on_wrap_changed(button.get_active())

    def _apply_wrap(self, wrap: bool):
        self.textview.set_wrap_mode(Gtk.WrapMode.WORD_CHAR if wrap else Gtk.WrapMode.NONE)
