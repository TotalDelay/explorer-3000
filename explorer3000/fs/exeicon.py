"""Real icons for Windows programs (.exe).

Reads the program's own icon out of its resources (the same one Windows
shows), without running it and without reading the whole file - installers
can be gigabytes. Results are cached as PNGs keyed by path + size + date, so
a folder full of programs is parsed once; programs without an icon are
remembered too, so they are not re-read on every visit.
"""
import hashlib
import io
import os
import struct
import threading
from concurrent.futures import ThreadPoolExecutor

from gi.repository import Gio, GLib

CACHE_DIR = os.path.expanduser("~/.cache/explorer3000/exe-icons")
SIZE = 64
RT_ICON = 3
RT_GROUP_ICON = 14

_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="exeicon")
_lock = threading.Lock()
_pending: set[str] = set()


def is_exe(name: str) -> bool:
    return name.lower().endswith(".exe")


def _key(path: str) -> str | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    raw = f"{path}\0{st.st_size}\0{st.st_mtime_ns}".encode()
    return os.path.join(CACHE_DIR, hashlib.sha1(raw).hexdigest())


def cached(path: str):
    """(known, Gio.Icon|None): known=False means it still has to be read."""
    key = _key(path)
    if key is None:
        return True, None
    if os.path.exists(key + ".png"):
        return True, Gio.FileIcon.new(Gio.File.new_for_path(key + ".png"))
    if os.path.exists(key + ".none"):
        return True, None
    return False, None


def request(path: str, callback):
    """Reads the icon in the background; callback(icon) on the main thread,
    only when an icon was found."""
    with _lock:
        if path in _pending:
            return
        _pending.add(path)

    def work():
        icon_path = None
        try:
            icon_path = _extract_to_cache(path)
        except Exception:
            icon_path = None
        finally:
            with _lock:
                _pending.discard(path)
        if icon_path:
            GLib.idle_add(lambda: (callback(Gio.FileIcon.new(Gio.File.new_for_path(icon_path))), False)[1])

    _pool.submit(work)


def _extract_to_cache(path: str) -> str | None:
    key = _key(path)
    if key is None:
        return None
    os.makedirs(CACHE_DIR, exist_ok=True)
    try:
        png = render(path)
    except Exception:
        png = None
    if png is None:
        open(key + ".none", "w").close()
        return None
    tmp = key + ".tmp"
    with open(tmp, "wb") as f:
        f.write(png)
    os.replace(tmp, key + ".png")
    return key + ".png"


def render(path: str) -> bytes | None:
    """PNG bytes of the program's main icon at SIZE px, or None."""
    from PIL import Image
    data = icon_image(path)
    if data is None:
        return None
    image = Image.open(io.BytesIO(data))
    if getattr(image, "format", "") == "ICO":
        image.size = max(image.ico.sizes())
    image = image.convert("RGBA")
    if image.size != (SIZE, SIZE):
        image = image.resize((SIZE, SIZE), Image.LANCZOS)
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


# ----- PE resource reading ----------------------------------------------

def icon_image(path: str) -> bytes | None:
    """Best image of the first icon group: PNG bytes, or a one-image .ico."""
    with open(path, "rb") as f:
        pe = _Pe(f)
        groups = pe.resources(RT_GROUP_ICON)
        if not groups:
            return None
        group = pe.read_rva(*groups[0][1])
        _reserved, kind, count = struct.unpack_from("<HHH", group, 0)
        if kind != 1 or count == 0:
            return None
        icons = dict(pe.resources(RT_ICON))
        best = None
        for i in range(count):
            w, h, colors, _r, planes, bits, size, icon_id = struct.unpack_from("<BBBBHHIH", group, 6 + 14 * i)
            if icon_id not in icons:
                continue
            score = ((w or 256), bits)
            if best is None or score > best[0]:
                best = (score, (w, h, colors, planes, bits, icon_id))
        if best is None:
            return None
        w, h, colors, planes, bits, icon_id = best[1]
        raw = pe.read_rva(*icons[icon_id])
    if raw.startswith(b"\x89PNG"):
        return raw
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", w, h, colors, 0, planes, bits, len(raw), 6 + 16)
    return header + entry + raw


class _Pe:
    MAX_RESOURCE = 16 * 1024 * 1024

    def __init__(self, f):
        self.f = f
        if self._read(0, 2) != b"MZ":
            raise ValueError("not a PE file")
        (pe_off,) = struct.unpack("<I", self._read(0x3C, 4))
        if self._read(pe_off, 4) != b"PE\0\0":
            raise ValueError("not a PE file")
        coff = self._read(pe_off + 4, 20)
        sections, opt_size = struct.unpack_from("<H", coff, 2)[0], struct.unpack_from("<H", coff, 16)[0]
        opt_off = pe_off + 24
        opt = self._read(opt_off, opt_size)
        (magic,) = struct.unpack_from("<H", opt, 0)
        dirs = 96 if magic == 0x10B else 112
        self.rsrc_rva, _size = struct.unpack_from("<II", opt, dirs + 8 * 2)
        self.sections = []
        table = self._read(opt_off + opt_size, 40 * sections)
        for i in range(sections):
            vsize, vaddr, rawsize, rawptr = struct.unpack_from("<IIII", table, 40 * i + 8)
            self.sections.append((vaddr, max(vsize, rawsize), rawptr))

    def _read(self, offset, size):
        self.f.seek(offset)
        data = self.f.read(size)
        if len(data) != size:
            raise ValueError("truncated")
        return data

    def _offset(self, rva):
        for vaddr, size, rawptr in self.sections:
            if vaddr <= rva < vaddr + size:
                return rva - vaddr + rawptr
        raise ValueError("bad address")

    def read_rva(self, rva, size):
        if size > self.MAX_RESOURCE:
            raise ValueError("resource too large")
        return self._read(self._offset(rva), size)

    def _dir(self, offset):
        """[(id_or_None, is_dir, child_offset)] of a resource directory."""
        head = self.read_rva(self.rsrc_rva + offset, 16)
        named, ids = struct.unpack_from("<HH", head, 12)
        body = self.read_rva(self.rsrc_rva + offset + 16, 8 * (named + ids))
        out = []
        for i in range(named + ids):
            name, child = struct.unpack_from("<II", body, 8 * i)
            ident = None if name & 0x80000000 else name
            out.append((ident, bool(child & 0x80000000), child & 0x7FFFFFFF))
        return out

    def resources(self, kind):
        """[(id, (rva, size))] of every resource of one type (first language)."""
        if not self.rsrc_rva:
            return []
        found = []
        for ident, is_dir, child in self._dir(0):
            if ident != kind or not is_dir:
                continue
            for res_id, res_is_dir, res_child in self._dir(child):
                offset = res_child
                while res_is_dir:  # language level
                    langs = self._dir(offset)
                    if not langs:
                        break
                    _lang, res_is_dir, offset = langs[0]
                if res_is_dir:
                    continue
                rva, size = struct.unpack("<II", self.read_rva(self.rsrc_rva + offset, 8))
                found.append((res_id, (rva, size)))
        return found
