"""AI file search: runs Claude Haiku headless through the Claude Code CLI.

The agent only gets read-only tools (Glob, Grep, Read) and a short system
prompt of its own. The search widens step by step, one short agent run per
scope: the folder David is in, then the root of the place he is in (home
folder or the disk's mount point), then every main disk. The next scope is
only searched when the current one found nothing convincing; the program
enforces that, since a small model tends to keep wandering. Each hit comes
back as one machine-readable line, `RESULT: <relevance> | <path> | <reason>`,
parsed from the stream as it arrives.

`AgentSearch` runs on a worker thread and reports back on the GTK main loop
through `on_event(search, kind, data)`:
    "scope"    (stage_index, paths)          now searching this scope
    "result"   {"path", "score", "reason"}   (only paths that exist)
    "finished" {"error": str|None, "seconds": float, "cancelled": bool,
                "timed_out": bool (a scope ran out of time)}
"""
import json
import os
import shutil
import signal
import subprocess
import threading
import time

from gi.repository import GLib

from . import mounts as mounts_mod

HOME = os.path.expanduser("~")
CLAUDE_FALLBACK = os.path.join(HOME, ".local/share/mise/installs/claude/latest/claude")
MAX_TURNS = 14          # per scope
STAGE_SECONDS = (45, 75, 75)  # time limit per scope (folder, place root, all disks)
JUNK = {"node_modules", "__pycache__", "venv", "Trash", "$RECYCLE.BIN", "System Volume Information",
        "AppData", "snap", "go", "miniconda3", "anaconda3"}
GOOD_ENOUGH = 8         # a hit this relevant: do not widen further
TOOLS = "Glob,Grep,Read"

SYSTEM_PROMPT = """You are the file search agent inside Explorer 3000, David's file manager on Linux.
Your only job: find the files (or folders) David describes, inside the folders you are given, and report them. You are read-only: you can only look (Glob, Grep, Read). Never try to change anything, never ask questions, never chat.

How to search, in this order:
1. Names: Glob for the key words in file names, e.g. pattern `**/*gemini*`. Glob is case-sensitive, so also try the Capitalised word (`**/*Gemini*`).
2. Contents: Grep for the key word itself as a plain, simple pattern (e.g. `gemini`). ALWAYS set "-i": true (Grep is case-sensitive otherwise), output_mode "files_with_matches", and a glob filter for likely file types, e.g. "*.{md,txt,json,html}" for notes, chats and transcripts. No anchors like ^ and no complicated regex: files often have formatting such as **bold** around words.
3. Confirm: names often say nothing (e.g. "notes_0412.md"), so Read the first 40 lines (limit 40) of the promising candidates from steps 1 and 2 and check what they really are (for example, a chat transcript really has turns between a person and the assistant; a document that only mentions the word is not one).
- Search only inside the folders you are given; always pass one of them (or a folder below it) as the absolute `path` of Glob and Grep.
- Skip caches and junk: .git, node_modules, .venv, venv, __pycache__, .cache, Trash, browser profiles, build output.
- Be quick: make independent tool calls together in one reply (all the Globs at once, then the Greps, then the Reads), and stop as soon as you have good matches.

Output format (strict, read by a program):
- The moment a Read (or a clear file name) confirms a match, write its line right away, before any further tool call:
  RESULT: <relevance 1-10> | <absolute path> | <why it matches, at most 12 words>
- Relevance 8-10 only for files you confirmed are what David asked for. Only report paths a tool showed you. At most 15 results.
- When finished write the line DONE. If nothing matches, just write DONE. No other prose.

Example:
David's request: my notes about the boat trip
-> Glob **/*boat*, Glob **/*Boat*, Grep "boat" (-i, *.{md,txt}), Read the 2 candidates
RESULT: 9 | /home/david/notes/n_0703.md | Notes about the July boat trip to Hvar
DONE"""


def find_claude() -> str | None:
    found = shutil.which("claude")
    if found:
        return found
    return CLAUDE_FALLBACK if os.access(CLAUDE_FALLBACK, os.X_OK) else None


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _mount_point(path: str) -> str:
    path = os.path.realpath(path)
    while not os.path.ismount(path) and path != "/":
        path = os.path.dirname(path)
    return path


def place_root(path: str) -> str:
    """Home folder when under it, unless the path is on another disk mounted
    inside it (e.g. ~/New pog); otherwise the mount point of its disk."""
    mount = _mount_point(path)
    if _inside(path, HOME):
        return mount if _inside(mount, HOME) and mount != HOME else HOME
    return mount


