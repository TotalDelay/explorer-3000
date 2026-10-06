"""Scripted smoke test: drives a real window on the desktop and screenshots.

Usage: python3 tools/smoke.py   (needs a running Hyprland session and grim)
Prepares /tmp/opencode/e3ktest, then navigates, cuts/pastes, trashes and
creates a folder, printing True/False checks and saving PNGs under
/tmp/opencode/. Drag and drop is not covered (no pointer synthesis).
"""
import os, sys, subprocess
sys.path.insert(0, os.path.expanduser("~/explorer3000"))
import gi; gi.require_version("Gtk","4.0")
from gi.repository import GLib, Gtk
from explorer3000.app import ExplorerApp
T="/tmp/opencode/e3ktest"
import shutil
shutil.rmtree(T, ignore_errors=True)
os.makedirs(T+"/sub"); os.makedirs(T+"/dest")
open(T+"/notes.txt","w").write("hello world\nline two\n")
open(T+"/dest/notes.txt","w").write("other\n")
open(T+"/dest/notes (copy).txt","w").write("other\n")
shutil.copy(os.path.expanduser("~/explorer3000/explorer3000/window.py"), T)
open(T+"/big.bin","wb").write(os.urandom(3_000_000))
def shot(name): subprocess.run(["grim", f"/tmp/opencode/e3k_{name}.png"])
# Test windows use their own app id so they never join a running instance,
# and a temporary Hyprland rule (gone on the next `hyprctl reload`) parks them
# on workspace 2 out of the user's way.
TEST_ID = "admin.Explorer3000.test"
subprocess.run(["hyprctl", "eval", f'hl.window_rule({{ match = {{ class = "{TEST_ID}" }}, workspace = "2 silent" }})'],
               capture_output=True)
app = ExplorerApp(TEST_ID); steps=[]
def step(d,f): steps.append((d,f))
def run():
    t=0
    for d,f in steps:
        t+=d; GLib.timeout_add(t, lambda f=f:(f(),False)[1])
def w(): return app.windows()[0]
step(1200, lambda: w().navigate(T+"/sub"))
step(300, lambda: print("path:", w().path, "back:", w().back_stack))
step(200, lambda: w().go_back())
step(300, lambda: print("after back:", w().path, "fwd:", w().forward_stack))
step(200, lambda: (w().filelist.select_paths([T+"/window.py"]), w()._copy_selected(cut=True)))
step(200, lambda: w().navigate(T+"/dest"))
step(300, lambda: w().paste())
step(1200, lambda: print("moved:", os.path.exists(T+"/dest/window.py"), not os.path.exists(T+"/window.py")))
step(200, lambda: (w().filelist.select_paths([T+"/dest/notes (copy).txt"]), w()._trash_selected()))
step(600, lambda: shot("trashdlg"))
step(200, lambda: [x for x in Gtk.Window.list_toplevels() if x.get_title()=="Move to trash?"][0]._answer("ok"))
step(600, lambda: shot("notrash"))
step(200, lambda: [x for x in Gtk.Window.list_toplevels() if x.get_title()=="No trash here"][0]._answer("ok"))
step(800, lambda: print("trashed:", not os.path.exists(T+"/dest/notes (copy).txt")))
step(200, lambda: (w().navigate(T), w().start_transfer([T+"/dest/window.py"], T, move=True)))
step(800, lambda: w()._new_folder())
step(600, lambda: shot("newfolder"))
step(200, lambda: [x for x in Gtk.Window.list_toplevels() if x.get_title()=="New folder"][0]._answer("ok"))
step(600, lambda: print("newfolder:", os.path.isdir(T+"/dest/New folder"), "selected:", w().filelist.selected_paths()))
step(200, lambda: app.quit())
GLib.timeout_add(500, lambda:(run(),False)[1])
app.run(["x",T])
