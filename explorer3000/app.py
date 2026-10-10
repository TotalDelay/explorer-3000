"""Gtk.Application: one process, many windows, shared clipboard and pins."""
import os
import sys

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk

from .fs import mounts
from .fs.foldersize import FolderSizer
from .state import Pins, Settings
from .theme import Theme
from .window import ExplorerWindow

APP_ID = "admin.Explorer3000"

# "Show in folder" in Chrome and friends talks to this interface, not to the
# default folder handler. Owning the name makes Explorer 3000 answer it.
FILE_MANAGER_NAME = "org.freedesktop.FileManager1"
FILE_MANAGER_PATH = "/org/freedesktop/FileManager1"
FILE_MANAGER_XML = """
<node>
  <interface name="org.freedesktop.FileManager1">
    <method name="ShowFolders">
      <arg type="as" name="URIs" direction="in"/>
      <arg type="s" name="StartupId" direction="in"/>
    </method>
    <method name="ShowItems">
      <arg type="as" name="URIs" direction="in"/>
      <arg type="s" name="StartupId" direction="in"/>
    </method>
    <method name="ShowItemProperties">
      <arg type="as" name="URIs" direction="in"/>
      <arg type="s" name="StartupId" direction="in"/>
    </method>
  </interface>
</node>
"""


class ExplorerApp(Gtk.Application):
    def __init__(self, app_id: str = APP_ID):
        super().__init__(
            application_id=app_id,
            flags=Gio.ApplicationFlags.HANDLES_OPEN | Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        GLib.set_application_name("Explorer 3000")
        GLib.set_prgname("explorer3000")
        self.pins = Pins()
        self.settings = Settings()
        self.sizer = FolderSizer()
        self.theme = None
        self.clipboard_paths: list[str] = []
        self.clipboard_cut = False
        self.dragging_paths: list[str] = []
        self.drag_button = 1

    def do_dbus_register(self, connection, object_path):
        if not Gtk.Application.do_dbus_register(self, connection, object_path):
            return False
        if self.get_application_id() == APP_ID:
            node = Gio.DBusNodeInfo.new_for_xml(FILE_MANAGER_XML)
            connection.register_object(
                FILE_MANAGER_PATH, node.interfaces[0], self._file_manager_call, None, None)
            Gio.bus_own_name_on_connection(
                connection, FILE_MANAGER_NAME, Gio.BusNameOwnerFlags.REPLACE, None, None)
        return True

    def _file_manager_call(self, connection, sender, path, interface, method, params, invocation):
        uris = params.unpack()[0]
        paths = [p for p in (Gio.File.new_for_uri(uri).get_path() for uri in uris) if p]
        if method == "ShowFolders":
            for folder in paths:
                self.new_window(folder)
        else:
            self.show_items(paths)
        invocation.return_value(None)

    def show_items(self, paths):
        """Open the folder of each item and select it; one window per folder."""
        by_folder: dict[str, list[str]] = {}
        for path in paths:
            by_folder.setdefault(os.path.dirname(path), []).append(path)
        for folder, items in by_folder.items():
            window = next((w for w in self.windows() if w.path == folder), None)
            if window is None:
                window = self.new_window(folder)
            else:
                window.reload()
                window.present()
            window.filelist.select_paths(items)

    def do_startup(self):
        Gtk.Application.do_startup(self)
        self.theme = Theme()
        # Plugged-in USB sticks / SD cards are mounted read-write right away.
        self._volumes = Gio.VolumeMonitor.get()
        self._volumes.connect("volume-added", self._volume_added)

    def _volume_added(self, monitor, volume):
        def done(path, error, note=None):
            for window in self.windows():
                window.sidebar.rebuild_devices()
                if path:
                    window.status_label.set_text(
                        f"{volume.get_name()} connected" + (" (read-only)" if note else ""))
        mounts.automount_removable(volume, done)

    def do_command_line(self, command_line):
        args = command_line.get_arguments()[1:]
        cwd = command_line.get_cwd() or os.getcwd()
        targets = []
        for arg in args:
            if arg.startswith("-"):
                continue
            gfile = Gio.File.new_for_commandline_arg_and_cwd(arg, cwd)
            path = gfile.get_path()
            if path:
                targets.append(path)
        if not targets:
            targets = [os.path.expanduser("~")]
        for target in targets:
            self.new_window(target)
        return 0

    def do_activate(self):
        self.new_window(os.path.expanduser("~"))

    def new_window(self, path: str):
        window = ExplorerWindow(self, path)
        window.present()
        return window

    def windows(self):
        return [w for w in self.get_windows() if isinstance(w, ExplorerWindow)]

    def refresh_all(self, changed_paths=()):
        for path in changed_paths:
            self.sizer.forget(path)
        for window in self.windows():
            window.reload()

    def mark_cut(self, paths: set[str]):
        for window in self.windows():
            window.filelist.cut_paths = paths
            window.filelist.refresh_rows()


def main():
    app = ExplorerApp()
    return app.run(sys.argv)
