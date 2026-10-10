"""Filesystem operations.

Simple ones (mkdir, rename, trash, new file) run synchronously and raise
OSError with a readable message. Copy and move run in a Transfer worker
thread that reports progress and asks the UI what to do about collisions.
"""
import errno
import os
import shutil
import subprocess
import threading

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib

CHUNK = 4 * 1024 * 1024


def check_name(name: str):
    if not name or name in (".", "..") or "/" in name:
        raise OSError("Names cannot be empty or contain slashes")


def make_dir(folder: str, name: str) -> str:
    check_name(name)
    target = os.path.join(folder, name)
    if os.path.lexists(target):
        raise OSError(f"Something named \u201c{name}\u201d already exists here")
    try:
        os.mkdir(target)
    except OSError as error:
        raise OSError(f"Could not create folder: {error.strerror}")
    return target


def make_file(folder: str, name: str) -> str:
    check_name(name)
    target = os.path.join(folder, name)
    if os.path.lexists(target):
        raise OSError(f"Something named \u201c{name}\u201d already exists here")
    try:
        with open(target, "x"):
            pass
    except OSError as error:
        raise OSError(f"Could not create file: {error.strerror}")
    return target


def unique_name(folder: str, name: str) -> str:
    """'name' -> 'name', 'name (copy)', 'name (copy 2)' ... whichever is free."""
    if not os.path.lexists(os.path.join(folder, name)):
        return name
    if os.path.isdir(os.path.join(folder, name)):
        base, ext = name, ""
    else:
        base, ext = os.path.splitext(name)
    attempt = 0
    while True:
        attempt += 1
        suffix = "copy" if attempt == 1 else f"copy {attempt}"
        candidate = f"{base} ({suffix}){ext}"
        if not os.path.lexists(os.path.join(folder, candidate)):
            return candidate


def rename(path: str, new_name: str) -> str:
    check_name(new_name)
    target = os.path.join(os.path.dirname(path), new_name)
    if target == path:
        return path
    if os.path.lexists(target) and not (
        os.path.normcase(target) == os.path.normcase(path)
    ):
        raise OSError(f"Something named \u201c{new_name}\u201d already exists here")
    try:
        os.rename(path, target)
    except OSError as error:
        raise OSError(f"Could not rename: {error.strerror}")
    return target


def trash(paths: list[str]) -> list[str]:
    """Trashes what it can; returns the paths that could not be trashed
    (typically because the filesystem has no trash, e.g. tmpfs or some
    removable media)."""
    unsupported = []
    failed = []
    for path in paths:
        try:
            Gio.File.new_for_path(path).trash(None)
        except GLib.Error as error:
            if error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NOT_SUPPORTED):
                unsupported.append(path)
            else:
                failed.append(f"{os.path.basename(path)}: {error.message}")
    if failed:
        raise OSError("Could not move to trash:\n" + "\n".join(failed))
    return unsupported


def delete_permanently(paths: list[str]):
    failed = []
    for path in paths:
        try:
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path)
            else:
                os.remove(path)
        except OSError as error:
            failed.append(f"{os.path.basename(path)}: {error.strerror}")
    if failed:
        raise OSError("Could not delete:\n" + "\n".join(failed))