def storage_disks() -> list[str]:
    """Mounted storage disks (call on the main thread: uses Gio)."""
    paths = []
    try:
        rows = mounts_mod.mounts()
    except Exception:
        rows = []
    for row in rows:
        path = row.get("path")
        if not path or not os.path.isdir(path) or path.startswith(("/boot", "/efi")):
            continue
        # A Windows install: only its users' files are worth searching.
        if os.path.isdir(os.path.join(path, mounts_mod.WINDOWS_MARKER)):
            path = os.path.join(path, "Users")
            if not os.path.isdir(path):
                continue
        paths.append(path)
    return paths


def scopes_for(folder: str) -> list[list[str]]:
    """The widening stages, each a list of folders; a folder appears once."""
    stages = [[folder], [place_root(folder)], [HOME] + storage_disks()]
    result, seen = [], set()
    for stage in stages:
        fresh = [p for p in dict.fromkeys(stage) if p not in seen and os.path.isdir(p)]
        seen.update(fresh)
        if fresh:
            result.append(fresh)
    return result


def build_prompt(query: str, stages: list[list[str]], index: int,
                 folder: str = "", big: frozenset = frozenset()) -> str:
    """The task for one scope. `big` are roots too large to Grep whole
    (home folder, storage disks): the agent gets their top folders to aim at."""
    stage = stages[index]
    lines = [f"David's request: {query.strip()}", "",
             "Search inside: " + "; ".join(stage)]
    if index == 0:
        lines.append("(the folder David is in, and everything below it)")
    later = [p for s in stages[index + 1:] for p in s
             if any(_inside(p, root) and p != root for root in stage)]
    earlier = [p for s in stages[:index] for p in s
               if any(_inside(p, root) for root in stage)]
    if earlier:
        lines.append("Already searched, skip: " + "; ".join(earlier))
    if later:
        lines.append("Other disks inside it, skip for now: " + "; ".join(later))
    near = os.path.dirname(folder)
    if index and folder and any(_inside(near, root) and near != root for root in stage):
        lines.append(f"David is in {folder}: look close to it first ({near} and below), then wider.")
    wide = [root for root in stage if index and root in big]
    for root in wide:
        names = [n for n in overview(root) if os.path.join(root, n) not in later + earlier]
        if names:
            lines.append(f"Folders in {root}: " + ", ".join(names))
    if wide:
        lines.append("This is a big area: Glob names over the whole folder, but Grep contents only inside "
                     "the few folders listed above where such files are likely, never over the whole folder. "
                     "Hidden folders (starting with a dot) are app data: skip them unless the request is about apps.")
    lines += ["", "Report each hit as a RESULT line, then DONE."]
    return "\n".join(lines)


def overview(root: str, limit: int = 60) -> list[str]:
    """The visible folders directly in a scope root, for the agent to aim at."""
    try:
        names = sorted((e.name for e in os.scandir(root)
                        if not e.name.startswith((".", "$")) and e.name not in JUNK
                        and e.is_dir(follow_symlinks=False)), key=str.lower)
    except OSError:
        return []
    return names[:limit]


def parse_result_line(line: str, cwd: str):
    """`RESULT: 9 | /path | reason` -> dict, or None."""
    line = line.strip().lstrip("-*• ").strip()
    if not line.upper().startswith("RESULT:"):
        return None
    parts = [p.strip() for p in line[7:].split("|")]
    score = 5.0
    if len(parts) >= 2:
        try:
            score = float(parts[0])
            parts = parts[1:]
        except ValueError:
            pass
    if not parts or not parts[0]:
        return None
    if len(parts) >= 2:
        path, reason = " | ".join(parts[:-1]), parts[-1]
    else:
        path, reason = parts[0], ""
    path = path.strip().strip("`'\"")
    if not path:
        return None
    path = os.path.normpath(os.path.join(cwd, os.path.expanduser(path)))
    return {"path": path, "score": score, "reason": reason}


