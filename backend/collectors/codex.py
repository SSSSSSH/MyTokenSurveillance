"""
Codex collector (STUB).

Real implementation TODO: read balance/quota from Codex's account/usage
API using credentials from the environment (see .env.example: CODEX_*).
This stub returns a hardcoded placeholder value so the dashboard and
scheduler can be exercised end-to-end before the real integration lands.
"""

from __future__ import annotations

from .base import CollectorResult, ok_result

SOURCE_NAME = "codex"


async def collect() -> CollectorResult:
    # TODO(real impl): call Codex's API using os.environ["CODEX_API_KEY"]
    # (or CODEX_SESSION_COOKIE), parse the remaining balance/quota, and
    # return ok_result(...) / error_result(...) accordingly.
    return ok_result(SOURCE_NAME, value=42.0, unit="USD", raw={"stub": True})
