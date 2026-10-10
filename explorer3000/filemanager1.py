"""org.freedesktop.FileManager1: "Show in folder" from Chrome and other apps.

Served from its own thread, started before GTK is imported. The desktop portal
starts us for this call and blocks until it gets the answer, and while blocked
it does not answer GTK's own startup request to the portal; answering from a
thread that runs before and independently of GTK breaks that deadlock.
"""
import threading

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

NAME = "org.freedesktop.FileManager1"
PATH = "/org/freedesktop/FileManager1"
XML = """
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

# Set by the app once it exists: handler(method, paths), run on the main thread.
handler = None
_connection = None
_owned = False


def start():
    """Export the interface on a thread of its own; returns once it is exported."""
    ready = threading.Event()
    threading.Thread(target=_serve, args=(ready,), daemon=True).start()
    ready.wait()


def own():
    """Claim the name; only the primary instance may do this."""
    global _owned
    if _owned or _connection is None:
        return
    _owned = True
    Gio.bus_own_name_on_connection(
        _connection, NAME, Gio.BusNameOwnerFlags.REPLACE, None, None)


def _serve(ready):
    global _connection
    context = GLib.MainContext.new()
    context.push_thread_default()
    _connection = Gio.bus_get_sync(Gio.BusType.SESSION)
    node = Gio.DBusNodeInfo.new_for_xml(XML)
    _connection.register_object(PATH, node.interfaces[0], _call, None, None)
    ready.set()
    GLib.MainLoop.new(context, False).run()


def _call(connection, sender, path, interface, method, params, invocation):
    invocation.return_value(None)
    uris = params.unpack()[0]
    paths = [p for p in (Gio.File.new_for_uri(uri).get_path() for uri in uris) if p]
    GLib.idle_add(_deliver, method, paths)


def _deliver(method, paths):
    if handler is not None:
        handler(method, paths)
    return False
