#!/usr/bin/env python3
"""Checks "Show in folder" (FileManager1.ShowItems / show_items) selects and
scrolls to the file, in a new window and in a window already on that folder.

Runs its own Explorer under the test id; open it with the test screen tool:
    python3 tools/show_items_test.py          # calls show_items directly
    python3 tools/show_items_test.py --bus    # real D-Bus cold start
--bus starts a private session bus (David's own bus and Explorer are never
touched) whose only service is this script as org.freedesktop.FileManager1,
then calls ShowItems on it like the desktop portal does for Chrome's "Show in
folder": the bus starts Explorer for that call, every later request also goes
over D-Bus. Prints PASS/FAIL lines (also to ROOT/result.txt).
"""
import os
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from explorer3000 import filemanager1  # noqa: E402

DBUS = "--dbus" in sys.argv
TEST_ID = "admin.Explorer3000.test"
if DBUS:
    filemanager1.start()
    filemanager1.own()

from gi.repository import GLib  # noqa: E402

from explorer3000 import app as app_module  # noqa: E402

ROOT = "/tmp/opencode/e3k-showitems"
BIG = os.path.join(ROOT, "big")
SMALL = os.path.join(ROOT, "small")
RESULT = os.path.join(ROOT, "result.txt")
BUS_DIR = "/tmp/opencode/e3k-showitems-bus"
results = []


def fixtures():
    shutil.rmtree(ROOT, ignore_errors=True)
    os.makedirs(BIG)
    os.makedirs(SMALL)
    for i in range(3000):
        open(os.path.join(BIG, f"file{i:05d}.txt"), "w").close()
    for i in range(40):
        os.makedirs(os.path.join(BIG, f"dir{i:03d}", "sub"))
    for i in range(5):
        open(os.path.join(SMALL, f"note{i}.txt"), "w").close()


def window_on(app, folder):
    return next((w for w in app.windows() if w.path == folder), None)


def check(app, name, folder, paths):
    window = window_on(app, folder)
    if window is None:
        results.append((False, f"{name}: no window on {folder}"))
        return
    filelist = window.filelist
    selected = set(filelist.selected_paths())
    ok = selected == set(paths)
    detail = f"selected={sorted(os.path.basename(p) for p in selected)}"
    # The first wanted row must be on screen (bound and inside the viewport).
    store = filelist.store
    order = [store.get_item(i).path for i in range(store.get_n_items())]
    first = min(paths, key=lambda p: order.index(p) if p in order else len(order))
    row = filelist.row_for(first)
    visible = False
    if row is not None:
        good, bounds = row.compute_bounds(filelist.scroller)
        height = filelist.scroller.get_height()
        visible = good and bounds.get_y() >= -1 and bounds.get_y() + bounds.get_height() <= height + 1
    ok = ok and visible
    adj = filelist.scroller.get_vadjustment()
    detail += f" scroll={adj.get_value():.0f}/{adj.get_upper():.0f} mapped={filelist.view.get_mapped()}"
    results.append((ok, f"{name}: {detail} visible={visible}"))


def steps(app, call):
    """(delay ms, action) pairs, run in order."""
    target = os.path.join(BIG, "file02500.txt")
    other = os.path.join(BIG, "file00100.txt")
    fresh = os.path.join(BIG, "zz-fresh.txt")
    late = os.path.join(BIG, "zz-late.txt")
    small = os.path.join(SMALL, "note3.txt")
    state = {}
    if DBUS:
        # A second window opened by the bus-started process would not land on
        # the test screen; check plain navigation in the same window instead.
        tail = [
            (0, lambda: window_on(app, BIG).navigate(SMALL)),
            (800, lambda: results.append((
                not window_on(app, SMALL).filelist.selected_paths(), "plain navigation selects nothing"))),
        ]
    else:
        tail = [
            (0, lambda: call([small])),
            (1000, lambda: check(app, "second window while running", SMALL, [small])),
            (0, lambda: state.update(window=window_on(app, SMALL)) or state["window"].navigate(BIG)),
            (800, lambda: results.append((
                not state["window"].filelist.selected_paths(), "plain navigation selects nothing"))),
        ]
    return [
        (0, lambda: None if DBUS else call([target])),  # D-Bus: the activating call
        (1500, lambda: check(app, "new window, large folder", BIG, [target])),
        (0, lambda: call([other])),
        (1000, lambda: check(app, "existing window, same folder", BIG, [other])),
        (0, lambda: (open(fresh, "w").close(), call([fresh]))),
        (1500, lambda: check(app, "file created a moment before", BIG, [fresh])),
        (0, lambda: call([late])),
        (300, lambda: open(late, "w").close()),
        (1500, lambda: check(app, "file appears after the request", BIG, [late])),
    ] + tail


