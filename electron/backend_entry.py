"""PyInstaller entry point that freezes the FastAPI backend into a standalone exe.

The Electron main process spawns the resulting ``mts-backend.exe`` with:

    HOST=127.0.0.1
    PORT=<free port picked by Electron>
    CACHE_FILE_PATH=<writable userData path>/data/snapshot_cache.json
    MTS_PARENT_WATCHDOG=1

Environment variables from the user's ``.env`` are also injected by Electron,
so the backend works even when launched as a hidden child process on a machine
that never installed Python. Running the exe directly from a terminal still
works too: it loads ``.env`` next to the exe (or in the current directory) and
defaults to 127.0.0.1:8000.

The ``frontend/`` folder is bundled inside the PyInstaller onefile archive
(``--add-data``), so ``backend/main.py`` resolves ``PROJECT_ROOT`` to the
extracted ``_MEIPASS`` directory and serves the dashboard at ``/``.
"""

from __future__ import annotations

import os
import sys
import threading


def _resolve_bundle_root() -> str:
    """Directory that contains the bundled ``backend/`` and ``frontend/`` trees."""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


BUNDLE_ROOT = _resolve_bundle_root()
if BUNDLE_ROOT not in sys.path:
    sys.path.insert(0, BUNDLE_ROOT)

# Best-effort .env loading for direct CLI launches. Electron already forwards
# the parsed .env values through the child process environment; this fallback
# only matters when the exe is started by hand (e.g. double-clicked next to a
# .env file). python-dotenv does not override variables that are already set.
from dotenv import load_dotenv  # noqa: E402

_EXE_DIR = os.path.dirname(os.path.abspath(sys.executable))
if getattr(sys, "frozen", False):
    load_dotenv(os.path.join(_EXE_DIR, ".env"))
load_dotenv()

import uvicorn  # noqa: E402

from backend.main import app  # noqa: E402


def _start_parent_watchdog() -> None:
    """Exit when Electron closes our stdin pipe (i.e. the parent process died).

    Only enabled when Electron sets ``MTS_PARENT_WATCHDOG=1``. This prevents an
    orphaned backend process if Electron crashes or is killed from Task Manager
    before it can run its own shutdown logic.
    """

    if os.environ.get("MTS_PARENT_WATCHDOG") != "1":
        return

    def _watch() -> None:
        try:
            stream = sys.stdin.buffer if sys.stdin is not None else None
            if stream is None:
                return
            while True:
                chunk = stream.read(1)
                if not chunk:
                    break
        except Exception:  # noqa: BLE001 - stdin may be closed/invalid, treat as parent gone
            pass
        os._exit(0)

    threading.Thread(target=_watch, name="mts-parent-watchdog", daemon=True).start()


def main() -> None:
    _start_parent_watchdog()

    host = os.environ.get("HOST", "127.0.0.1")
    try:
        port = int(os.environ.get("PORT", "8000"))
    except ValueError:
        port = 8000

    # uvicorn.run() serves the already-created FastAPI app. Access logs are
    # disabled to keep backend.log small; explicit refresh logs ("Refreshing
    # sources: [...]") and collector logs still go to stderr (captured by
    # Electron's log file).
    uvicorn.run(app, host=host, port=port, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
