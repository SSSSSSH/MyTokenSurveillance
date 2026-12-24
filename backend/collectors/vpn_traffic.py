"""
VPN traffic collector -- source: https://jxdy.top/

PANEL IDENTIFICATION (done via public, unauthenticated HTTP probes only --
no login was attempted with real credentials):
  - The site is server-rendered Bootstrap4 + jQuery HTML (view-source on
    `/` and `/login`), not a Vue SPA. This rules out the common
    "v2board"-family API (`/api/v1/guest/comm/config`,
    `/api/v1/passport/auth/login`, `/api/v1/user/info` with an
    `Authorization: <token>` header) -- all of those routes return a
    plain 404 "Not Found" here (route doesn't exist), not an auth
    challenge.
  - CSRF is a `<meta name="_csrf" content="...">` tag, echoed back as an
    `X-Token` header on AJAX requests (see the inline script on
    `/login`); auth is a session cookie, not a bearer token.
  - The login page's own JS posts JSON-returning `POST /login` with body
    fields `UserName` + `Passwd` (see the `login()` function in
    `/login`'s page source) -- there is no `/auth/login` route (404).
  - `/user`, `/user/node`, `/user/plan`, `/user/wallet`, `/user/ticket`
    all 302-redirect to `/` when unauthenticated (i.e. the routes exist
    and are session-gated); `/user/traffic`, `/user/getInfo`,
    `/api/v1/user/*` all 404 (don't exist). So there is no separate JSON
    usage API to call -- usage is rendered directly into the `/user`
    dashboard HTML.
  - The site's own i18n dictionary (`/resource/js/user-i18n.js`) maps
    dashboard labels "已用：" -> "Used: " and "总计：" -> "Total: ", and
    includes "仪表盘/购买订阅/节点列表/钱包/工单/流量明细" (Dashboard/
    Plans/Nodes/Wallet/Tickets/Traffic) -- a close match for the classic
    SSPanel-derived panel family (this looks like an "SSPanel-UIM"-style
    theme), which renders the current subscription's used/total traffic
    straight into the dashboard page rather than exposing it via an API.

CONFIDENCE: medium. The panel family and the login mechanics (session
cookie + CSRF `X-Token`, `POST /login` with `UserName`/`Passwd`) are
confirmed from public, unauthenticated responses. The exact `/user`
dashboard markup around the "已用/总计" labels could NOT be verified
without actually logging in (intentionally not done here), so the
HTML-scraping regexes below are a best-effort, clearly-unverified guess.
If the real markup differs, this fails closed with error_result() --
it will not report a wrong number.

ENV VARS (see .env.example):
  VPN_TRAFFIC_BASE_URL  - panel base URL, default https://jxdy.top
  VPN_TRAFFIC_USERNAME  - panel login account ("账号" on the /login form)
  VPN_TRAFFIC_PASSWORD  - panel login password
  VPN_TRAFFIC_COOKIE    - alternative to USERNAME/PASSWORD: a raw
                           "key=value; key2=value2" Cookie header copied
                           from a browser already logged into the panel
                           (DevTools -> Application/Storage -> Cookies).
                           If set, this is used as-is and the
                           username/password login flow is skipped.
"""

from __future__ import annotations

import os
import re
from typing import Optional, Tuple

import httpx

from .base import CollectorResult, error_result, ok_result

SOURCE_NAME = "vpn_traffic"

_CSRF_META_RE = re.compile(r'<meta\s+name="_csrf"\s+content="([^"]*)"')

# Best-effort, UNVERIFIED dashboard scraping patterns -- see module
# docstring. Matches e.g. "已用：12.3 GB" / "总计：200 GB" and converts
# everything to GB.
_UNIT_TO_GB = {"B": 1 / 1e9, "KB": 1 / 1e6, "MB": 1 / 1e3, "GB": 1.0, "TB": 1000.0}
_USED_RE = re.compile(r"已用[^0-9]{0,20}([\d.]+)\s*([KMGT]?B)")
_TOTAL_RE = re.compile(r"总计[^0-9]{0,20}([\d.]+)\s*([KMGT]?B)")
_UNLIMITED_RE = re.compile(r"(总计|流量)[^<]{0,40}(无限制|不限制)")


def _parse_cookie_header(raw: str) -> dict:
    """Parse a raw 'k=v; k2=v2' Cookie header string into a dict."""
    cookies: dict = {}
    for part in raw.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        key, value = part.split("=", 1)
        cookies[key.strip()] = value.strip()
    return cookies


