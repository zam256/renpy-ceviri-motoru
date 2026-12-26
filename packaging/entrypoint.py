"""PyInstaller çapraz platform giriş noktası."""

from __future__ import annotations

import multiprocessing
import sys

from renpy_tr.cli import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
