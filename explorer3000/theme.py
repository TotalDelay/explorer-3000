"""Omarchy theme integration.

Reads the current theme's colors.toml and turns it into GTK CSS. Watches the
`current` state folder so a theme switch re-styles every open window.
"""
import os
import tomllib

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk

CURRENT_DIR = os.path.expanduser("~/.local/state/omarchy/current")
COLORS_FILE = os.path.join(CURRENT_DIR, "theme", "colors.toml")

FALLBACK = {
    "mode": "dark",
    "accent": "#b59790",
    "selection": "#584e51",
    "muted": "#584e51",
    "background": "#0c0b0c",
    "dark_background": "#090809",
    "darker_background": "#060606",
    "lighter_background": "#151415",
    "foreground": "#fafcfb",
    "dark_foreground": "#584e51",
    "light_foreground": "#cfd3cd",
    "red": "#c38b7b",
    "green": "#87a9b0",
    "yellow": "#6b5e73",
}


def load_colors() -> dict:
    colors = dict(FALLBACK)
    try:
        with open(COLORS_FILE, "rb") as handle:
            colors.update(tomllib.load(handle))
    except (OSError, tomllib.TOMLDecodeError):
        pass
    return colors


def _rgba(hex_color: str, alpha: float) -> str:
    hex_color = hex_color.lstrip("#")
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (0, 2, 4))
    return f"rgba({r}, {g}, {b}, {alpha})"