async def _authenticate(client: httpx.AsyncClient, base_url: str) -> Optional[str]:
    """
    Log in with VPN_TRAFFIC_USERNAME/VPN_TRAFFIC_PASSWORD, storing the
    resulting session cookie on `client`. Returns an error message string
    on failure, or None on success.
    """
    username = os.environ.get("VPN_TRAFFIC_USERNAME")
    password = os.environ.get("VPN_TRAFFIC_PASSWORD")
    if not username or not password:
        return "no credentials configured (set VPN_TRAFFIC_COOKIE, or VPN_TRAFFIC_USERNAME + VPN_TRAFFIC_PASSWORD)"

    try:
        login_page = await client.get(f"{base_url}/login")
    except httpx.HTTPError as exc:
        return f"failed to load login page: {exc}"

    csrf_match = _CSRF_META_RE.search(login_page.text or "")
    csrf_token = csrf_match.group(1) if csrf_match else ""

    try:
        resp = await client.post(
            f"{base_url}/login",
            data={"UserName": username, "Passwd": password},
            headers={"X-Token": csrf_token},
        )
    except httpx.HTTPError as exc:
        return f"login request failed: {exc}"

    try:
        payload = resp.json()
    except ValueError:
        return f"login response was not JSON (HTTP {resp.status_code})"

    if not isinstance(payload, dict) or payload.get("code") != 0:
        message = payload.get("message") if isinstance(payload, dict) else payload
        return f"login rejected: {message}"

    return None


async def _fetch_dashboard_html(client: httpx.AsyncClient, base_url: str) -> Tuple[Optional[str], Optional[str]]:
    """Returns (html, error). Redirects are not followed so a bounce back
    to the login/home page (meaning the session isn't authenticated) can
    be detected instead of silently scraping the wrong page."""
    try:
        resp = await client.get(f"{base_url}/user", follow_redirects=False)
    except httpx.HTTPError as exc:
        return None, f"failed to load dashboard: {exc}"

    if resp.status_code in (301, 302, 303, 307, 308):
        return None, f"not authenticated (dashboard redirected to {resp.headers.get('location')!r})"
    if resp.status_code != 200:
        return None, f"dashboard returned HTTP {resp.status_code}"
    return resp.text, None


def _parse_usage_gb(html: str) -> Tuple[Optional[float], Optional[float], Optional[str]]:
    """Returns (used_gb, total_gb, error) from the dashboard HTML."""
    if _UNLIMITED_RE.search(html):
        return None, None, "plan reports unlimited traffic; no numeric remaining value to compute"

    used_match = _USED_RE.search(html)
    total_match = _TOTAL_RE.search(html)
    if not used_match or not total_match:
        return None, None, "could not find usage figures in dashboard HTML (markup may not match what was guessed)"

    try:
        used_gb = float(used_match.group(1)) * _UNIT_TO_GB[used_match.group(2)]
        total_gb = float(total_match.group(1)) * _UNIT_TO_GB[total_match.group(2)]
    except (ValueError, KeyError) as exc:
        return None, None, f"failed to parse usage numbers: {exc}"

    return used_gb, total_gb, None


async def collect() -> CollectorResult:
    base_url = os.environ.get("VPN_TRAFFIC_BASE_URL", "https://jxdy.top").rstrip("/")
    raw_cookie = os.environ.get("VPN_TRAFFIC_COOKIE")

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            if raw_cookie:
                client.cookies.update(_parse_cookie_header(raw_cookie))
            else:
                auth_error = await _authenticate(client, base_url)
                if auth_error:
                    return error_result(SOURCE_NAME, unit="GB", error=auth_error)

            html, fetch_error = await _fetch_dashboard_html(client, base_url)
            if fetch_error:
                return error_result(SOURCE_NAME, unit="GB", error=fetch_error)

            used_gb, total_gb, parse_error = _parse_usage_gb(html)
            if parse_error:
                return error_result(SOURCE_NAME, unit="GB", error=parse_error, raw={"html_len": len(html)})

            remaining_gb = total_gb - used_gb
            return ok_result(
                SOURCE_NAME,
                value=round(remaining_gb, 3),
                unit="GB",
                raw={"used_gb": used_gb, "total_gb": total_gb},
            )
    except Exception as exc:  # noqa: BLE001 - collect() must never raise, see base.py contract
        return error_result(SOURCE_NAME, unit="GB", error=f"unexpected error: {exc}")
