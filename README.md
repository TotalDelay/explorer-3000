# Explorer 3000

A mouse-first file manager for Linux (Omarchy / Hyprland), written in Python with GTK 4.

I wanted a file manager that does the everyday things in one click and fits the desktop's theme, so I built one.

## Features
- File list with name, size, date and type columns; sort by any of them, including file type.
- Pinned folders: drag any folder onto the sidebar to pin it.
- Copy and move in the background, trash, new file and folder, inline rename, folder sizes.
- Extract zip and rar from the right-click menu, always into a folder named after the archive; asks for the password
  of protected archives.
- Descriptions for files and folders, kept in a hidden `.descriptions.json` that travels with the folder.
- Windows programs (.exe) shown with their own icon, read from the file's resources without running it.
- Answers `org.freedesktop.FileManager1`, so a browser's "Show in folder" opens here with the file selected.
- **AI file search**: describe what you are looking for; short read-only Claude Code runs (Glob, Grep, Read) search
  step by step and return a list you can open, drag or jump to.
- Optional extras: a shared folder synced with another PC through a sync command you provide
  (`EXPLORER3000_SHARE_CLI`, default `~/.local/bin/share-sync`), and "Send to iPhone" when the Phone Bridge tool is
  installed.
- Follows the desktop theme live.

## Tech
Python 3, PyGObject (GTK 4), D-Bus. The AI search uses the `claude` CLI.

## Run
```
python3 explorer3000.py [folder]
```
Needs GTK 4 and PyGObject. For drive mounting, see `tools/50-explorer3000-drives.rules`.

## Checks
- `tools/show_items_test.py [--bus]`: "Show in folder" over a private D-Bus.
- `tools/smoke.py`: drives a real window and saves screenshots (needs Hyprland and `grim`; expects the checkout at
  `~/explorer3000`).


## Licence
MIT, see `LICENSE`.

By [David Grubešić](https://github.com/DavidGrubesic).
