"""
TuziAPI collector (STUB).

Real implementation TODO: read remaining balance/quota from TuziAPI
using TUZIAPI_API_KEY (see .env.example). This stub returns a hardcoded
placeholder value for scaffolding/testing purposes.
"""

from __future__ import annotations

from .base import CollectorResult, ok_result

SOURCE_NAME = "tuziapi"


async def collect() -> CollectorResult:
    # TODO(real impl): call TuziAPI's balance endpoint using
    # os.environ["TUZIAPI_API_KEY"], parse the remaining balance, and
    # return ok_result(...) / error_result(...).
    return ok_result(SOURCE_NAME, value=88.2, unit="USD", raw={"stub": True})
