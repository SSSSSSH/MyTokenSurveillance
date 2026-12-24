"""
Antigravity collector (STUB).

Real implementation TODO: read remaining balance/quota from Antigravity
using ANTIGRAVITY_API_KEY / ANTIGRAVITY_COOKIE (see .env.example). This
stub returns a hardcoded placeholder value for scaffolding/testing
purposes.
"""

from __future__ import annotations

from .base import CollectorResult, ok_result

SOURCE_NAME = "antigravity"


async def collect() -> CollectorResult:
    # TODO(real impl): call Antigravity's API using
    # os.environ["ANTIGRAVITY_API_KEY"] (or ANTIGRAVITY_COOKIE), parse the
    # remaining balance/quota, and return ok_result(...) / error_result(...).
    return ok_result(SOURCE_NAME, value=250.0, unit="credits", raw={"stub": True})
