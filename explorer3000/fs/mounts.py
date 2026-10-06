"""Mounted drives via Gio.VolumeMonitor, plus the standard "places"."""
import os

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib


def places() -> list[dict]:
    home = os.path.expanduser("~")
    rows = [{"name": "Home", "path": home, "icon": "user-home-symbolic"}]
    for key, label, icon in (
        (GLib.UserDirectory.DIRECTORY_DESKTOP, "Desktop", "user-desktop-symbolic"),
        (GLib.UserDirectory.DIRECTORY_DOWNLOAD, "Downloads", "folder-download-symbolic"),
        (GLib.UserDirectory.DIRECTORY_DOCUMENTS, "Documents", "folder-documents-symbolic"),
        (GLib.UserDirectory.DIRECTORY_PICTURES, "Pictures", "folder-pictures-symbolic"),
        (GLib.UserDirectory.DIRECTORY_VIDEOS, "Videos", "folder-videos-symbolic"),
        (GLib.UserDirectory.DIRECTORY_MUSIC, "Music", "folder-music-symbolic"),
    ):
        path = GLib.get_user_special_dir(key)
        if path and path != home and os.path.isdir(path):
            rows.append({"name": label, "path": path, "icon": icon})
    trash_dir = os.path.join(GLib.get_user_data_dir(), "Trash", "files")
    os.makedirs(trash_dir, exist_ok=True)
    rows.append({"name": "Trash", "path": trash_dir, "icon": "user-trash-symbolic", "trash": True})
    rows.append({"name": "Root", "path": "/", "icon": "drive-harddisk-symbolic"})
    return rows


UDISKS = "org.freedesktop.UDisks2"
WINDOWS_MARKER = os.path.join("Windows", "System32")


def is_read_only(path: str) -> bool:
    try:
        return bool(os.statvfs(path).f_flag & os.ST_RDONLY)
    except OSError:
        return False


def is_removable(volume_or_mount) -> bool:
    """USB sticks, SD cards, external disks: anything the user plugs in."""
    drive = volume_or_mount.get_drive() if volume_or_mount is not None else None
    if drive is None:
        return False
    return bool(drive.is_removable() or drive.is_media_removable() or drive.can_eject())


def _mount_row(mount: Gio.Mount, path: str, device: str | None) -> dict:
    name = mount.get_name()
    if os.path.isdir(os.path.join(path, WINDOWS_MARKER)):
        name = "Windows"
    read_only = is_read_only(path)
    return {
        "name": name,
        "path": path,
        "gicon": mount.get_symbolic_icon(),
        "mount": mount,
        "device": device,
        "read_only": read_only,
        "removable": is_removable(mount),
        "ejectable": mount.can_eject() or mount.can_unmount(),
    }


def mounts() -> list[dict]:
    """Every drive on the PC: mounted ones (browse, eject/unmount) and
    unmounted ones (path "" until the user clicks them; then mounted:
    read-write for removable drives, read-only for internal ones)."""
    monitor = Gio.VolumeMonitor.get()
    rows = []
    seen = set()
    for volume in monitor.get_volumes():
        device = volume.get_identifier("unix-device")
        mount = volume.get_mount()
        if mount is not None:
            path = mount.get_root().get_path()
            if path and path not in seen and path != "/":
                seen.add(path)
                rows.append(_mount_row(mount, path, device))
            continue
        if not device or not volume.can_mount():
            continue
        rows.append({
            "name": volume.get_name(),
            "path": "",
            "gicon": volume.get_symbolic_icon(),
            "device": device,
            "unmounted": True,
            "removable": is_removable(volume),
        })
    for mount in monitor.get_mounts():
        path = mount.get_root().get_path()
        if not path or path in seen or path == "/":
            continue
        if path.startswith(("/boot", "/proc", "/sys", "/dev", "/run/user")) and not path.startswith("/run/media"):
            continue
        seen.add(path)
        rows.append(_mount_row(mount, path, None))
    rows.sort(key=lambda row: row["name"].lower())
    return rows


def mount_drive(device: str, callback, read_only: bool = True):
    """Mounts a block device through UDisks and calls callback(path, error_message).
    Internal drives are mounted read-only so nothing on them (e.g. a Windows
    install) can be changed from here; removable drives read-write. If a
    read-write mount is refused because Windows left the drive "dirty"
    (fast startup / not safely removed), it falls back to read-only and
    reports that through callback(path, None, note)."""
    object_path = "/org/freedesktop/UDisks2/block_devices/" + os.path.basename(device)

    def options(ro):
        opts = {"auth.no_user_interaction": GLib.Variant("b", True)}
        if ro:
            opts["options"] = GLib.Variant("s", "ro")
        return GLib.Variant.new_tuple(GLib.Variant("a{sv}", opts))

    def call(ro, done):
        bus.call(UDISKS, object_path, UDISKS + ".Filesystem", "Mount", options(ro),
                 GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE, 60000, None, done)

    def finish(bus_, result, ro, retried):
        try:
            reply = bus_.call_finish(result)
            note = None
            if retried:
                note = ("Windows did not close this drive cleanly (it was not safely removed, "
                        "or Windows fast startup is on), so it was opened read-only to protect "
                        "the files. Use \"Safely remove\" in Windows once, then it opens read-write here.")
            callback(reply.unpack()[0], None, note)
            return
        except GLib.Error as error:
            message = error.message
        if "AlreadyMounted" in message or "already mounted" in message:
            for row in mounts():
                if row.get("device") == device and row.get("path"):
                    callback(row["path"], None, None)
                    return
        if not ro and not retried:
            # Most common rw refusal: NTFS marked dirty / hibernated by Windows.
            call(True, lambda b, r: finish(b, r, True, True))
            return
        if "NotAuthorized" in message:
            message = ("This PC does not yet allow mounting internal drives without a password.\n\n"
                       "Run this once in a terminal:\n"
                       "sudo cp ~/explorer3000/tools/50-explorer3000-drives.rules /etc/polkit-1/rules.d/")
        elif ":" in message and message.startswith("GDBus.Error"):
            message = message.split(":", 2)[-1].strip()
        callback(None, message, None)

    try:
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    except GLib.Error as error:
        callback(None, error.message, None)
        return
    call(read_only, lambda b, r: finish(b, r, read_only, False))


def automount_removable(volume: Gio.Volume, callback):
    """Mounts a just-plugged-in removable volume read-write (like Windows does)."""
    if volume.get_mount() is not None or not volume.can_mount() or not is_removable(volume):
        return
    device = volume.get_identifier("unix-device")
    if device:
        mount_drive(device, callback, read_only=False)


def eject(mount: Gio.Mount, callback):
    """Ejects (or unmounts) and calls callback(error_message_or_None)."""
    def done(source, result):
        try:
            if mount.can_eject():
                source.eject_with_operation_finish(result)
            else:
                source.unmount_with_operation_finish(result)
            callback(None)
        except GLib.Error as error:
            callback(error.message)

    if mount.can_eject():
        mount.eject_with_operation(Gio.MountUnmountFlags.NONE, None, None, done)
    else:
        mount.unmount_with_operation(Gio.MountUnmountFlags.NONE, None, None, done)
