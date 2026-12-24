"""
GitHub Copilot collector (STUB).

Real implementation TODO: read remaining Copilot premium-request quota
(or seat usage) via the GitHub API using GITHUB_COPILOT_TOKEN (see
.env.example) -- e.g. GitHub's billing/usage endpoints for Copilot.
This stub returns a hardcoded placeholder value for scaffolding/testing
purposes.
"""

from __future__ import annotations

from .base import CollectorResult, ok_result

SOURCE_NAME = "github_copilot"


async def collect() -> CollectorResult:
    # TODO(real impl): call GitHub's API using
    # os.environ["GITHUB_COPILOT_TOKEN"], parse remaining premium
    # requests/quota for the current billing cycle, and return
    # ok_result(...) / error_result(...).
    return ok_result(SOURCE_NAME, value=312.0, unit="requests", raw={"stub": True})
