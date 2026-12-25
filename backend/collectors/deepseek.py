"""
DeepSeek collector.

Reads the account balance from DeepSeek's official balance API:

    GET https://api.deepseek.com/user/balance
    Authorization: Bearer <DEEPSEEK_API_KEY>

Response shape (per https://api-docs.deepseek.com/api/account/balance):

    {
      "is_available": true,
      "balance_infos": [
        {
          "currency": "USD",
          "total_balance": "12.34",
          "granted_balance": "2.00",
          "topped_up_balance": "10.34"
        }
      ]
    }

We report `total_balance` (as a float) from the first entry in
`balance_infos`, with that entry's `currency` as the unit. If
`balance_infos` has multiple entries (e.g. both CNY and USD), the first
one is used; this dashboard shows a single number per source.

VERIFIED LIVE: with a real DEEPSEEK_API_KEY the endpoint returned HTTP 200
with the documented shape; e.g. `balance_infos[0]` had `currency: "CNY"`
and `total_balance: "44.51"`, which this code reports as value 44.51
unit CNY. No parsing changes were needed.
"""

from __future__ import annotations

import math
import os

import httpx

from .base import CollectorResult, error_result, ok_result

SOURCE_NAME = "deepseek"

BALANCE_URL = "https://api.deepseek.com/user/balance"
REQUEST_TIMEOUT_SECONDS = 10
DEFAULT_UNIT = "USD"


async def collect() -> CollectorResult:
    api_key = os.environ.get("DEEPSEEK_API_KEY")
    if not api_key:
        return error_result(
            SOURCE_NAME,
            unit=DEFAULT_UNIT,
            error="DEEPSEEK_API_KEY is not set",
        )

    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
            response = await client.get(
                BALANCE_URL,
                headers={"Authorization": f"Bearer {api_key}"},
            )
    except httpx.TimeoutException as exc:
        return error_result(SOURCE_NAME, unit=DEFAULT_UNIT, error=f"request timed out: {exc}")
    except httpx.RequestError as exc:
        return error_result(SOURCE_NAME, unit=DEFAULT_UNIT, error=f"network error: {exc}")

    if response.status_code == 401:
        return error_result(
            SOURCE_NAME,
            unit=DEFAULT_UNIT,
            error="401 Unauthorized -- DEEPSEEK_API_KEY is invalid or expired",
            raw=_safe_text(response),
        )

    if response.status_code != 200:
        return error_result(
            SOURCE_NAME,
            unit=DEFAULT_UNIT,
            error=f"unexpected HTTP status {response.status_code}",
            raw=_safe_text(response),
        )

    try:
        data = response.json()
    except ValueError as exc:
        return error_result(SOURCE_NAME, unit=DEFAULT_UNIT, error=f"response was not valid JSON: {exc}", raw=_safe_text(response))

    try:
        balance_infos = data["balance_infos"]
        first = balance_infos[0]
        value = float(first["total_balance"])
        unit = str(first["currency"]) or DEFAULT_UNIT
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        return error_result(
            SOURCE_NAME,
            unit=DEFAULT_UNIT,
            error=f"unexpected response shape: {exc}",
            raw=data,
        )

    if not math.isfinite(value):
        return error_result(
            SOURCE_NAME,
            unit=unit,
            error=f"DeepSeek returned a non-finite balance value: {value!r}",
            raw=data,
        )

    return ok_result(SOURCE_NAME, value=value, unit=unit, raw=data)


def _safe_text(response: httpx.Response) -> str:
    """Best-effort response body for error context, bounded in size."""
    try:
        return response.text[:500]
    except Exception:  # noqa: BLE001 - this is purely for debugging context
        return ""
