"""
GitHub Copilot collector.

RESEARCH FINDING (2026-12-24): GitHub does not expose any REST API that
lets an individual/personal account read its own Copilot premium-request
quota or usage. The only documented Copilot usage/billing REST endpoints
(`GET /orgs/{org}/copilot/metrics/...` and
`GET /enterprises/{enterprise}/copilot/metrics/...`, see
https://docs.github.com/en/rest/copilot/copilot-usage) are organization-
and enterprise-scoped: they report aggregate usage across all seats and
require an org owner / billing manager / enterprise admin token with the
`read:org` or `manage_billing:copilot` scope. None of them accept a
"show me my own remaining premium requests" query, and there is no
`/user/copilot...` equivalent. For an Individual/Pro personal
subscription, remaining premium-request quota is currently only visible
in the GitHub web UI (https://github.com/settings/billing) and in IDE
Copilot usage indicators -- not via any public API. (Multiple open
GitHub Community discussions ask for this as a missing feature.)

Since this dashboard monitors a personal account (not an org admin
panel), there is no genuine per-user endpoint to call here. Per the
collector contract in base.py ("never raise; return error_result on
failure; never fabricate data"), this collector returns a clear
error_result() rather than inventing a number or silently keeping the
old stub value.

TODO(real impl): if GitHub ever ships a personal-quota endpoint (or a
documented undocumented one becomes safe to rely on), read a token from
GITHUB_COPILOT_TOKEN (see .env.example) and parse remaining premium
requests from it here.

See README.md "Known limitations" for the user-facing explanation and
manual workaround.
"""

from __future__ import annotations

import os

from .base import CollectorResult, error_result

SOURCE_NAME = "github_copilot"

_NO_PERSONAL_API_MSG = (
    "No GitHub API exists for an individual account to read its own Copilot "
    "premium-request quota. GitHub's Copilot usage/billing REST endpoints "
    "are org/enterprise-scoped only (require an admin token with read:org "
    "or manage_billing:copilot) and do not report a personal subscription's "
    "remaining requests. Check https://github.com/settings/billing manually "
    "-- see README 'Known limitations'."
)


async def collect() -> CollectorResult:
    # We still read the token so a future real endpoint can be wired in
    # without touching this check, and so a missing token is reported too.
    token = os.environ.get("GITHUB_COPILOT_TOKEN")
    if not token:
        return error_result(
            SOURCE_NAME,
            unit="requests",
            error="GITHUB_COPILOT_TOKEN not set. " + _NO_PERSONAL_API_MSG,
        )

    # A token is configured, but there is still nowhere to send it: no
    # documented GitHub API reports an individual account's own Copilot
    # premium-request usage/quota (see module docstring). Do not fabricate
    # a value -- report the limitation instead.
    return error_result(SOURCE_NAME, unit="requests", error=_NO_PERSONAL_API_MSG)
