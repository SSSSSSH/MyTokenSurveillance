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
import secrets
from typing import List, Optional
from urllib.parse import urlparse

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .cache import SnapshotCache
from .collectors import COLLECTORS
from .collectors.pty_cleanup import install_shutdown_hooks
from .config import API_LOCAL_TOKEN, CACHE_FILE_PATH
from .scheduler import refresh_sources

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("mytokensurveillance.main")

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(BACKEND_DIR)
FRONTEND_DIR = os.path.join(PROJECT_ROOT, "frontend")

app = FastAPI(title="MyTokenSurveillance", description="One-page balance/quota dashboard")

cache = SnapshotCache(os.path.join(PROJECT_ROOT, CACHE_FILE_PATH))

# Local API protection: every /api/* call must present this shared secret as
# `Authorization: Bearer <token>` or `?token=<token>`, and come from a
# localhost Host/Origin (blocks DNS-rebinding pages). Electron passes the
# value via API_LOCAL_TOKEN; standalone runs use .env or the token printed at
# startup (see on_startup below).
API_TOKEN: str = API_LOCAL_TOKEN or secrets.token_urlsafe(32)
API_TOKEN_FROM_ENV: bool = bool(API_LOCAL_TOKEN)


class RefreshRequest(BaseModel):
    """Optional body for POST /api/refresh."""

    sources: Optional[List[str]] = None


def _is_local_host_header(host_header: str) -> bool:
    """True only for `localhost`, `127.0.0.1` or `[::1]` (with optional port)."""
    host = (host_header or "").strip().lower()
    if not host:
        return False
    if host.startswith("["):
        end = host.find("]")
        if end == -1:
            return False
        name = host[1:end]
        rest = host[end + 1:]
        if rest and not rest.startswith(":"):
            return False
        return name == "::1"
    name = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    return name in ("127.0.0.1", "localhost")


def _is_allowed_origin(origin: str, host_header: str) -> bool:
    """Allow only a browser Origin that matches this localhost backend."""
    origin = (origin or "").strip().lower()
    if not origin or origin == "null":
        return False
    try:
        parsed = urlparse(origin)
    except ValueError:
        return False
    if parsed.scheme != "http":
        return False
    if (parsed.hostname or "").lower() not in ("127.0.0.1", "localhost", "::1"):
        return False
    # Same host:port as the request's Host header (same-origin dashboard).
    return parsed.netloc.lower() == (host_header or "").strip().lower()


def _presented_token(request: Request, query_token: Optional[str]) -> str:
    auth = (request.headers.get("authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return (query_token or "").strip()


async def require_local_auth(
    request: Request,
    token: Optional[str] = Query(default=None),
) -> None:
    """Enforce localhost Host/Origin and the shared-secret API token."""
    host_header = request.headers.get("host") or ""
    if not _is_local_host_header(host_header):
        raise HTTPException(status_code=403, detail="Forbidden: Host must be localhost/127.0.0.1")
    origin = request.headers.get("origin")
    if origin is not None and not _is_allowed_origin(origin, host_header):
        raise HTTPException(status_code=403, detail="Forbidden: Origin not allowed")
    presented = _presented_token(request, token)
    if not presented or not secrets.compare_digest(presented, API_TOKEN):
        raise HTTPException(
            status_code=401,
            detail="Unauthorized: missing or invalid local API token",
            headers={"WWW-Authenticate": "Bearer"},
        )


@app.on_event("startup")
async def on_startup() -> None:
    cache.load()  # restore last-known values so a restart isn't a blank dashboard
    # Reap any still-running collector PTYs/child processes on SIGINT/SIGTERM
    # and on normal interpreter exit (the Electron stdin watchdog also runs
    # cleanup_active_sessions before os._exit).
    try:
        install_shutdown_hooks()
    except Exception:  # noqa: BLE001 - never block startup on hook setup
        pass
    if API_TOKEN_FROM_ENV:
        logger.info("Local API token loaded from API_LOCAL_TOKEN / .env")
    else:
        logger.info(
            "Local API token generated for this process (use it as "
            "'Authorization: Bearer <token>' or '?token=<token>'): %s",
            API_TOKEN,
        )
    logger.info(
        "Ready (polling is client-driven via POST /api/refresh); %d collector(s) registered: %s",
        len(COLLECTORS),
        ", ".join(COLLECTORS),
    )


@app.get("/api/status", dependencies=[Depends(require_local_auth)])
async def get_status() -> dict:
    """
    Return the latest snapshot for every registered source, keyed by
    source name. A source missing from the cache (e.g. a cold start before
    any refresh has ever run) is simply absent from the response -- the
    frontend treats a missing card as "pending" rather than erroring.
    """
    return cache.all()


@app.post("/api/refresh", dependencies=[Depends(require_local_auth)])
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
