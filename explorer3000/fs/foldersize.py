"""Background recursive folder sizes with a persistent estimate cache.

Sizes are summed with lstat (symlinks are not followed, so a folder full of
links stays small and loops are impossible).

Two levels of knowledge:
  * verified - counted during this process; authoritative.
  * estimate - loaded from ~/.cache/explorer3000/folder-sizes.json, i.e. the
    last verified value from an earlier run. Good enough to sort by at once;
    the real count runs in the background and replaces it.
"""
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from gi.repository import GLib

CACHE_DIR = os.path.join(GLib.get_user_cache_dir(), "explorer3000")
CACHE_FILE = os.path.join(CACHE_DIR, "folder-sizes.json")
MAX_AGE = 90 * 24 * 3600


def folder_size(path: str, should_stop) -> int:
    total = 0
    stack = [path]
    while stack:
        if should_stop():
            return -1
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


class FolderSizer:
    def __init__(self, workers: int = 3):
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="e3k-size")
        self._verified: dict[str, int] = {}
        self._estimates: dict[str, list] = {}   # path -> [size, checked_at]
        self._lock = threading.Lock()
        self._pending: dict[str, list] = {}
        self._save_source = 0
        self._load()

    # ----- persistence --------------------------------------------------

    def _load(self):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return
        cutoff = time.time() - MAX_AGE
        if isinstance(data, dict):
            for path, value in data.items():
                if (isinstance(value, list) and len(value) == 2
                        and isinstance(value[0], int) and value[1] >= cutoff):
                    self._estimates[path] = value

    def _schedule_save(self):
        if self._save_source:
            return
        self._save_source = GLib.timeout_add_seconds(2, self._save)

    def _save(self):
        self._save_source = 0
        with self._lock:
            data = dict(self._estimates)
        try:
            os.makedirs(CACHE_DIR, exist_ok=True)
            tmp = CACHE_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
            os.replace(tmp, CACHE_FILE)
        except OSError:
            pass
        return False

    # ----- lookups ------------------------------------------------------

    def verified(self, path: str):
        return self._verified.get(path)

    def estimate(self, path: str):
        value = self._estimates.get(path)
        return value[0] if value else None

    def forget(self, path: str):
        """Drop verified sizes for `path`, its ancestors and its descendants.

        Estimates are kept: a stale estimate still sorts better than nothing
        and is replaced as soon as the folder is recounted.
        """
        with self._lock:
            for key in list(self._verified):
                if (path == key or path.startswith(key.rstrip("/") + "/")
                        or key.startswith(path.rstrip("/") + "/")):
                    del self._verified[key]

    # ----- counting -----------------------------------------------------

    def request(self, path: str, cancelled: threading.Event, callback):
        """callback(path, size) on the main thread; size -1 when cancelled.

        A scan keeps running as long as at least one waiter has not set
        its `cancelled` event, so re-requesting a path in flight reuses it.
        """
        size = self._verified.get(path)
        if size is not None:
            callback(path, size)
            return
        with self._lock:
            waiters = self._pending.get(path)
            if waiters is not None:
                waiters.append((cancelled, callback))
                return
            self._pending[path] = [(cancelled, callback)]
        self._pool.submit(self._work, path)

    def _abandoned(self, path) -> bool:
        with self._lock:
            waiters = self._pending.get(path, [])
            return all(event.is_set() for event, _cb in waiters)

    def _work(self, path):
        size = folder_size(path, lambda: self._abandoned(path))
        with self._lock:
            waiters = self._pending.pop(path, [])
            if size >= 0:
                self._verified[path] = size
                self._estimates[path] = [size, int(time.time())]
        GLib.idle_add(self._deliver, path, size, waiters)

    def _deliver(self, path, size, waiters):
        for event, callback in waiters:
            if not event.is_set():
                callback(path, size)
        if size >= 0:
            self._schedule_save()
        return False
