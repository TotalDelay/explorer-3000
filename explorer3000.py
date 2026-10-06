#!/usr/bin/env python3
"""Explorer 3000 - a mouse-first file manager for Omarchy."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from explorer3000.app import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
