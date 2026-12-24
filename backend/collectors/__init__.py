"""
Collector registry.

To add a new source:
  1. Create `backend/collectors/<name>.py` exposing:
       SOURCE_NAME = "<name>"
       async def collect() -> CollectorResult: ...
     (see `base.py` for the full interface contract and
     `codex.py`/`deepseek.py`/etc for worked examples).
  2. Import it below and add it to COLLECTORS.

Nothing else needs to change -- the on-demand refresh helper and the
/api/refresh endpoint iterate over COLLECTORS automatically, and a failing
collector only affects its own entry (see `run_collector_safely`).
"""

from __future__ import annotations

from typing import Awaitable, Callable, Dict

from . import antigravity, codex, deepseek, github_copilot, tuziapi, vpn_traffic
from .base import CollectorResult, error_result

# Ordered mapping of source name -> its async collect() function.
# This order is also the display order the frontend falls back to.
COLLECTORS: Dict[str, Callable[[], Awaitable[CollectorResult]]] = {
    codex.SOURCE_NAME: codex.collect,
    deepseek.SOURCE_NAME: deepseek.collect,
    tuziapi.SOURCE_NAME: tuziapi.collect,
    antigravity.SOURCE_NAME: antigravity.collect,
    github_copilot.SOURCE_NAME: github_copilot.collect,
    vpn_traffic.SOURCE_NAME: vpn_traffic.collect,
}


async def run_collector_safely(source: str, collect_fn: Callable[[], Awaitable[CollectorResult]]) -> CollectorResult:
    """
    Run a single collector, guaranteeing a CollectorResult comes back even
    if the collector itself raises or returns something malformed. This is
    the safety net that keeps one broken source from ever crashing the
    polling job or taking down the other 5 cards.
    """
    try:
        result = await collect_fn()
    except Exception as exc:  # noqa: BLE001 - intentionally broad: any collector bug lands here
        return error_result(source, unit="", error=f"collector raised: {exc}")

    if not isinstance(result, CollectorResult):
        return error_result(
            source,
            unit="",
            error=f"collector returned {type(result).__name__}, expected CollectorResult",
        )

    return result