def run_steps(app, call):
    queue = steps(app, call)

    def next_step():
        if not queue:
            lines = [("PASS " if ok else "FAIL ") + text for ok, text in results]
            lines.append("ALL PASS" if all(ok for ok, _ in results) else "SOME FAILED")
            print("\n".join(lines), flush=True)
            with open(RESULT, "w") as handle:
                handle.write("\n".join(lines) + "\n")
            hold = float(os.environ.get("HOLD", "0"))
            GLib.timeout_add(int(hold * 1000), lambda: app.quit() or False)
            return False
        delay, action = queue.pop(0)

        def go():
            action()
            next_step()
            return False
        GLib.timeout_add(delay, go)
        return False
    next_step()


def show_items_over_dbus(paths):
    uris = [GLib.filename_to_uri(p, None) for p in paths]
    subprocess.Popen(["gdbus", "call", "--session", "--dest", filemanager1.NAME,
                      "--object-path", filemanager1.PATH,
                      "--method", filemanager1.NAME + ".ShowItems", str(uris), ""],
                     stdout=subprocess.DEVNULL)


def bus():
    """Private session bus whose only service is this script (--dbus)."""
    fixtures()
    services = os.path.join(BUS_DIR, "services")
    os.makedirs(services, exist_ok=True)
    with open(os.path.join(services, filemanager1.NAME + ".service"), "w") as handle:
        handle.write(f"[D-BUS Service]\nName={filemanager1.NAME}\n"
                     f"Exec={sys.executable} {os.path.abspath(__file__)} --dbus\n")
    config = os.path.join(BUS_DIR, "session.conf")
    with open(config, "w") as handle:
        handle.write(f"""<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:tmpdir=/tmp</listen>
  <servicedir>{services}</servicedir>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
""")
    target = GLib.filename_to_uri(os.path.join(BIG, "file02500.txt"), None)
    script = (f"gdbus call --session --dest {filemanager1.NAME} --object-path {filemanager1.PATH} "
              f"--method {filemanager1.NAME}.ShowItems \"['{target}']\" '' && "
              f"while [ ! -e {RESULT} ]; do sleep 0.5; done; sleep ${{HOLD:-0}}")
    started = time.time()
    code = subprocess.call(["dbus-run-session", "--config-file", config, "--", "sh", "-c", script])
    print(f"bus session ended ({code}) after {time.time() - started:.1f} s")
    with open(RESULT) as handle:
        text = handle.read()
    print(text, end="")
    return 0 if text.rstrip().endswith("ALL PASS") else 1


def main():
    if "--bus" in sys.argv:
        return bus()
    if DBUS:
        # Started by the private bus for a ShowItems call, like the shim with
        # --gapplication-service. The real app only takes the FileManager1
        # name under its own id; let it do so under the test id here.
        app_module.APP_ID = TEST_ID
        app = app_module.ExplorerApp(TEST_ID)

        def startup(application):
            GLib.idle_add(lambda: run_steps(application, show_items_over_dbus) or False)
        app.connect("startup", startup)
        app.run([sys.argv[0], "--gapplication-service"])
        return 0 if results and all(ok for ok, _ in results) else 1
    fixtures()
    app = app_module.ExplorerApp(TEST_ID)

    def startup(application):
        application.hold()
        GLib.idle_add(lambda: run_steps(application, application.show_items) or False)
    app.connect("startup", startup)
    app.connect("command-line", lambda *a: 0)
    app.run([sys.argv[0]])
    return 0 if results and all(ok for ok, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main())
