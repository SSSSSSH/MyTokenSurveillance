"""
TuziAPI collector.

TuziAPI (https://api.tu-zi.com, console at /console) runs on the
"New API" open-source relay panel (confirmed via the console's
`<meta name="generator" content="new-api">` tag and its `/api/status`
response shape). RESEARCH FINDINGS (2026-12-24, done by probing the live
host -- no credentials were available to test an authenticated call):

- `GET /api/status` (public, no auth) returns site config including
  `quota_display_type: "USD"` and `quota_per_unit: 500000` -- i.e. this
  deployment reports balances in USD and uses New API's internal
  "quota" unit at the (also New-API-default) rate of 500000 quota units
  per $1.
- `GET /api/user/self` is the New API endpoint for a user's own account
  info, including remaining `quota`. It does NOT 404; calling it with
  no `Authorization` header returns
  `{"success": false, "error": {"code": "SESSION_EXPIRED"}, "message":
  "Unauthorized, not logged in and no access token provided"}`, and with
  a syntactically-plausible-but-wrong token it still answers **HTTP
  200** with `{"success": false, "error": {"code": "invalid_token"},
  "message": "Unauthorized, invalid access token"}`. So HTTP status
  alone cannot distinguish success from failure here -- the JSON
  `success` field must be checked on every response regardless of
  status code. (`/v1/dashboard/billing/subscription`, the other
  OpenAI-billing-compat candidate New API exposes, also exists but is
  keyed to a *relay* `sk-...` API key and reports that one key's usage,
  not the account's overall balance, so `/api/user/self` is the better
  fit for "remaining balance".)
- The value `/api/user/self` expects in `Authorization` is New API's
  personal "system access token" from the console's Personal
  Settings/Profile page (often labelled "访问令牌" / "System Access
  Token" / shown via a "copy token" action on your profile) -- this is
  a DIFFERENT credential from the `sk-...` relay API keys you generate
  under Token/Key management to call the chat-completions relay. Do not
  confuse the two: a relay `sk-...` key will also get rejected here with
  `invalid_token`.

UNVERIFIED: the exact shape of the authenticated success response
(field names such as `data.quota`, `data.used_quota`) is standard New
API, but has not been confirmed against this specific deployment with a
real token, since none was available during implementation. Every
parsing step below is guarded so a shape mismatch yields error_result()
instead of a crash -- treat this collector as best-effort until it has
been exercised once with a real TUZIAPI_TOKEN and the result checked.

Env vars (see .env.example):
    TUZIAPI_TOKEN          - the personal access token described above.
                             Preferred name.
    TUZIAPI_API_KEY        - back-compat alias; used only if
                             TUZIAPI_TOKEN is unset (this was the
                             variable name already reserved by the
                             scaffold, but per the above it should hold
                             the *access token*, not a relay sk- key).
    TUZIAPI_QUOTA_PER_UNIT - optional override for the quota->USD
                             divisor if this deployment doesn't use New
                             API's default/observed 500000. Defaults to
                             500000.
"""

from __future__ import annotations

import os

import httpx

from .base import CollectorResult, error_result, ok_result

SOURCE_NAME = "tuziapi"

BASE_URL = "https://api.tu-zi.com"
SELF_URL = f"{BASE_URL}/api/user/self"
REQUEST_TIMEOUT_SECONDS = 10
DEFAULT_UNIT = "USD"
DEFAULT_QUOTA_PER_UNIT = 500000.0


async def collect() -> CollectorResult:
    token = os.environ.get("TUZIAPI_TOKEN") or os.environ.get("TUZIAPI_API_KEY")
    if not token:
        return error_result(
            SOURCE_NAME,
            unit=DEFAULT_UNIT,
            error=(
                "TUZIAPI_TOKEN is not set. Get it from the TuziAPI console "
                "(https://api.tu-zi.com/console) -> Personal Settings/Profile "
                "-> copy your access token (not a sk-... relay API key)."
            ),
        )

    quota_per_unit = _read_quota_per_unit()

    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
            response = await client.get(
                SELF_URL,
                headers={"Authorization": f"Bearer {token}"},
            )
    except httpx.TimeoutException as exc:
        return error_result(SOURCE_NAME, unit=DEFAULT_UNIT, error=f"request timed out: {exc}")
    except httpx.RequestError as exc:
        return error_result(SOURCE_NAME, unit=DEFAULT_UNIT, error=f"network error: {exc}")

    if response.status_code != 200:
        return error_result(
            SOURCE_NAME,
            unit=DEFAULT_UNIT,
            error=f"unexpected HTTP status {response.status_code}",
            raw=_safe_text(response),
        )

    try:
        payload = response.json()
    except ValueError as exc:
        return error_result(
            SOURCE_NAME,
            unit=DEFAULT_UNIT,
            error=f"response was not valid JSON: {exc}",
            raw=_safe_text(response),
        )

    # TuziAPI's New-API backend answers HTTP 200 even for an invalid/expired
    # token -- `success` is the real signal, not the status code.
    if not isinstance(payload, dict) or not payload.get("success"):
        message = None
        if isinstance(payload, dict):
            message = payload.get("message") or (
                payload.get("error", {}).get("message") if isinstance(payload.get("error"), dict) else None
            )
        return error_result(
            SOURCE_NAME,
            unit=DEFAULT_UNIT,
            error=message or "TuziAPI reported failure (success=false) -- check TUZIAPI_TOKEN",
            raw=payload,
        )

    try:
        data = payload["data"]
        quota_units = float(data["quota"])
    except (KeyError, TypeError, ValueError) as exc:
        return error_result(
            SOURCE_NAME,
            unit=DEFAULT_UNIT,
            error=f"unexpected response shape (expected data.quota): {exc}",
            raw=payload,
        )

    try:
        value = quota_units / quota_per_unit
    except ZeroDivisionError:
        return error_result(
            SOURCE_NAME,
            unit=DEFAULT_UNIT,
            error="TUZIAPI_QUOTA_PER_UNIT is 0 -- cannot convert quota to USD",
            raw=payload,
        )

    return ok_result(SOURCE_NAME, value=value, unit=DEFAULT_UNIT, raw=payload)


def _read_quota_per_unit() -> float:
    """Parse TUZIAPI_QUOTA_PER_UNIT, falling back to the observed default on any issue."""
    raw = os.environ.get("TUZIAPI_QUOTA_PER_UNIT")
    if not raw:
        return DEFAULT_QUOTA_PER_UNIT
    try:
        parsed = float(raw)
        return parsed if parsed > 0 else DEFAULT_QUOTA_PER_UNIT
    except ValueError:
        return DEFAULT_QUOTA_PER_UNIT


def _safe_text(response: httpx.Response) -> str:
    """Best-effort response body for error context, bounded in size."""
    try:
        return response.text[:500]
    except Exception:  # noqa: BLE001 - this is purely for debugging context
        return ""