def open_default(path: str):
    subprocess.Popen(
        ["xdg-open", path],
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


CHATDESK_ID = "admin.chatdesk"


def open_in_chatdesk(path: str) -> bool:
    """Summon ChatDesk onto this file. False when the shell can't take it."""
    import json
    try:
        result = subprocess.run(
            ["omarchy-shell", "shell", "summon", CHATDESK_ID, json.dumps({"file": path})],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    # summon answers "ok"; "unknown" means the plugin is disabled or missing.
    return result.returncode == 0 and result.stdout.strip() == "ok"


def open_terminal(folder: str):
    subprocess.Popen(
        ["xdg-terminal-exec"],
        cwd=folder,
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


PHONE_BRIDGE = os.path.expanduser("~/.local/bin/phone-bridge")


def phone_bridge_available() -> bool:
    """Phone Bridge (~/phone-bridge) is installed: offer "Send to iPhone"."""
    return os.access(PHONE_BRIDGE, os.X_OK)


def send_to_phone(paths: list[str]):
    """Queue files/folders for the iPhone; folders arrive as .zip. Phone Bridge
    shows its own notifications (sent / failed), so nothing to wait for here."""
    subprocess.Popen(
        [PHONE_BRIDGE, "send", "--", *paths],
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def is_inside(child: str, parent: str) -> bool:
    return child == parent or child.startswith(parent.rstrip("/") + "/")


class Cancelled(Exception):
    pass


def _keep_attributes(source, target, **kwargs):
    """Carries permissions and dates over where the destination allows it.
    Windows shares (and some other filesystems) refuse; the data is already
    copied by then, so refusing is not an error - and must not leave a move
    half done, with the original kept and a failure reported."""
    try:
        shutil.copystat(source, target, **kwargs)
    except OSError:
        pass


class Transfer:
    """Copies or moves `sources` into `dest_dir` on a background thread.

    Callbacks are invoked on the GTK main thread:
      on_progress(done_bytes, total_bytes, current_name, done_files, total_files)
      on_collision(name, is_dir) -> one of "replace", "keep", "skip", or
          ("replace"|"keep"|"skip", apply_to_all: bool); called on the main
          thread and must answer via the returned future-like `Prompt`.
      on_finished(errors: list[str], cancelled: bool)
    """

    def __init__(self, sources, dest_dir, move, on_progress, on_collision, on_finished):
        self.sources = [s.rstrip("/") or "/" for s in sources]
        self.dest_dir = dest_dir
        self.move = move
        self.on_progress = on_progress
        self.on_collision = on_collision
        self.on_finished = on_finished
        self.cancel_event = threading.Event()
        self.errors = []
        self.total_bytes = 0
        self.done_bytes = 0
        self.total_files = 0
        self.done_files = 0
        self.current = ""
        self.collision_default = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def cancel(self):
        self.cancel_event.set()

    # ----- worker side -------------------------------------------------

    def _check(self):
        if self.cancel_event.is_set():
            raise Cancelled()

    def _emit_progress(self):
        GLib.idle_add(
            self.on_progress, self.done_bytes, self.total_bytes,
            self.current, self.done_files, self.total_files,
        )

    def _ask_collision(self, name, is_dir):
        if self.collision_default:
            return self.collision_default
        prompt = Prompt()
        GLib.idle_add(self.on_collision, name, is_dir, prompt)
        answer, apply_all = prompt.wait()
        self._check()
        if apply_all:
            self.collision_default = answer
        return answer

    def _run(self):
        cancelled = False
        try:
            self._scan()
            for source in self.sources:
                self._check()
                self._transfer_top(source)
        except Cancelled:
            cancelled = True
        except Exception as error:  # last-resort guard so the UI always hears back
            self.errors.append(str(error))
        GLib.idle_add(self.on_finished, self.errors, cancelled)

    def _scan(self):
        for source in self.sources:
            if os.path.isdir(source) and not os.path.islink(source):
                if self.move and self._same_device(source, self.dest_dir):
                    self.total_files += 1
                    continue
                for root, dirs, files in os.walk(source):
                    self._check()
                    for name in files:
                        self.total_files += 1
                        try:
                            self.total_bytes += os.lstat(os.path.join(root, name)).st_size
                        except OSError:
                            pass
            else:
                self.total_files += 1
                try:
                    self.total_bytes += os.lstat(source).st_size
                except OSError:
                    pass
        self._emit_progress()

    @staticmethod
    def _same_device(a, b):
        try:
            return os.stat(a).st_dev == os.stat(b).st_dev
        except OSError:
            return False

    def _transfer_top(self, source):
        name = os.path.basename(source)
        if self.move and os.path.dirname(source) == self.dest_dir:
            return  # moving onto itself: nothing to do
        if os.path.isdir(source) and is_inside(self.dest_dir, source):
            self.errors.append(f"Cannot put \u201c{name}\u201d inside itself")
            return
        target = os.path.join(self.dest_dir, name)
        if os.path.lexists(target):
            answer = self._ask_collision(name, os.path.isdir(source))
            if answer == "skip":
                self._skip(source)
                return
            if answer == "keep":
                target = os.path.join(self.dest_dir, unique_name(self.dest_dir, name))
            elif answer == "replace" and not (
                os.path.isdir(source) and os.path.isdir(target)
            ):
                self._remove(target)
        try:
            if self.move:
                self._move(source, target)
            else:
                self._copy(source, target)
        except Cancelled:
            raise
        except OSError as error:
            self.errors.append(f"{name}: {error.strerror or error}")

    def _skip(self, source):
        if os.path.isdir(source) and not os.path.islink(source):
            for _root, _dirs, files in os.walk(source):
                self.done_files += len(files)
        else:
            self.done_files += 1
        self._emit_progress()

    def _remove(self, target):
        if os.path.isdir(target) and not os.path.islink(target):
            shutil.rmtree(target)
        else:
            os.remove(target)

    def _move(self, source, target):
        try:
            os.rename(source, target)
            self.done_files += 1
            self.current = os.path.basename(source)
            self._emit_progress()
            return
        except OSError as error:
            if error.errno not in (errno.EXDEV,):
                raise
        # Cross-device: copy then delete the original.
        self._copy(source, target)
        if os.path.isdir(source) and not os.path.islink(source):
            shutil.rmtree(source)
        else:
            os.remove(source)

    def _copy(self, source, target):
        if os.path.islink(source):
            if os.path.lexists(target):
                os.remove(target)
            os.symlink(os.readlink(source), target)
            self.done_files += 1
            self._emit_progress()
            return
        if os.path.isdir(source):
            os.makedirs(target, exist_ok=True)
            for name in sorted(os.listdir(source)):
                self._check()
                child_target = os.path.join(target, name)
                child_source = os.path.join(source, name)
                if os.path.lexists(child_target) and not (
                    os.path.isdir(child_source) and os.path.isdir(child_target)
                ):
                    self._remove(child_target)
                self._copy(child_source, child_target)
            _keep_attributes(source, target, follow_symlinks=False)
            return
        self.current = os.path.basename(source)
        self._copy_file(source, target)
        self.done_files += 1
        self._emit_progress()

    def _copy_file(self, source, target):
        with open(source, "rb") as src, open(target, "wb") as dst:
            while True:
                self._check()
                chunk = src.read(CHUNK)
                if not chunk:
                    break
                dst.write(chunk)
                self.done_bytes += len(chunk)
                self._emit_progress()
        _keep_attributes(source, target)


def is_zip(path: str) -> bool:
    return path.lower().endswith(".zip") and os.path.isfile(path)


def _zip_name(info) -> str:
    """Member name, repaired when a Windows zipper stored it in its own
    codepage without saying so (Python then decodes it as cp437)."""
    name = info.filename
    if info.flag_bits & 0x800:
        return name
    try:
        raw = name.encode("cp437")
    except UnicodeEncodeError:
        return name
    for codec in ("utf-8", "cp852", "cp1250"):
        try:
            return raw.decode(codec)
        except UnicodeDecodeError:
            continue
    return name


def _safe_parts(name: str):
    """Path parts of a member, or None if it tries to escape the target."""
    name = name.replace("\\", "/")
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if not parts or ".." in parts or name.startswith("/"):
        return None
    return parts


class Extract:
    """Extracts zip archives next to themselves on a background thread.

    An archive whose contents sit in one top-level folder (or are one file)
    is unpacked as that item; otherwise into a new folder named after the
    archive. Existing names are never touched: the result gets a free name.
    Work happens in a hidden temporary folder that is renamed into place at
    the end, so a cancel or failure leaves nothing half-extracted behind.

    Callbacks run on the GTK main thread, same shapes as Transfer:
      on_progress(done_bytes, total_bytes, current_name, done_files, total_files)
      on_finished(errors: list[str], cancelled: bool, created: list[str])
    """

    def __init__(self, archives, on_progress, on_finished):
        self.archives = list(archives)
        self.on_progress = on_progress
        self.on_finished = on_finished
        self.cancel_event = threading.Event()
        self.errors = []
        self.created = []
        self.total_bytes = 0
        self.done_bytes = 0
        self.total_files = 0
        self.done_files = 0
        self.current = ""
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def cancel(self):
        self.cancel_event.set()

    def _check(self):
        if self.cancel_event.is_set():
            raise Cancelled()

    def _emit_progress(self):
        GLib.idle_add(
            self.on_progress, self.done_bytes, self.total_bytes,
            self.current, self.done_files, self.total_files,
        )

    def _run(self):
        import zipfile
        cancelled = False
        opened = []
        try:
            for path in self.archives:
                try:
                    archive = zipfile.ZipFile(path)
                except (OSError, zipfile.BadZipFile) as error:
                    self.errors.append(f"{os.path.basename(path)}: not a readable zip ({error})")
                    continue
                opened.append((path, archive))
                for info in archive.infolist():
                    if not info.is_dir():
                        self.total_files += 1
                        self.total_bytes += info.file_size
            self._emit_progress()
            for path, archive in opened:
                self._check()
                self._extract(path, archive)
        except Cancelled:
            cancelled = True
        except Exception as error:  # last-resort guard so the UI always hears back
            self.errors.append(str(error))
        finally:
            for _path, archive in opened:
                archive.close()
        GLib.idle_add(self.on_finished, self.errors, cancelled, self.created)

    def _extract(self, path, archive):
        import stat
        import tempfile
        folder = os.path.dirname(path)
        label = os.path.basename(path)
        members = []
        for info in archive.infolist():
            name = _zip_name(info)
            parts = _safe_parts(name)
            if parts is None:
                self.errors.append(f"{label}: skipped unsafe entry \u201c{name}\u201d")
                continue
            if parts[0] == "__MACOSX":
                continue
            members.append((info, parts))
        if not members:
            self.errors.append(f"{label}: the archive is empty")
            return

        tops = {parts[0] for _info, parts in members}
        if len(tops) == 1:
            final_name = next(iter(tops))
            strip = True   # the archive already carries its own folder (or one file)
        else:
            final_name = os.path.splitext(label)[0] or label
            strip = False

        try:
            temp = tempfile.mkdtemp(prefix=".extracting-", dir=folder)
        except OSError as error:
            self.errors.append(f"{label}: cannot write here ({error.strerror})")
            return
        try:
            for info, parts in members:
                self._check()
                target = os.path.join(temp, *parts)
                if info.is_dir():
                    os.makedirs(target, exist_ok=True)
                    continue
                os.makedirs(os.path.dirname(target), exist_ok=True)
                mode = (info.external_attr >> 16) & 0xFFFF
                self.current = parts[-1]
                if stat.S_ISLNK(mode):
                    link = archive.read(info).decode("utf-8", "replace")
                    os.symlink(link, target)
                    self.done_bytes += info.file_size
                else:
                    try:
                        with archive.open(info) as src, open(target, "wb") as dst:
                            while True:
                                self._check()
                                chunk = src.read(CHUNK)
                                if not chunk:
                                    break
                                dst.write(chunk)
                                self.done_bytes += len(chunk)
                                self._emit_progress()
                    except RuntimeError as error:  # encrypted member
                        raise OSError("password-protected archives are not supported") from error
                    if mode & 0o111:
                        os.chmod(target, os.stat(target).st_mode | (mode & 0o111))
                    self._set_time(target, info)
                self.done_files += 1
                self._emit_progress()

            source = os.path.join(temp, final_name) if strip else temp
            final = os.path.join(folder, unique_name(folder, final_name))
            os.rename(source, final)
            if not strip and os.path.isdir(final):
                os.chmod(final, 0o755)  # mkdtemp made it private
            self.created.append(final)
        except Cancelled:
            raise
        except OSError as error:
            self.errors.append(f"{label}: {error.strerror or error}")
        except Exception as error:
            self.errors.append(f"{label}: {error}")
        finally:
            if os.path.isdir(temp):
                shutil.rmtree(temp, ignore_errors=True)

    @staticmethod
    def _set_time(target, info):
        import time
        try:
            stamp = time.mktime(info.date_time + (0, 0, -1))
            os.utime(target, (stamp, stamp))
        except (OSError, OverflowError, ValueError):
            pass


class Prompt:
    """One-shot answer channel from the main thread back to a worker."""

    def __init__(self):
        self._event = threading.Event()
        self._answer = ("skip", False)

    def answer(self, choice: str, apply_all: bool = False):
        self._answer = (choice, apply_all)
        self._event.set()

    def wait(self):
        self._event.wait()
        return self._answer
