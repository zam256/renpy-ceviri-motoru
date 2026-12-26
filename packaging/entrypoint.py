"""PyInstaller çapraz platform giriş noktası."""

from __future__ import annotations

import multiprocessing
import sys

from renpy_tr.cli import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    for _stream in (sys.stdout, sys.stderr):
        _reconf = getattr(_stream, "reconfigure", None)
        if callable(_reconf):
            try:
                _reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass
    sys.exit(main())