class AgentSearch:
    def __init__(self, query: str, folder: str, on_event):
        self.query = query
        self.folder = folder
        self.on_event = on_event
        self.stages = scopes_for(folder)
        self.big = frozenset([HOME] + storage_disks())  # Gio: built here, on the main thread
        self.stage = 0
        self.process: subprocess.Popen | None = None
        self.cancelled = False
        self.done = False
        self.started = 0.0
        self._seen: set[str] = set()
        self._best = 0.0
        self._lock = threading.Lock()
        self._log = None
        self.timed_out = False
        self.any_timed_out = False

    def command(self, binary: str, index: int) -> list[str]:
        cmd = [
            binary, "-p",
            "--model", "haiku",
            "--effort", "low",
            "--safe-mode",
            "--system-prompt", SYSTEM_PROMPT,
            "--tools", TOOLS,
            "--allowedTools", TOOLS,
            "--permission-mode", "dontAsk",
            "--output-format", "stream-json", "--verbose",
            "--no-session-persistence",
            "--strict-mcp-config",
            "--disable-slash-commands",
            "--setting-sources", "",
            "--max-turns", str(MAX_TURNS),
        ]
        for path in self.stages[index]:
            cmd += ["--add-dir", path]
        cmd += ["--", build_prompt(self.query, self.stages, index, self.folder, self.big)]
        return cmd

    def start(self):
        self.started = time.monotonic()
        binary = find_claude()
        if binary is None:
            self._finish("Claude Code is not installed on this PC.")
            return
        threading.Thread(target=self._run, args=(binary,), daemon=True).start()

    def cancel(self):
        with self._lock:
            self.cancelled = True
            process = self.process
        if process is not None and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except OSError:
                pass

    # ----- worker thread -------------------------------------------------

    def _run(self, binary):
        self._log = _open_log()
        error = None
        for index in range(len(self.stages)):
            if self.cancelled:
                break
            self.stage = index
            if index:
                self._emit("scope", (index, self.stages[index]))
            error = self._run_stage(binary, index)
            if error or self._best >= GOOD_ENOUGH:
                break
        if self._log is not None:
            self._log.close()
        self._finish(None if self.cancelled else error)

    def _run_stage(self, binary, index) -> str | None:
        """One agent run on one scope; returns an error message or None."""
        env = dict(os.environ)
        env.pop("CLAUDECODE", None)  # not a nested session of whoever started us
        cwd = self.folder if index == 0 else self.stages[index][0]
        try:
            with self._lock:
                if self.cancelled:
                    return None
                self.process = subprocess.Popen(
                    self.command(binary, index), cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", errors="replace",
                    start_new_session=True,
                )
        except OSError as error:
            return f"Could not start Claude: {error.strerror or error}"
        process = self.process
        timer = threading.Timer(STAGE_SECONDS[min(index, len(STAGE_SECONDS) - 1)],
                                self._time_up, args=(process,))
        timer.daemon = True
        timer.start()
        stderr_tail: list[str] = []

        def drain():
            for line in process.stderr:
                stderr_tail.append(line.strip())
                del stderr_tail[:-5]
        threading.Thread(target=drain, daemon=True).start()

        error = None
        got_result = False
        for raw in process.stdout:
            if self._log is not None:
                self._log.write(raw)
                self._log.flush()
            raw = raw.strip()
            if not raw.startswith("{"):
                continue
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            kind = event.get("type")
            if kind == "assistant":
                for block in (event.get("message") or {}).get("content") or []:
                    if block.get("type") == "text":
                        self._text(block.get("text") or "", cwd)
            elif kind == "result":
                got_result = True
                text = event.get("result") or ""
                text = text if isinstance(text, str) else ""
                self._text(text, cwd)
                subtype = event.get("subtype") or ""
                if event.get("is_error") and subtype != "error_max_turns":
                    error = _friendly_error(text, subtype)
        process.wait()
        timer.cancel()
        if self.cancelled:
            return None
        if self.timed_out:
            self.timed_out = False
            return None  # out of time for this scope: what was found stands
        if not got_result and error is None and process.returncode:
            error = _friendly_error(" ".join(stderr_tail), "")
        return error

    def _time_up(self, process):
        if process.poll() is None:
            self.timed_out = True
            self.any_timed_out = True
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except OSError:
                pass

    def _text(self, text: str, cwd: str):
        for line in text.splitlines():
            hit = parse_result_line(line.strip().strip("*_` "), cwd)
            if hit is None or hit["path"] in self._seen:
                continue
            if not os.path.exists(hit["path"]):
                continue
            self._seen.add(hit["path"])
            self._best = max(self._best, hit["score"])
            self._emit("result", hit)

    def _finish(self, error):
        if self.done:
            return
        self.done = True
        self._emit("finished", {"error": error, "seconds": time.monotonic() - self.started,
                                "cancelled": self.cancelled, "timed_out": self.any_timed_out})

    def _emit(self, kind, data):
        def deliver():
            if not self.cancelled or kind == "finished":
                self.on_event(self, kind, data)
            return False
        GLib.idle_add(deliver)


# Outside every search scope, so a search never finds its own log.
LOG_FILE = os.path.join(GLib.get_user_runtime_dir(), "explorer3000-last-search.jsonl")


def _open_log():
    """The raw stream of the latest search is kept for troubleshooting."""
    path = os.environ.get("E3K_SEARCH_LOG") or LOG_FILE
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        return open(path, "w", encoding="utf-8")  # one search = all its scopes
    except OSError:
        return None


def _friendly_error(text: str, subtype: str) -> str:
    low = text.lower()
    if "login" in low or "logged in" in low or "api key" in low or "authenticat" in low:
        return "Claude is not logged in on this PC."
    if "rate limit" in low or "usage limit" in low or "limit reached" in low:
        return "Claude's usage limit is reached; try again later."
    text = " ".join(text.split())
    if not text:
        return f"The search agent stopped ({subtype or 'unknown error'})."
    return text[:160]
