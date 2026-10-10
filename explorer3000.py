#!/usr/bin/env python3
"""Explorer 3000 - a mouse-first file manager for Omarchy."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from explorer3000 import filemanager1  # noqa: E402

# Must be up before GTK is imported (see filemanager1.py); when the session bus
# started us for this name, claim it right away.
filemanager1.start()
if "--gapplication-service" in sys.argv:
    filemanager1.own()

from explorer3000.app import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
