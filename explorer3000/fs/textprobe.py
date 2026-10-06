"""Decides whether a file can be shown in the built-in text viewer."""
import os

MAX_TEXT_SIZE = 2_000_000


def is_text_file(path: str) -> bool:
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > MAX_TEXT_SIZE:
            return False
        with open(path, "rb") as handle:
            chunk = handle.read(8192)
    except OSError:
        return False
    if b"\0" in chunk:
        return False
    try:
        chunk.decode("utf-8")
    except UnicodeDecodeError:
        # Might have cut a multi-byte character at the boundary.
        try:
            chunk[:-4].decode("utf-8")
        except UnicodeDecodeError:
            return False
    return True


def read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        return handle.read()
