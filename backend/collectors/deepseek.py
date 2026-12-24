"""
DeepSeek collector (STUB).

Real implementation TODO: read account balance from DeepSeek's billing
API using DEEPSEEK_API_KEY (see .env.example). This stub returns a
hardcoded placeholder value for scaffolding/testing purposes.
"""

from __future__ import annotations

from .base import CollectorResult, ok_result

SOURCE_NAME = "deepseek"


async def collect() -> CollectorResult:
    # TODO(real impl): call DeepSeek's API using os.environ["DEEPSEEK_API_KEY"],
    # parse the remaining balance, and return ok_result(...) / error_result(...).
    return ok_result(SOURCE_NAME, value=15.75, unit="USD", raw={"stub": True})
