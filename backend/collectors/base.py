"""
Standard collector interface for MyTokenSurveillance.

Every source (Codex, DeepSeek, TuziAPI, Antigravity, GitHub Copilot,
VPN traffic, ...) is implemented as its own module in this package that
exposes a single async function:

    async def collect() -> CollectorResult

CONTRACT
--------
- `collect()` must be an `async def` and must NEVER raise. Wrap your real
  HTTP/API calls in a try/except and return `error_result(...)` on failure.
  The refresh helper also wraps every call defensively, but collectors should
  not rely on that -- a collector that raises just means a worse `error`
  message for the dashboard instead of the real one.
- `collect()` must return a `CollectorResult` (see below) populated with:
    source     - stable machine name for this source, e.g. "codex".
                 Must match the key used to register the collector in
                 `collectors/__init__.py::COLLECTORS`.
    value      - the numeric balance/quota/usage value, or None if the
                 source could not be read (status == "error").
    unit       - a short display unit, e.g. "USD", "credits", "GB", "%".
    updated_at - ISO-8601 UTC timestamp string of when this reading was
                 taken. Use `now_iso()` below.
    status     - "ok" if `value` is a trustworthy fresh reading, else
                 "error". The frontend uses this to flag the card.
    raw        - optional: the raw provider response (dict/str/etc) kept
                 for debugging. Can be None.
    error      - optional: a short human-readable error message, only set
                 when status == "error".

HOW TO IMPLEMENT A REAL COLLECTOR
----------------------------------
1. Read any credentials/config from environment variables (see
   `.env.example` for the variable names already reserved for your
   source). Use `os.environ.get(...)`, do not hardcode secrets.
2. Make your HTTP call(s) with `httpx.AsyncClient` (already a dependency).
3. Parse out a single representative numeric value (e.g. remaining
   balance, remaining quota, data used this month) and its unit.
4. On success, return `ok_result(source, value, unit, raw=...)`.
5. On any failure (network error, bad credentials, unexpected response
   shape), catch the exception and return
   `error_result(source, unit, error=str(exc), raw=...)`.
6. Keep the function fast -- it runs whenever the client triggers a refresh
   for this source (POST /api/refresh; auto-refresh interval is user-configured
   in the client). Set reasonable HTTP timeouts (e.g. 10s).

Use `ok_result` / `error_result` below rather than constructing
`CollectorResult` directly -- they fill in `updated_at` and the
ok/error status bookkeeping consistently.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict, field
from datetime import datetime, timezone
from typing import Any, Literal, Optional

Status = Literal["ok", "error"]


def now_iso() -> str:
    """Current UTC time as an ISO-8601 string (e.g. 2026-12-24T06:40:00+00:00)."""
    return datetime.now(timezone.utc).isoformat()


@dataclass
class CollectorResult:
    """The standard shape every collector returns. Keep this JSON-serializable."""

    source: str
    value: Optional[float]
    unit: str
    updated_at: str
    status: Status
    raw: Any = field(default=None)
    error: Optional[str] = field(default=None)

    def to_dict(self) -> dict:
        return asdict(self)


def ok_result(source: str, value: Optional[float], unit: str, raw: Any = None) -> CollectorResult:
    """Build a successful CollectorResult with the current timestamp."""
    return CollectorResult(
        source=source,
        value=value,
        unit=unit,
        updated_at=now_iso(),
        status="ok",
        raw=raw,
        error=None,
    )


def error_result(source: str, unit: str, error: Any, raw: Any = None) -> CollectorResult:
    """Build a failed CollectorResult. `value` is always None for errors."""
    return CollectorResult(
        source=source,
        value=None,
        unit=unit,
        updated_at=now_iso(),
        status="error",
        raw=raw,
        error=str(error),
    )
