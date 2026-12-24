"""
Antigravity collector.

"Antigravity" here is Google's agentic coding IDE (built on the Gemini
models, launched publicly in November 2025) -- one of the agent
providers tracked alongside Codex/Copilot/Cursor in this dashboard.

RESEARCH FINDING (see "Known limitations" in README.md for the summary):
Antigravity does not expose any documented public REST/HTTP API, nor a
documented local config/state file, for reading a signed-in user's
remaining quota or credit balance. Usage/quota is only ever surfaced:
  - inside the Antigravity desktop IDE itself (status bar / account
    panel), and
  - via the user's own Google account usage surfaces (e.g. Google AI
    Studio / the Gemini API dashboard) when API-key-based access is used
    instead of the IDE's built-in sign-in.
Neither of those is a stable, documented, machine-readable endpoint a
background collector can poll. Because of that, this module intentionally
does NOT call anything -- see TODO below for what would need to change if
that ever stops being true.

ANTIGRAVITY_API_KEY / ANTIGRAVITY_COOKIE are reserved in .env.example for
this source, but are currently unused for the reason above (nothing to
authenticate against).
"""

from __future__ import annotations

from .base import CollectorResult, error_result

SOURCE_NAME = "antigravity"

_NO_API_MESSAGE = (
    "No documented public API or local state file exposes Antigravity "
    "quota/credit usage; manual check required (see README 'Known "
    "limitations')."
)


async def collect() -> CollectorResult:
    # TODO(real impl): Antigravity currently has no documented API or
    # local config/state file that reports a signed-in user's remaining
    # quota/credits -- usage is only shown inside the IDE itself (and, for
    # API-key-based usage, in Google's own Gemini API / AI Studio usage
    # dashboards, which is a different surface than "my Antigravity IDE
    # quota"). If Google ever documents such an endpoint, read credentials
    # from ANTIGRAVITY_API_KEY / ANTIGRAVITY_COOKIE (already reserved in
    # .env.example), call it with httpx.AsyncClient(timeout=10), and
    # replace this error_result with ok_result(SOURCE_NAME, value, unit,
    # raw=...).
    return error_result(SOURCE_NAME, unit="credits", error=_NO_API_MESSAGE)