def build_css(c: dict) -> str:
    fg = c["foreground"]
    bg = c["background"]
    return f"""
    @define-color e3k_bg {bg};
    @define-color e3k_bg_dark {c["dark_background"]};
    @define-color e3k_bg_darker {c["darker_background"]};
    @define-color e3k_fg {fg};
    @define-color e3k_fg_dim {c["light_foreground"]};
    @define-color e3k_muted {c["muted"]};
    @define-color e3k_accent {c["accent"]};
    @define-color e3k_selection {c["selection"]};
    @define-color e3k_red {c["red"]};

    window.e3k {{
      background-color: @e3k_bg;
      color: @e3k_fg;
      font-size: 10.5pt;
    }}
    .e3k label {{ color: @e3k_fg; }}
    .e3k .dim {{ color: @e3k_fg_dim; opacity: 0.75; }}
    .e3k .error {{ color: @e3k_red; }}

    .e3k-toolbar {{
      background-color: @e3k_bg_dark;
      border-bottom: 1px solid {_rgba(fg, 0.10)};
      padding: 4px 6px;
    }}
    .e3k-statusbar {{
      background-color: @e3k_bg_dark;
      border-top: 1px solid {_rgba(fg, 0.10)};
      padding: 3px 10px;
      font-size: 9.5pt;
    }}
    .e3k-sidebar {{
      background-color: @e3k_bg_darker;
      border-right: 1px solid {_rgba(fg, 0.10)};
    }}
    .e3k-sidebar .heading {{
      font-size: 8.5pt;
      font-weight: bold;
      letter-spacing: 1px;
      color: @e3k_fg_dim;
      opacity: 0.6;
      padding: 10px 12px 3px 12px;
    }}
    .e3k-sidebar row {{
      padding: 5px 10px;
      border-radius: 6px;
      margin: 0 6px;
    }}
    .e3k-sidebar row:hover {{ background-color: {_rgba(fg, 0.07)}; }}
    .e3k-sidebar row:selected {{ background-color: @e3k_selection; }}
    .e3k-sidebar row.drop-hover {{ background-color: {_rgba(c["accent"], 0.35)}; }}

    button.e3k-flat {{
      background: none;
      background-image: none;
      border: none;
      box-shadow: none;
      padding: 4px 6px;
      min-height: 0;
      border-radius: 6px;
      color: @e3k_fg;
    }}
    button.e3k-flat:hover {{ background-color: {_rgba(fg, 0.10)}; }}
    button.e3k-flat:active, button.e3k-flat:checked {{ background-color: {_rgba(fg, 0.18)}; }}
    button.e3k-flat:disabled {{ opacity: 0.35; }}

    .e3k-crumbs {{ padding: 0 4px; }}
    .e3k-crumbs button.crumb {{ padding: 3px 7px; font-weight: 500; }}
    .e3k-crumbs button.crumb.current {{ color: @e3k_accent; }}
    .e3k-crumbs label.sep {{ opacity: 0.4; margin: 0 1px; }}
    .e3k-pathentry {{
      background-color: @e3k_bg;
      color: @e3k_fg;
      border: 1px solid @e3k_accent;
      border-radius: 6px;
      padding: 3px 8px;
      min-height: 0;
      caret-color: @e3k_accent;
    }}

    .e3k-header {{
      background-color: @e3k_bg_dark;
      border-bottom: 1px solid {_rgba(fg, 0.10)};
      padding: 2px 8px;
    }}
    .e3k-header button {{ font-size: 9pt; font-weight: bold; color: @e3k_fg_dim; }}
    .e3k-header button.active {{ color: @e3k_accent; }}

    listview.e3k-files {{ background-color: @e3k_bg; }}
    listview.e3k-files > row {{
      padding: 0;
      margin: 0;
      border-radius: 0;
    }}
    listview.e3k-files > row:hover {{ background-color: {_rgba(fg, 0.06)}; }}
    listview.e3k-files > row:selected {{ background-color: @e3k_selection; }}
    listview.e3k-files > row:selected:hover {{ background-color: {_rgba(c["selection"], 0.85)}; }}
    listview.e3k-files > row:focus-visible {{ outline: none; }}
    .e3k-filerow {{ padding: 3px 8px; min-height: 26px; }}
    .e3k-filerow.hidden-file {{ opacity: 0.55; }}
    .e3k-filerow.cut {{ opacity: 0.45; }}
    .e3k-filerow.dangling .description, .e3k-filerow.dangling label {{ color: @e3k_fg_dim; }}
    .e3k-filerow .pointer-mark {{
      color: @e3k_fg; background-color: @e3k_bg; border-radius: 3px;
      margin-right: -3px; margin-bottom: -3px;
    }}
    .e3k-filerow .description {{ font-size: 0.92em; }}
    .e3k-filerow.drop-hover {{ background-color: {_rgba(c["accent"], 0.35)}; }}
    .e3k-filerow.pinned-last {{
      border-bottom: 1px solid {_rgba(c["accent"], 0.45)};
      margin-bottom: 3px;
    }}
    .e3k-filerow button.rowaction {{ padding: 2px 4px; opacity: 0; color: @e3k_fg; }}
    .e3k-filerow button.pin {{ opacity: 0.18; }}
    listview.e3k-files > row:hover .e3k-filerow button.rowaction {{ opacity: 0.6; }}
    .e3k-filerow button.rowaction:hover {{ opacity: 1; }}
    .e3k-sidebar.drop-hover {{ background-color: {_rgba(c["accent"], 0.15)}; }}
    .e3k-sidebar label.heading.drop-hover {{ color: @e3k_accent; opacity: 1; }}
    .e3k-filerow button.pin.active,
    listview.e3k-files > row:hover .e3k-filerow button.pin.active {{ opacity: 1; color: @e3k_accent; }}
    .e3k-filerow entry {{
      background-color: @e3k_bg_dark;
      color: @e3k_fg;
      border: 1px solid @e3k_accent;
      border-radius: 4px;
      padding: 0 6px;
      min-height: 0;
      caret-color: @e3k_accent;
    }}
    listview.e3k-files rubberband, .e3k rubberband {{
      background-color: {_rgba(c["accent"], 0.20)};
      border: 1px solid {_rgba(c["accent"], 0.8)};
    }}

    .e3k-viewer {{
      background-color: @e3k_bg_dark;
      border-left: 1px solid {_rgba(fg, 0.10)};
    }}
    .e3k-viewer .viewer-title {{ padding: 6px 10px; font-weight: bold; }}
    .e3k-viewer textview {{
      background-color: @e3k_bg;
      color: @e3k_fg;
      font-family: monospace;
      font-size: 10pt;
    }}
    .e3k-viewer textview text {{ background-color: @e3k_bg; color: @e3k_fg; }}

    popover.e3k-menu > contents, popover.menu.e3k > contents {{
      background-color: @e3k_bg_dark;
      color: @e3k_fg;
      border: 1px solid {_rgba(fg, 0.15)};
      border-radius: 8px;
      padding: 4px;
    }}
    popover.e3k-menu modelbutton, popover.e3k-menu button.model {{
      color: @e3k_fg;
      border-radius: 5px;
      padding: 5px 10px;
      min-height: 0;
    }}
    popover.e3k-menu modelbutton:hover {{ background-color: @e3k_selection; }}
    popover.e3k-menu modelbutton:disabled {{ opacity: 0.4; }}
    popover.e3k-menu separator {{ background-color: {_rgba(fg, 0.12)}; margin: 4px 2px; }}

    popover.e3k-ctx > contents {{
      background-color: @e3k_bg_dark;
      color: @e3k_fg;
      border: 1px solid {_rgba(fg, 0.15)};
      border-radius: 8px;
      padding: 4px;
      min-width: 170px;
    }}
    popover.e3k-ctx button.item {{ padding: 4px 12px; border-radius: 5px; }}
    popover.e3k-ctx button.item:hover {{ background-color: @e3k_selection; }}
    popover.e3k-ctx .icons {{ padding: 2px 2px 4px 2px; }}
    popover.e3k-ctx .icons button {{ padding: 5px 8px; }}
    popover.e3k-ctx .icons button.trash:hover {{ color: @e3k_red; }}
    popover.e3k-ctx .icons button.pin:hover {{ color: @e3k_accent; }}
    popover.e3k-ctx separator {{ background-color: {_rgba(fg, 0.12)}; margin: 3px 2px; }}

    .e3k progressbar trough {{ background-color: {_rgba(fg, 0.12)}; min-height: 6px; border-radius: 3px; }}
    .e3k progressbar progress {{ background-color: @e3k_accent; min-height: 6px; border-radius: 3px; }}

    .e3k-dialog {{ background-color: @e3k_bg; color: @e3k_fg; }}
    .e3k-dialog .title {{ font-weight: bold; font-size: 12pt; }}
    .e3k-dialog button {{
      background-image: none;
      background-color: {_rgba(fg, 0.08)};
      color: @e3k_fg;
      border: 1px solid {_rgba(fg, 0.12)};
      border-radius: 6px;
      padding: 5px 14px;
    }}
    .e3k-dialog button:hover {{ background-color: {_rgba(fg, 0.15)}; }}
    .e3k-dialog button.suggested {{ background-color: @e3k_accent; color: @e3k_bg; border-color: @e3k_accent; }}
    .e3k-dialog button.suggested:hover {{ background-color: {_rgba(c["accent"], 0.85)}; }}
    .e3k-dialog button.destructive {{ background-color: @e3k_red; color: @e3k_bg; border-color: @e3k_red; }}
    .e3k-dialog button.destructive:hover {{ background-color: {_rgba(c["red"], 0.85)}; }}
    .e3k checkbutton check {{ background-image: none; background-color: @e3k_bg_dark; border: 1px solid {_rgba(fg, 0.3)}; color: @e3k_accent; }}
    .e3k checkbutton check:checked {{ background-color: @e3k_accent; color: @e3k_bg; }}
    .e3k *:focus-visible {{ outline-color: {_rgba(c["accent"], 0.6)}; }}
    .e3k entry selection, .e3k textview text selection, .e3k selection {{ background-color: @e3k_selection; color: @e3k_fg; }}
    .e3k-dragicon {{
      background-color: @e3k_bg_dark;
      color: @e3k_fg;
      border: 1px solid @e3k_accent;
      border-radius: 6px;
      padding: 4px 10px;
    }}

    scrollbar {{ background: none; }}
    scrollbar slider {{ background-color: {_rgba(fg, 0.25)}; min-width: 6px; border-radius: 3px; }}
    scrollbar slider:hover {{ background-color: {_rgba(fg, 0.45)}; }}
    tooltip {{ background-color: @e3k_bg_dark; color: @e3k_fg; border: 1px solid {_rgba(fg, 0.15)}; border-radius: 6px; }}
    tooltip label {{ color: @e3k_fg; }}

    entry.e3k-searchentry {{
      background-color: @e3k_bg;
      background-image: none;
      color: @e3k_fg;
      border: 1px solid {_rgba(fg, 0.14)};
      border-radius: 6px;
      box-shadow: none;
      outline: none;
      padding: 0 6px;
      min-height: 26px;
      caret-color: @e3k_accent;
    }}
    entry.e3k-searchentry:focus-within {{ border-color: @e3k_accent; }}
    entry.e3k-searchentry image {{ color: @e3k_fg_dim; opacity: 0.7; }}
    entry.e3k-searchentry image:hover {{ opacity: 1; }}
    entry.e3k-searchentry placeholder {{ color: @e3k_fg_dim; opacity: 0.55; }}
    .e3k-search {{ background-color: @e3k_bg; }}
    .e3k-search-head {{
      background-color: @e3k_bg_dark;
      border-bottom: 1px solid {_rgba(fg, 0.10)};
      padding: 3px 8px 3px 12px;
      min-height: 28px;
    }}
    .e3k-search-head .title {{ font-weight: bold; }}
    .e3k-search-head spinner {{ color: @e3k_accent; }}
    .e3k-search-message {{ padding: 48px 24px; color: @e3k_fg_dim; }}
    .e3k-search-message.error {{ color: @e3k_red; }}
    list.e3k-search-results {{ background-color: @e3k_bg; }}
    list.e3k-search-results > row {{ padding: 5px 10px; border-radius: 0; }}
    list.e3k-search-results > row:hover {{ background-color: {_rgba(fg, 0.06)}; }}
    list.e3k-search-results > row:selected {{ background-color: @e3k_selection; }}
    list.e3k-search-results > row:focus-visible {{ outline: none; }}
    list.e3k-search-results .name {{ font-weight: 500; }}
    list.e3k-search-results .folder {{ font-size: 9.5pt; }}
    list.e3k-search-results .reason {{ font-size: 9.5pt; font-style: italic; }}
    list.e3k-search-results button.rowaction {{ opacity: 0.25; }}
    list.e3k-search-results > row:hover button.rowaction {{ opacity: 0.8; }}
    list.e3k-search-results button.rowaction:hover {{ opacity: 1; }}
    """


class Theme:
    """Installs the CSS provider once and refreshes it on theme change."""

    def __init__(self):
        self.provider = Gtk.CssProvider()
        self.colors = {}
        self.apply()
        display = Gdk.Display.get_default()
        Gtk.StyleContext.add_provider_for_display(
            display, self.provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 10
        )
        settings = Gtk.Settings.get_default()
        settings.set_property("gtk-application-prefer-dark-theme", self.colors.get("mode") != "light")
        self._monitor = Gio.File.new_for_path(CURRENT_DIR).monitor_directory(
            Gio.FileMonitorFlags.NONE, None
        )
        self._monitor.connect("changed", self._on_changed)
        self._pending = 0

    def apply(self):
        self.colors = load_colors()
        self.provider.load_from_string(build_css(self.colors))

    def _on_changed(self, *_):
        # The symlink is swapped and several files touched in a burst; coalesce.
        if self._pending:
            GLib.source_remove(self._pending)
        self._pending = GLib.timeout_add(300, self._reload)

    def _reload(self):
        self._pending = 0
        self.apply()
        Gtk.Settings.get_default().set_property(
            "gtk-application-prefer-dark-theme", self.colors.get("mode") != "light"
        )
        return False
