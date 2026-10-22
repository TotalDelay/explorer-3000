"""Filesystem operations.

Simple ones (mkdir, rename, trash, new file) run synchronously and raise
OSError with a readable message. Copy and move run in a Transfer worker
thread that reports progress and asks the UI what to do about collisions.
"""
import errno
import os
import re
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


_RAR_PART = re.compile(r"\.part(\d+)\.rar$", re.IGNORECASE)


def _archive_kind(path: str):
    """'zip', 'rar' or None, by extension. Later parts of a multi-part rar
    ('.part2.rar' ...) are None: only the first part is extracted."""
    lower = path.lower()
    if lower.endswith(".zip"):
        return "zip"
    if lower.endswith(".rar"):
        part = _RAR_PART.search(path)
        if part and int(part.group(1)) != 1:
            return None
        return "rar"
    return None


def is_archive(path: str) -> bool:
    return _archive_kind(path) is not None and os.path.isfile(path)


def archive_base_name(path: str) -> str:
    """Folder name for an archive: 'Photos.rar' -> 'Photos',
    'Set.part1.rar' -> 'Set'."""
    label = os.path.basename(path)
    if _archive_kind(path) == "rar":
        part = _RAR_PART.search(label)
        if part:
            return label[:part.start()] or label
    return os.path.splitext(label)[0] or label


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


UNRAR = "/usr/bin/unrar"
_UNRAR_ENV = dict(os.environ, LC_ALL="C")


def _unrar_problem(code: int, output: str) -> str:
    """Readable reason for a failed unrar run."""
    text = output.lower()
    if code == 11 or "incorrect password" in text or "password is incorrect" in text:
        return "the archive is password protected (not supported)"
    if "cannot find volume" in text or code == 6 and "volume" in text:
        return "a part of this multi-part archive is missing"
    if "is not rar archive" in text:
        return "not a readable rar archive"
    if code == 9:
        return "cannot write here"
    if code == 8:
        return "not enough memory"
    if code in (1, 2, 3) or "checksum error" in text or "unexpected end" in text or "corrupt" in text:
        return "the archive is damaged"
    return f"unrar failed (code {code})"


class _RarListing:
    """Files of a rar (all volumes), from 'unrar lt -v'."""

    def __init__(self, path):
        result = subprocess.run(
            [UNRAR, "lt", "-v", "-p-", "-y", "--", path],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            env=_UNRAR_ENV, timeout=120,
        )
        output = result.stdout.decode("utf-8", "replace")
        self.files = {}      # name -> size (split files appear once per volume)
        self.names = []      # every entry, files and folders
        self.encrypted = False
        name = kind = None
        for line in output.splitlines():
            key, sep, value = line.strip().partition(": ")
            if not sep:
                continue
            if key == "Name":
                name, kind = value, None
                if name not in self.names:
                    self.names.append(name)
            elif key == "Type":
                kind = value
            elif key == "Size" and name is not None and kind != "Directory":
                try:
                    self.files[name] = int(value)
                except ValueError:
                    pass
            elif key == "Flags" and "encrypted" in value:
                self.encrypted = True
            elif key == "Details" and "encrypted headers" in value:
                self.encrypted = True
        self.problem = None
        if self.encrypted:
            self.problem = _unrar_problem(11, "")
        elif result.returncode != 0:
            self.problem = _unrar_problem(result.returncode, output)


