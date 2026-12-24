"""
APScheduler job that polls every registered collector on an interval.

`poll_all_once()` runs every collector concurrently via
`run_collector_safely` (so a hanging/erroring collector never blocks or
crashes the others) and writes each result into the shared SnapshotCache.

`start_scheduler()` wires this up as a recurring AsyncIOScheduler job and
also triggers one immediate poll at startup so the cache is warm before
the first interval elapses.
"""

from __future__ import annotations

import asyncio
import logging

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from .cache import SnapshotCache
from .collectors import COLLECTORS, run_collector_safely
from .config import POLL_INTERVAL_MINUTES

logger = logging.getLogger("mytokensurveillance.scheduler")


async def poll_all_once(cache: SnapshotCache) -> None:
    """Run every collector once, concurrently, and update the cache."""
    tasks = [run_collector_safely(source, fn) for source, fn in COLLECTORS.items()]
    results = await asyncio.gather(*tasks)
    for result in results:
        cache.update(result)
        if result.status == "ok":
            logger.info("[%s] ok: %s %s", result.source, result.value, result.unit)
        else:
            logger.warning("[%s] error: %s", result.source, result.error)


def start_scheduler(cache: SnapshotCache) -> AsyncIOScheduler:
    """Create, start, and return an AsyncIOScheduler polling every source on an interval."""
    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        poll_all_once,
        trigger="interval",
        minutes=POLL_INTERVAL_MINUTES,
        args=[cache],
        id="poll_all_collectors",
        next_run_time=None,  # first run is kicked off explicitly below, not by the trigger
        coalesce=True,
        max_instances=1,
    )
    scheduler.start()
    # Fire an immediate poll on startup so the dashboard has fresh data
    # right away instead of waiting a full interval.
    asyncio.create_task(poll_all_once(cache))
    return scheduler
