"""
Codex collector.

"Codex" here is OpenAI's Codex coding agent/CLI, which almost all users
(including this project's `.codex` install on this machine) authenticate
to via a ChatGPT account login (`auth_mode = "chatgpt"` in
`~/.codex/auth.json`, OAuth access/refresh tokens tied to the ChatGPT
session) rather than a pay-per-token `OPENAI_API_KEY`. Codex usage in
that mode is metered against the ChatGPT Plus/Pro/Team/Enterprise plan's
rolling usage limits (shown in the Codex CLI/IDE UI as "5h" / weekly
percentages), not a billable dollar balance.

RESEARCH DONE (2026-12-24) -- see README "Known limitations" for the
user-facing summary:
  - OpenAI's public, documented APIs (platform.openai.com/docs) only
    expose *organization-level, pay-as-you-go API billing* usage via the
    Admin API usage endpoints (`/v1/organization/usage/*`,
    `/v1/organization/costs`). Those require a separate Admin API key
    (org-admin scope, not a normal `OPENAI_API_KEY`) and return token/
    cost *usage*, not a "remaining quota" figure -- and they do not
    apply at all to ChatGPT-plan-based Codex usage, which isn't
    API-key billed in the first place.
  - There is no documented public endpoint for a ChatGPT-plan user's
    remaining Codex usage/quota. The percentages shown in the Codex
    CLI/IDE come from an internal, undocumented ChatGPT backend call
    made with the live ChatGPT session -- not something this project
    should reverse-engineer and depend on (no stability/support
    guarantee, and it would mean embedding a personal ChatGPT session
    token in a long-running backend service).
  - Checked this machine's local Codex CLI state for a cached quota
    value instead of a live API: `~/.codex/auth.json` (OAuth tokens,
    no usable "remaining" field), `~/.codex/config.toml`,
    `~/.codex/.codex-global-state.sqlite` (`settings` table -- the only
    usage-related key found, `sidebar-usage-snapshot-attempts-v1`, is
    just bookkeeping of *when* the UI last attempted to fetch a usage
    snapshot, not the quota value itself) and the local sqlite DBs under
    `~/.codex/sqlite/` and `state_*.sqlite` (no usage/rate-limit tables).
    None of them persist a remaining-quota number we could read.

TODO(real impl, if this ever changes): if OpenAI documents a public
usage/quota endpoint for ChatGPT-plan Codex access (or for API-key
billing, if this account switches to that), implement it here reading
credentials from `CODEX_API_KEY` / `CODEX_SESSION_COOKIE` (already
reserved in `.env.example`) and replace the `error_result(...)` below
with a real `ok_result(...)`.
"""

from __future__ import annotations

from .base import CollectorResult, error_result

SOURCE_NAME = "codex"

_NO_API_MESSAGE = (
    "No public API available for personal/ChatGPT-plan Codex usage or "
    "remaining quota; manual/placeholder. Check usage manually in the "
    "ChatGPT/Codex app under Settings > Usage, or run `codex` and view "
    "the usage indicator in the CLI/IDE UI."
)


async def collect() -> CollectorResult:
    # See the module docstring above for the research behind this: there
    # is no reliable, documented API to poll here, so we return a clear
    # error status rather than fabricating a fake-looking integration.
    return error_result(SOURCE_NAME, unit="USD", error=_NO_API_MESSAGE, raw={"reason": "no_public_api"})
