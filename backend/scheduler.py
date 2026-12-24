"""
On-demand collector refresh (no background scheduler).

The backend no longer polls collectors on its own timer -- there is no
APScheduler job and nothing runs on a fixed interval in the server process.
Instead the client (Electron desktop app or standalone browser dashboard)
calls `POST /api/refresh` with the list of sources it wants refreshed, and
`refresh_sources()` runs ONLY those collectors concurrently via
`run_collector_safely()` (so a hanging/erroring collector never blocks or
crashes the others) and writes each result into the shared SnapshotCache.

The module keeps the historical `scheduler.py` filename so existing imports
and docs stay recognizable, but it now contains only client-triggered,
selective refresh logic.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Iterable, List, Optional

from .cache import SnapshotCache
from .collectors import COLLECTORS, run_collector_safely

logger = logging.getLogger("mytokensurveillance.refresh")

# Serialize refreshes so overlapping requests (e.g. a manual click while an
# auto-refresh is still running) cannot launch duplicate collector processes
# for the same source at the same time. Created lazily inside the running
# event loop on first use.
_refresh_lock: Optional[asyncio.Lock] = None


def _get_refresh_lock() -> asyncio.Lock:
    global _refresh_lock
    if _refresh_lock is None:
        _refresh_lock = asyncio.Lock()
    return _refresh_lock


def resolve_sources(requested: Optional[Iterable[str]]) -> List[str]:
    """
    Resolve the list of registered source names to refresh.

    - `None` (no `sources` list supplied) means "all registered sources".
    - Unknown names are logged and ignored so an outdated client cannot
      break the request; duplicates are collapsed.
    """
    if requested is None:
        return list(COLLECTORS)

    selected: List[str] = []
    seen = set()
    for raw_name in requested:
        if not isinstance(raw_name, str):
            continue
        name = raw_name.strip()
        if name in COLLECTORS:
            if name not in seen:
                selected.append(name)
                seen.add(name)
        else:
            logger.warning("Ignoring unknown source requested for refresh: %r", raw_name)
    return selected


async def refresh_sources(cache: SnapshotCache, sources: Optional[Iterable[str]] = None) -> List[str]:
    """
    Run ONLY the requested collectors and update the cache (in memory and on
    disk via `cache.update()`) for those sources.

    Returns the list of source names that were actually refreshed.
    """
    selected = resolve_sources(sources)
    if not selected:
        logger.info("Refreshing sources: [] (nothing to do)")
        return []

    async with _get_refresh_lock():
        logger.info("Refreshing sources: [%s]", ", ".join(selected))
        tasks = [run_collector_safely(source, COLLECTORS[source]) for source in selected]
        results = await asyncio.gather(*tasks)
        for result in results:
            cache.update(result)
            if result.status == "ok":
                logger.info("[%s] ok: %s %s", result.source, result.value, result.unit)
            else:
                logger.warning("[%s] error: %s", result.source, result.error)
    return selected
