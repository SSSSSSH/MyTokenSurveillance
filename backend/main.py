"""
MyTokenSurveillance backend.

FastAPI app exposing:
  - GET  /api/status   the latest snapshot (balance/quota/usage) for all 6
                       registered sources, read from the in-memory cache.
  - POST /api/refresh  on-demand, selective collection. Accepts an optional
                       JSON body {"sources": ["deepseek", ...]}; runs
                       collect() ONLY for those sources (all 6 when the body
                       or its `sources` list is omitted), updates the
                       in-memory cache and the on-disk snapshot for them, and
                       returns the updated full status JSON.

Polling is **client-driven**: there is no APScheduler job and the backend
never polls collectors on its own schedule. The frontend (Electron desktop
app or standalone browser dashboard) decides when and which visible sources
to refresh. On startup the backend only loads the cached snapshot from disk
so a restart still shows last-known values instantly.

Also serves the static frontend (frontend/index.html, style.css,
app.js) at "/".
"""

from __future__ import annotations

import logging
import os
from typing import List, Optional

from fastapi import Body, FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .cache import SnapshotCache
from .collectors import COLLECTORS
from .config import CACHE_FILE_PATH
from .scheduler import refresh_sources

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("mytokensurveillance.main")

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(BACKEND_DIR)
FRONTEND_DIR = os.path.join(PROJECT_ROOT, "frontend")

app = FastAPI(title="MyTokenSurveillance", description="One-page balance/quota dashboard")

cache = SnapshotCache(os.path.join(PROJECT_ROOT, CACHE_FILE_PATH))


class RefreshRequest(BaseModel):
    """Optional body for POST /api/refresh."""

    sources: Optional[List[str]] = None


@app.on_event("startup")
async def on_startup() -> None:
    cache.load()  # restore last-known values so a restart isn't a blank dashboard
    logger.info(
        "Ready (polling is client-driven via POST /api/refresh); %d collector(s) registered: %s",
        len(COLLECTORS),
        ", ".join(COLLECTORS),
    )


@app.get("/api/status")
async def get_status() -> dict:
    """
    Return the latest snapshot for every registered source, keyed by
    source name. A source missing from the cache (e.g. a cold start before
    any refresh has ever run) is simply absent from the response -- the
    frontend treats a missing card as "pending" rather than erroring.
    """
    return cache.all()


@app.post("/api/refresh")
async def post_refresh(payload: Optional[RefreshRequest] = Body(default=None)) -> dict:
    """
    Refresh (collect) ONLY the requested sources, or all registered sources
    when no body / no `sources` list is provided. An empty `sources` list
    refreshes nothing. Returns the full updated status JSON.
    """
    requested = None if payload is None else payload.sources
    await refresh_sources(cache, requested)
    return cache.all()


# --- Static frontend -------------------------------------------------------
# Mounted after the API routes so /api/status and /api/refresh above take precedence.
if os.path.isdir(FRONTEND_DIR):
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(os.path.join(FRONTEND_DIR, "index.html"))