class Extract:
    """Extracts zip and rar archives next to themselves on a background thread.

    Each archive goes into a new folder named after it ('Photos.rar' ->
    'Photos/'), with all contents inside, whatever its layout. Existing names
    are never touched: the folder gets a free name (unique_name). Work
    happens in a hidden temporary folder that is renamed into place at the
    end, so a cancel or failure leaves nothing half-extracted behind.
    Rar archives are unpacked by unrar (multi-part sets from their first part).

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
        self._proc = None
        self._rar_file_open = False
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def cancel(self):
        self.cancel_event.set()
        proc = self._proc
        if proc is not None:
            try:
                proc.kill()
            except OSError:
                pass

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
                self._check()
                label = os.path.basename(path)
                if _archive_kind(path) == "rar":
                    try:
                        listing = _RarListing(path)
                    except (OSError, subprocess.SubprocessError) as error:
                        self.errors.append(f"{label}: cannot run unrar ({error})")
                        continue
                    if listing.problem:
                        self.errors.append(f"{label}: {listing.problem}")
                        continue
                    opened.append((path, "rar", listing))
                    self.total_files += len(listing.files)
                    self.total_bytes += sum(listing.files.values())
                    continue
                try:
                    archive = zipfile.ZipFile(path)
                except (OSError, zipfile.BadZipFile) as error:
                    self.errors.append(f"{label}: not a readable zip ({error})")
                    continue
                opened.append((path, "zip", archive))
                for info in archive.infolist():
                    if not info.is_dir():
                        self.total_files += 1
                        self.total_bytes += info.file_size
            self._emit_progress()
            for path, kind, archive in opened:
                self._check()
                self._extract(path, kind, archive)
        except Cancelled:
            cancelled = True
        except Exception as error:  # last-resort guard so the UI always hears back
            self.errors.append(str(error))
        finally:
            for _path, kind, archive in opened:
                if kind == "zip":
                    archive.close()
        GLib.idle_add(self.on_finished, self.errors, cancelled, self.created)

    def _extract(self, path, kind, archive):
        import tempfile
        folder = os.path.dirname(path)
        label = os.path.basename(path)
        final_name = archive_base_name(path)
        try:
            temp = tempfile.mkdtemp(prefix=".extracting-", dir=folder)
        except OSError as error:
            self.errors.append(f"{label}: cannot write here ({error.strerror})")
            return
        try:
            if kind == "rar":
                ok = self._extract_rar(path, archive, temp)
            else:
                ok = self._extract_zip(path, archive, temp)
            if not ok:
                return
            final = os.path.join(folder, unique_name(folder, final_name))
            os.rename(temp, final)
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

    def _extract_zip(self, path, archive, temp) -> bool:
        import stat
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
            return False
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
                    raise OSError("the archive is password protected (not supported)") from error
                if mode & 0o111:
                    os.chmod(target, os.stat(target).st_mode | (mode & 0o111))
                self._set_time(target, info)
            self.done_files += 1
            self._emit_progress()
        return True

    def _extract_rar(self, path, listing, temp) -> bool:
        """Runs 'unrar x' into temp; progress from its percentage output."""
        import tempfile
        label = os.path.basename(path)
        unsafe = [n for n in listing.names if _safe_parts(n) is None]
        for name in unsafe:
            self.errors.append(f"{label}: skipped unsafe entry \u201c{name}\u201d")
        if len(unsafe) == len(listing.names):
            self.errors.append(f"{label}: the archive is empty")
            return False
        command = [UNRAR, "x", "-o-", "-y", "-p-", "-idc", "-c-"]
        exclude = None
        if unsafe:
            exclude = tempfile.NamedTemporaryFile("w", suffix=".lst", delete=False)
            exclude.write("\n".join(unsafe) + "\n")
            exclude.close()
            command.append(f"-x@{exclude.name}")
        command += ["--", path, temp + os.sep]

        base_bytes, base_files = self.done_bytes, self.done_files
        archive_bytes = sum(listing.files.values())
        output = []
        try:
            self._proc = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, env=_UNRAR_ENV,
            )
            if self.cancel_event.is_set():  # cancelled before the process existed
                self._proc.kill()
            pending = b""
            while True:
                chunk = self._proc.stdout.read1(4096)
                if not chunk:
                    break
                pending += chunk.replace(b"\b", b"\n").replace(b"\r", b"\n")
                *lines, pending = pending.split(b"\n")
                for raw in lines:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line:
                        continue
                    output.append(line)
                    self._rar_line(line, temp, base_bytes, base_files, archive_bytes)
            if pending.strip():
                output.append(pending.decode("utf-8", "replace").strip())
            code = self._proc.wait()
        finally:
            proc, self._proc = self._proc, None
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait()
            if exclude is not None:
                os.unlink(exclude.name)
        self._check()
        if code != 0:
            self.errors.append(f"{label}: {_unrar_problem(code, chr(10).join(output[-40:]))}")
            return False
        self.done_bytes = base_bytes + archive_bytes
        self.done_files = base_files + len(listing.files)
        self._emit_progress()
        return True

    def _rar_line(self, line, temp, base_bytes, base_files, archive_bytes):
        if line.startswith("Extracting ") and not line.startswith("Extracting from"):
            name = line[len("Extracting "):].strip()
            done = name.endswith(" OK")
            if done:
                name = name[:-3].strip()
            self.current = os.path.basename(name.rstrip("/"))
            self._rar_file_open = not done
            if done:
                self.done_files += 1
            self._emit_progress()
        elif line == "OK" and self._rar_file_open:
            self._rar_file_open = False
            self.done_files += 1
            self._emit_progress()
        elif line.endswith("%") and line[:-1].strip().isdigit():
            percent = min(100, int(line[:-1].strip()))
            self.done_bytes = base_bytes + archive_bytes * percent // 100
            self._emit_progress()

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
