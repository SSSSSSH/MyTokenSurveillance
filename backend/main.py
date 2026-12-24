"""
MyTokenSurveillance backend.

FastAPI app exposing a single read endpoint, GET /api/status, that
returns the latest snapshot (balance/quota/usage) for all 6 registered
sources. An APScheduler job polls every collector in `collectors/`
every POLL_INTERVAL_MINUTES and keeps an in-memory cache (mirrored to a
JSON file on disk) up to date; this endpoint just reads that cache, so
it is always instant regardless of how slow a given provider API is.

Also serves the static frontend (frontend/index.html, style.css,
app.js) at "/".
"""

from __future__ import annotations

import logging
import os

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .cache import SnapshotCache
from .collectors import COLLECTORS
from .config import CACHE_FILE_PATH
from .scheduler import start_scheduler

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("mytokensurveillance.main")

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(BACKEND_DIR)
FRONTEND_DIR = os.path.join(PROJECT_ROOT, "frontend")

app = FastAPI(title="MyTokenSurveillance", description="One-page balance/quota dashboard")

cache = SnapshotCache(os.path.join(PROJECT_ROOT, CACHE_FILE_PATH))


@app.on_event("startup")
async def on_startup() -> None:
    cache.load()  # restore last-known values so a restart isn't a blank dashboard
    start_scheduler(cache)
    logger.info("Started scheduler with %d collector(s): %s", len(COLLECTORS), ", ".join(COLLECTORS))


@app.get("/api/status")
async def get_status() -> dict:
    """
    Return the latest snapshot for every registered source, keyed by
    source name. A source missing from the cache (e.g. the very first
    moment after a cold start, before the initial poll completes) is
    simply absent from the response -- the frontend treats a missing
    card as "pending" rather than erroring.
    """
    return cache.all()


# --- Static frontend -------------------------------------------------------
# Mounted after the API routes so /api/status above takes precedence.
if os.path.isdir(FRONTEND_DIR):
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(os.path.join(FRONTEND_DIR, "index.html"))
