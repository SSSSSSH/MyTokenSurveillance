"""
App-wide configuration, read from environment variables (loaded from a
.env file in the project root via python-dotenv, see main.py).

Per-collector credentials (API keys/cookies) are read directly by each
collector module from `os.environ` -- see `.env.example` for the full
list of variables reserved for each source.

Note: there is no backend polling interval setting anymore. The backend
does not poll on its own schedule; refresh timing and which sources to
refresh are controlled by the client (Electron settings / browser
localStorage -> POST /api/refresh).
"""

from __future__ import annotations

import os

from dotenv import load_dotenv

# Load the .env file (if present) before anything reads os.environ.
load_dotenv()


def _get_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


# Where the on-disk snapshot cache JSON file lives. Relative paths are
# resolved relative to the project root (the working directory uvicorn
# is started from).
CACHE_FILE_PATH: str = os.environ.get("CACHE_FILE_PATH", "data/snapshot_cache.json")

# Host/port for uvicorn when run via the start scripts.
HOST: str = os.environ.get("HOST", "127.0.0.1")
PORT: int = _get_int("PORT", 8000)

# Shared-secret token protecting the local API (/api/status, /api/refresh).
# The Electron main process generates one (or reuses this value from .env)
# and passes it to the backend via the child-process environment. When empty
# in standalone mode, the backend generates a random token at startup and
# prints it to the terminal/log; see backend/main.py.
API_LOCAL_TOKEN: str = (os.environ.get("API_LOCAL_TOKEN") or "").strip()
