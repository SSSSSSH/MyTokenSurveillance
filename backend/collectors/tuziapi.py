"""
TuziAPI collector.

TuziAPI (https://api.tu-zi.com, console at /console) runs on the
"New API" open-source relay panel (confirmed via the console's
`<meta name="generator" content="new-api">` tag and its `/api/status`
response shape).

AUTHENTICATION (verified live against the real account, 2026-12-24):

- `POST /api/user/login?captcha=<verified-captcha-token>` with JSON body
  `{"username": <email>, "password": <password>}` logs in and sets a
  `session` cookie. However this deployment has `slide_captcha: true` in
  `/api/status`, so login without a solved CAPTCHA is rejected with HTTP
  200 `{"success": false, "message": "请先完成滑动验证"}`
  ("please complete the slider verification first"). The slider flow is:

      GET  /api/captcha/generate
        -> {success, token, master_image (data:image/jpeg;base64,...),
            tile_image (data:image/png;base64,...), tile_x, tile_y,
            tile_width, tile_height}
      POST /api/captcha/verify   {"token": ..., "x": <px>, "y": tile_y}
        -> {success, token}   (new token that login consumes)
      POST /api/user/login?captcha=<token>  {"username", "password"}

  The puzzle is a jigsaw piece (tile_image) that must be dragged from
  `tile_x` to the shadowed slot in `master_image` (at row `tile_y`).
  `_predict_slider_x()` locates that slot from the two images and
  `collect()` completes the login itself; the resulting system token /
  account id (or session cookie) is cached in memory for the process
  lifetime. Note: failed verify attempts are rate-limited (HTTP 429 for
  a while), which is why only one carefully-computed attempt is made.

- A logged-in session cookie alone authenticates `/api/user/self`
  (verified: HTTP 200, `success: true`).

- Account "system token" auth: the console Profile / Personal Settings
  page exposes a System Access Token (`GET /api/user/token/current`
  reads it, `GET /api/user/token` generates/rotates it; both require an
  authenticated session). `/api/user/self` accepts it as
  `Authorization: Bearer <token>` **together with**
  `New-Api-User: <numeric account id>`; sending the token without that
  header returns HTTP 401
  `"Unauthorized, New-Api-User header not provided"` (verified live).
  Do not confuse the system token with a `sk-...` relay API key from
  Token/Key management -- that is for chat-completions, not this API.

- `GET /api/user/self` returns `data.id`, `data.quota` (raw internal
  quota), `data.balance_cny` (remaining balance in CNY, already
  converted with the site's `quota_per_unit` / `usd_exchange_rate`),
  and `data.used_quota_cny`. This collector reports `data.balance_cny`
  as unit `CNY`; it only falls back to converting raw `quota` if
  `balance_cny` is absent.

Env vars (see .env.example):
    TUZIAPI_TOKEN          - optional: Profile-page system access token.
                             If set, password login is skipped.
    TUZIAPI_API_KEY        - back-compat alias for TUZIAPI_TOKEN.
    TUZIAPI_USER_ID        - required with TUZIAPI_TOKEN: numeric account
                             id for the `New-Api-User` header.
    TUZIAPI_LOGIN_EMAIL    - console login email/username. Used with
    TUZIAPI_LOGIN_PASSWORD - console login password when no token is set;
                             the collector logs in (solving the slider
                             CAPTCHA) and caches the result in memory.
    TUZIAPI_QUOTA_PER_UNIT - optional raw-quota fallback divisor (default
                             500000).
    TUZIAPI_USD_EXCHANGE_RATE - optional raw-quota fallback multiplier
                             (quota/usd * this = CNY; default 0.7, the
                             value observed from `/api/status`).
"""

from __future__ import annotations

import asyncio
import base64
import io
import math
import os
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx

from .base import CollectorResult, error_result, ok_result

SOURCE_NAME = "tuziapi"

BASE_URL = "https://api.tu-zi.com"
SELF_URL = f"{BASE_URL}/api/user/self"
LOGIN_URL = f"{BASE_URL}/api/user/login"
CAPTCHA_GENERATE_URL = f"{BASE_URL}/api/captcha/generate"
CAPTCHA_VERIFY_URL = f"{BASE_URL}/api/captcha/verify"
TOKEN_CURRENT_URL = f"{BASE_URL}/api/user/token/current"
TOKEN_ROTATE_URL = f"{BASE_URL}/api/user/token"
REQUEST_TIMEOUT_SECONDS = 20
DEFAULT_UNIT = "CNY"
DEFAULT_QUOTA_PER_UNIT = 500000.0
DEFAULT_USD_EXCHANGE_RATE = 0.7

# In-memory login/CAPTCHA backoff: after a failed slider-CAPTCHA or login
# attempt, do not touch the CAPTCHA/login endpoints again until this cooldown
# expires, even if another poll arrives immediately. Stops misconfigured
# clients from hammering TuziAPI into HTTP 429 / account risk-control flags.
LOGIN_FAILURE_COOLDOWN_SECONDS = 45.0
LOGIN_RATE_LIMIT_COOLDOWN_SECONDS = 60.0
_login_cooldown_until: float = 0.0

# In-memory only (process lifetime), never written to disk:
#   {"token": str, "user_id": str, "cookies": {name: value}}
_cached_auth: Dict[str, Any] = {}
_auth_lock: Optional[asyncio.Lock] = None


def _get_auth_lock() -> asyncio.Lock:
    global _auth_lock
    if _auth_lock is None:
        _auth_lock = asyncio.Lock()
    return _auth_lock


def _cooldown_remaining() -> float:
    return max(0.0, _login_cooldown_until - time.monotonic())


def _start_login_cooldown(seconds: float) -> None:
    global _login_cooldown_until
    _login_cooldown_until = time.monotonic() + max(0.0, seconds)


def _clear_login_cooldown() -> None:
    global _login_cooldown_until
    _login_cooldown_until = 0.0


async def collect() -> CollectorResult:
    env_token = os.environ.get("TUZIAPI_TOKEN") or os.environ.get("TUZIAPI_API_KEY")
    env_user_id = os.environ.get("TUZIAPI_USER_ID")
    login_email = os.environ.get("TUZIAPI_LOGIN_EMAIL")
    login_password = os.environ.get("TUZIAPI_LOGIN_PASSWORD")

    if env_token:
        if not env_user_id:
            return error_result(
                SOURCE_NAME,
                unit=DEFAULT_UNIT,
                error=(
                    "TUZIAPI_TOKEN is set but TUZIAPI_USER_ID is missing. TuziAPI's "
                    "/api/user/self requires both the system token and the New-Api-User "
                    "header (your numeric account id, shown in the console Profile page)."
                ),
            )
        try:
            async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
                result, auth_failed = await _try_fetch_self(
                    client, _token_headers(env_token, env_user_id)
                )
        except Exception as exc:  # noqa: BLE001 - collect() must never raise
            return error_result(SOURCE_NAME, unit=DEFAULT_UNIT, error=f"unexpected error: {exc}")
        if auth_failed:
            return error_result(
                SOURCE_NAME,
                unit=DEFAULT_UNIT,
                error=(
                    "TuziAPI rejected TUZIAPI_TOKEN/TUZIAPI_USER_ID (401 / invalid token). "
                    "Check the system token and account id from the console Profile page."
                ),
            )
        return result if result is not None else error_result(
            SOURCE_NAME, unit=DEFAULT_UNIT, error="unknown error while fetching /api/user/self"
        )

    if not login_email or not login_password:
        return error_result(
            SOURCE_NAME,
            unit=DEFAULT_UNIT,
            error=(
                "TuziAPI credentials are not set. Set TUZIAPI_LOGIN_EMAIL + "
                "TUZIAPI_LOGIN_PASSWORD (console login) or TUZIAPI_TOKEN + "
                "TUZIAPI_USER_ID (system token + numeric account id from "
                "https://api.tu-zi.com/console -> Personal Settings/Profile)."
            ),
        )

    try:
        async with _get_auth_lock():
            async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
                # 1) Try cached token / cached session cookie first.
                token = _cached_auth.get("token")
                user_id = _cached_auth.get("user_id")
                if token and user_id:
                    result, auth_failed = await _try_fetch_self(
                        client, _token_headers(token, user_id)
                    )
                    if not auth_failed and result is not None:
                        return result
                    _cached_auth.pop("token", None)
                    _cached_auth.pop("user_id", None)

                cookies = _cached_auth.get("cookies")
                if cookies:
                    _load_cookies(client, cookies)
                    result, auth_failed = await _try_fetch_self(client)
                    if not auth_failed and result is not None:
                        return result
                    _cached_auth.pop("cookies", None)

                # 2) Log in with email + password (solving the slider CAPTCHA).
                # Back off after a failed login/CAPTCHA attempt so we never
                # re-solve the CAPTCHA on the very next poll.
                remaining = _cooldown_remaining()
                if remaining > 0:
                    return error_result(
                        SOURCE_NAME,
                        unit=DEFAULT_UNIT,
                        error=(
                            "TuziAPI rate-limit cooldown active: "
                            f"{remaining:.0f}s remaining after a failed login/CAPTCHA "
                            "attempt; not retrying yet."
                        ),
                        raw={
                            "reason": "rate_limit_cooldown",
                            "retry_after_s": round(remaining, 1),
                        },
                    )
                login_error, _login_data = await _login_and_cache(
                    client, login_email, login_password
                )
                if login_error:
                    if "429" in login_error or "rate-limit" in login_error.lower():
                        _start_login_cooldown(LOGIN_RATE_LIMIT_COOLDOWN_SECONDS)
                    else:
                        _start_login_cooldown(LOGIN_FAILURE_COOLDOWN_SECONDS)
                    return error_result(SOURCE_NAME, unit=DEFAULT_UNIT, error=login_error)
                _clear_login_cooldown()

                # 3) Fetch /api/user/self, preferring the cached system token.
                token = _cached_auth.get("token")
                user_id = _cached_auth.get("user_id")
                if token and user_id:
                    result, auth_failed = await _try_fetch_self(
                        client, _token_headers(token, user_id)
                    )
                else:
                    result, auth_failed = await _try_fetch_self(client)

                if auth_failed:
                    # The session cookie from the fresh login may still work
                    # even if the cached system token was rejected.
                    result, auth_failed = await _try_fetch_self(client)

                if auth_failed:
                    _cached_auth.clear()
                    return error_result(
                        SOURCE_NAME,
                        unit=DEFAULT_UNIT,
                        error="login succeeded but /api/user/self still rejected the session/token",
                    )
                return result if result is not None else error_result(
                    SOURCE_NAME, unit=DEFAULT_UNIT, error="unknown error while fetching /api/user/self"
                )
    except Exception as exc:  # noqa: BLE001 - collect() must never raise
        return error_result(SOURCE_NAME, unit=DEFAULT_UNIT, error=f"unexpected error: {exc}")


def _token_headers(token: str, user_id: Any) -> dict:
    return {
        "Authorization": f"Bearer {token}",
        "New-Api-User": str(user_id).strip(),
    }


def _load_cookies(client: httpx.AsyncClient, cookies: Dict[str, str]) -> None:
    for name, value in cookies.items():
        client.cookies.set(name, value)


def _extract_error_message(payload: Any, default: str) -> str:
    if isinstance(payload, dict):
        message = payload.get("message")
        if isinstance(message, str) and message:
            return message
        err = payload.get("error")
        if isinstance(err, dict):
            msg = err.get("message")
            if isinstance(msg, str) and msg:
                return msg
    return default


def _is_auth_failure(status_code: int, payload: Any) -> bool:
    if status_code == 401:
        return True
    if isinstance(payload, dict) and not payload.get("success"):
        err = payload.get("error")
        code = err.get("code") if isinstance(err, dict) else None
        if code in ("SESSION_EXPIRED", "invalid_token", "AUTH_SESSION_REQUIRED"):
            return True
        message = _extract_error_message(payload, "")
        if "New-Api-User" in message or "Unauthorized" in message:
            return True
    return False


async def _try_fetch_self(
    client: httpx.AsyncClient, headers: Optional[dict] = None
) -> Tuple[Optional[CollectorResult], bool]:
    """GET /api/user/self.

    Returns (result, auth_failed). `result` is None only when the server
    answered with an authentication failure (so the caller can clear the
    cache and retry login); all other failures come back as error_result.
    """
    try:
        response = await client.get(SELF_URL, headers=headers)
    except httpx.TimeoutException as exc:
        return error_result(SOURCE_NAME, unit=DEFAULT_UNIT, error=f"request timed out: {exc}"), False
    except httpx.RequestError as exc:
        return error_result(SOURCE_NAME, unit=DEFAULT_UNIT, error=f"network error: {exc}"), False

    try:
        payload = response.json()
    except ValueError as exc:
        if response.status_code == 401:
            return None, True
        return (
            error_result(
                SOURCE_NAME,
                unit=DEFAULT_UNIT,
                error=f"response was not valid JSON (HTTP {response.status_code}): {exc}",
                raw=_safe_text(response),
            ),
            False,
        )

    if _is_auth_failure(response.status_code, payload):
        return None, True

    if response.status_code != 200:
        return (
            error_result(
                SOURCE_NAME,
                unit=DEFAULT_UNIT,
                error=f"unexpected HTTP status {response.status_code}",
                raw=_safe_text(response),
            ),
            False,
        )

    if not isinstance(payload, dict) or not payload.get("success"):
        return (
            error_result(
                SOURCE_NAME,
                unit=DEFAULT_UNIT,
                error=_extract_error_message(
                    payload, "TuziAPI reported failure (success=false)"
                ),
                raw=payload,
            ),
            False,
        )

    return _parse_self(payload), False


def _parse_self(payload: dict) -> CollectorResult:
    data = payload.get("data")
    if not isinstance(data, dict):
        return error_result(
            SOURCE_NAME,
            unit=DEFAULT_UNIT,
            error="unexpected response shape (expected data object)",
            raw={"keys": sorted(payload.keys())},
        )

    # Keep only numeric balance fields in raw (raw is mirrored to the
    # on-disk snapshot cache; never persist account/secret fields).
    raw = {
        key: data.get(key)
        for key in ("quota", "used_quota", "balance_cny", "used_quota_cny")
        if key in data
    }

    balance_cny = data.get("balance_cny")
    if isinstance(balance_cny, (int, float)) and not isinstance(balance_cny, bool):
        balance_value = float(balance_cny)
        if not math.isfinite(balance_value):
            return error_result(
                SOURCE_NAME,
                unit=DEFAULT_UNIT,
                error=f"TuziAPI returned a non-finite balance_cny value: {balance_cny!r}",
                raw=raw,
            )
        return ok_result(SOURCE_NAME, value=balance_value, unit="CNY", raw=raw)

    # Older server response without the pre-converted balance_cny field:
    # derive CNY from raw quota using the site's conversion factors.
    try:
        quota_units = float(data["quota"])
    except (KeyError, TypeError, ValueError) as exc:
        return error_result(
            SOURCE_NAME,
            unit=DEFAULT_UNIT,
            error=f"unexpected response shape (expected data.balance_cny or data.quota): {exc}",
            raw={"keys": sorted(data.keys())},
        )
    if not math.isfinite(quota_units):
        return error_result(
            SOURCE_NAME,
            unit=DEFAULT_UNIT,
            error=f"TuziAPI returned a non-finite quota value: {data.get('quota')!r}",
            raw=raw,
        )

    quota_per_unit = _read_quota_per_unit()
    exchange_rate = _read_exchange_rate()
    try:
        value = quota_units / quota_per_unit * exchange_rate
    except (ZeroDivisionError, OverflowError, TypeError, ValueError) as exc:
        return error_result(
            SOURCE_NAME,
            unit=DEFAULT_UNIT,
            error=f"could not convert raw quota to CNY: {exc}",
            raw=raw,
        )
    if not math.isfinite(value):
        return error_result(
            SOURCE_NAME,
            unit=DEFAULT_UNIT,
            error=f"could not convert raw quota to a finite CNY value (got {value!r})",
            raw=raw,
        )
    return ok_result(SOURCE_NAME, value=value, unit="CNY", raw=raw)


async def _login_and_cache(
    client: httpx.AsyncClient, email: str, password: str
) -> Tuple[Optional[str], Optional[dict]]:
    """Complete the slide-CAPTCHA login and cache token/cookies in memory.

    Returns (error_message, login_response_data). On success error_message
    is None and login_response_data is the `data` object from the login
    response (contains the numeric account id).
    """
    try:
        import PIL  # noqa: F401 - Pillow is needed to read the CAPTCHA images
    except ImportError:
        return (
            "Pillow is not installed, so the TuziAPI login CAPTCHA cannot be solved; "
            "run `pip install -r requirements.txt` or set TUZIAPI_TOKEN + TUZIAPI_USER_ID"
        ), None

    try:
        gen_resp = await client.get(CAPTCHA_GENERATE_URL)
    except httpx.TimeoutException:
        return "request timed out while loading the login CAPTCHA", None
    except httpx.RequestError as exc:
        return f"network error while loading the login CAPTCHA: {exc}", None

    if gen_resp.status_code == 429:
        return "TuziAPI is rate-limiting CAPTCHA requests (HTTP 429); try again later", None
    if gen_resp.status_code != 200:
        return f"CAPTCHA endpoint returned HTTP {gen_resp.status_code}", None
    try:
        captcha = gen_resp.json()
    except ValueError:
        return "CAPTCHA endpoint returned non-JSON response", None

    if not isinstance(captcha, dict) or not captcha.get("success"):
        return (
            _extract_error_message(captcha, "could not load login CAPTCHA")
            if isinstance(captcha, dict)
            else "could not load login CAPTCHA"
        ), None

    target_x = await asyncio.to_thread(_predict_slider_x, captcha)
    if target_x is None:
        return "could not solve the TuziAPI slide CAPTCHA (unexpected image challenge shape)", None
    tile_y = captcha.get("tile_y")
    if not isinstance(tile_y, (int, float)):
        return "could not solve the TuziAPI slide CAPTCHA (missing tile_y)", None

    try:
        verify_resp = await client.post(
            CAPTCHA_VERIFY_URL,
            json={"token": captcha.get("token"), "x": target_x, "y": int(tile_y)},
        )
    except httpx.TimeoutException:
        return "request timed out during slide CAPTCHA verification", None
    except httpx.RequestError as exc:
        return f"network error during slide CAPTCHA verification: {exc}", None

    if verify_resp.status_code == 429:
        return "TuziAPI is rate-limiting CAPTCHA verification (HTTP 429); try again later", None
    try:
        verify_payload = verify_resp.json()
    except ValueError:
        return f"slide CAPTCHA verification returned non-JSON (HTTP {verify_resp.status_code})", None
    if not isinstance(verify_payload, dict) or not verify_payload.get("success"):
        return (
            "slide CAPTCHA was rejected: "
            + _extract_error_message(verify_payload, f"HTTP {verify_resp.status_code}")
        ), None

    captcha_token = verify_payload.get("token")
    try:
        login_resp = await client.post(
            LOGIN_URL,
            params={"captcha": captcha_token},
            json={"username": email, "password": password},
        )
    except httpx.TimeoutException:
        return "request timed out during login", None
    except httpx.RequestError as exc:
        return f"network error during login: {exc}", None

    try:
        login_payload = login_resp.json()
    except ValueError:
        return (
            f"login returned non-JSON (HTTP {login_resp.status_code})",
            None,
        )
    if not isinstance(login_payload, dict) or not login_payload.get("success"):
        return (
            "login rejected: "
            + _extract_error_message(login_payload, f"HTTP {login_resp.status_code}")
        ), None

    login_data = login_payload.get("data")
    if not isinstance(login_data, dict):
        login_data = {}

    # Cache the authenticated session cookies (used as a fallback if token
    # retrieval is unavailable) in memory only.
    _cached_auth["cookies"] = {c.name: c.value for c in client.cookies.jar}

    # Best-effort: read (or generate) the system token so subsequent polls
    # can authenticate without logging in / solving a CAPTCHA again.
    user_id = login_data.get("id")
    if user_id is not None:
        token = await _read_or_create_system_token(client)
        if token:
            _cached_auth["token"] = token
            _cached_auth["user_id"] = str(user_id)

    return None, login_data


async def _read_or_create_system_token(client: httpx.AsyncClient) -> Optional[str]:
    """Return the account system token using the logged-in session cookie."""
    try:
        resp = await client.get(TOKEN_CURRENT_URL)
        if resp.status_code == 200:
            payload = resp.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(payload, dict) and payload.get("success") and isinstance(data, str) and data:
                return data
    except Exception:  # noqa: BLE001 - token is an optimization over the session cookie
        return None

    try:
        resp = await client.get(TOKEN_ROTATE_URL)
        if resp.status_code == 200:
            payload = resp.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(payload, dict) and payload.get("success") and isinstance(data, str) and data:
                return data
    except Exception:  # noqa: BLE001
        return None
    return None


# --- Slide CAPTCHA solver ---------------------------------------------------
# The master image is a random background with a shadow drawn over a
# jigsaw-shaped slot at (target_x, tile_y); the tile image's alpha channel
# gives us the exact piece silhouette (its RGB content is a decorative
# overlay, so it is NOT used for matching). For each candidate x we score:
#   (a) how much darker the shadow silhouette is than the ring around it,
#       measured on a local-background-subtracted image (blur - image);
#   (b) normalized cross-correlation of the binary silhouette with that
#       same darkness-anomaly patch (shape-aware);
#   (c) inward-outward brightness contrast sampled along the piece outline.
# The three z-scored, lightly-smoothed profiles are summed and the peak is
# returned. Empirically this gives a single unambiguous peak on the live
# challenges (all three signals agree).

def _decode_data_url(value: Any) -> bytes:
    if not isinstance(value, str) or "," not in value:
        raise ValueError("missing data URL")
    return base64.b64decode(value.split(",", 1)[1])


def _pearson(a: List[float], b: List[float]) -> float:
    n = len(a)
    if n == 0:
        return 0.0
    ma = sum(a) / n
    mb = sum(b) / n
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((x - mb) ** 2 for x in b)
    if va <= 0 or vb <= 0:
        return 0.0
    return sum((a[i] - ma) * (b[i] - mb) for i in range(n)) / math.sqrt(va * vb)


def _zscore(values: List[float]) -> List[float]:
    if not values:
        return []
    mu = sum(values) / len(values)
    sd = (sum((v - mu) ** 2 for v in values) / len(values)) ** 0.5
    if sd <= 0:
        return [0.0] * len(values)
    return [(v - mu) / sd for v in values]


def _zscore_dict(scores: Dict[int, float]) -> Dict[int, float]:
    xs = sorted(scores)
    zs = _zscore([scores[x] for x in xs])
    return {x: z for x, z in zip(xs, zs)}


def _smooth_dict(scores: Dict[int, float]) -> Dict[int, float]:
    return {
        x: (scores.get(x - 1, scores[x]) + 2 * scores[x] + scores.get(x + 1, scores[x])) / 4.0
        for x in scores
    }


def _predict_slider_x(captcha: dict) -> Optional[int]:
    """Locate the target x (px) of the shadowed slot in the master image."""
    try:
        from PIL import Image, ImageFilter  # imported lazily; listed in requirements.txt
    except ImportError:
        return None

    try:
        master = Image.open(io.BytesIO(_decode_data_url(captcha.get("master_image")))).convert("L")
        tile = Image.open(io.BytesIO(_decode_data_url(captcha.get("tile_image")))).convert("RGBA")
    except Exception:  # noqa: BLE001 - malformed image data -> cannot solve
        return None

    try:
        blur = master.filter(ImageFilter.GaussianBlur(radius=25))
        mp = master.load()
        bp = blur.load()
        tp = tile.load()
        width, height = master.size
        tw, th = tile.size
        tile_y = int(captcha.get("tile_y"))
        if tw <= 0 or th <= 0 or tile_y < 0 or tile_y + th > height:
            return None

        mask_set = {
            (xx, yy)
            for yy in range(th)
            for xx in range(tw)
            if tp[xx, yy][3] > 128
        }
        if len(mask_set) < 100:
            return None

        mask_pts = [
            (xx, yy)
            for yy in range(0, th, 2)
            for xx in range(0, tw, 2)
            if tp[xx, yy][3] > 128
        ]
        canvas_pts = [(xx, yy) for yy in range(0, th, 2) for xx in range(0, tw, 2)]
        template = [1.0 if tp[xx, yy][3] > 128 else 0.0 for xx, yy in canvas_pts]
        ring_pts = []
        for yy in range(0, th, 2):
            for xx in range(0, tw, 2):
                if (xx, yy) in mask_set:
                    continue
                if any(
                    (xx + dx, yy + dy) in mask_set
                    for dx in range(-6, 7, 2)
                    for dy in range(-6, 7, 2)
                ):
                    ring_pts.append((xx, yy))
        if not ring_pts:
            return None

        boundary = []
        for yy in range(1, th - 1):
            for xx in range(1, tw - 1):
                if (xx, yy) not in mask_set:
                    continue
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    if (xx + dx, yy + dy) not in mask_set:
                        boundary.append((xx, yy, dx, dy))
        if not boundary:
            return None

        lo = 25
        # The frontend can drag the tile from tile_x up to width - tw
        # (and pixel access must stay inside the master image).
        hi = width - tw
        if hi < lo:
            return None

        diff_scores: Dict[int, float] = {}
        silhouette_scores: Dict[int, float] = {}
        boundary_scores: Dict[int, float] = {}
        for x in range(lo, hi + 1):
            anomaly = [
                bp[x + xx, tile_y + yy] - mp[x + xx, tile_y + yy]
                for xx, yy in canvas_pts
            ]
            in_d = sum(
                bp[x + xx, tile_y + yy] - mp[x + xx, tile_y + yy]
                for xx, yy in mask_pts
            ) / len(mask_pts)
            out_d = sum(
                bp[x + xx, tile_y + yy] - mp[x + xx, tile_y + yy]
                for xx, yy in ring_pts
            ) / len(ring_pts)
            diff_scores[x] = in_d - out_d
            silhouette_scores[x] = _pearson(template, anomaly)

            total = 0.0
            count = 0
            for xx, yy, dx, dy in boundary:
                ix, iy = x + xx - dx * 2, tile_y + yy - dy * 2
                ox, oy = x + xx + dx * 3, tile_y + yy + dy * 3
                if 0 <= ix < width and 0 <= iy < height and 0 <= ox < width and 0 <= oy < height:
                    total += mp[ox, oy] - mp[ix, iy]
                    count += 1
            boundary_scores[x] = total / count if count else 0.0

        zd = _zscore_dict(_smooth_dict(diff_scores))
        zs = _zscore_dict(_smooth_dict(silhouette_scores))
        zb = _zscore_dict(_smooth_dict(boundary_scores))
        combined = {x: zd[x] + zs[x] + zb[x] for x in diff_scores}
        return int(max(combined, key=lambda x: combined[x]))
    except Exception:  # noqa: BLE001 - solver must fail closed, not raise
        return None


def _read_quota_per_unit() -> float:
    """Parse TUZIAPI_QUOTA_PER_UNIT, falling back to the observed default on any issue."""
    raw = os.environ.get("TUZIAPI_QUOTA_PER_UNIT")
    if not raw:
        return DEFAULT_QUOTA_PER_UNIT
    try:
        parsed = float(raw)
        return parsed if math.isfinite(parsed) and parsed > 0 else DEFAULT_QUOTA_PER_UNIT
    except ValueError:
        return DEFAULT_QUOTA_PER_UNIT


def _read_exchange_rate() -> float:
    """Parse TUZIAPI_USD_EXCHANGE_RATE, falling back to the observed site rate."""
    raw = os.environ.get("TUZIAPI_USD_EXCHANGE_RATE")
    if not raw:
        return DEFAULT_USD_EXCHANGE_RATE
    try:
        parsed = float(raw)
        return parsed if math.isfinite(parsed) and parsed > 0 else DEFAULT_USD_EXCHANGE_RATE
    except ValueError:
        return DEFAULT_USD_EXCHANGE_RATE


def _safe_text(response: httpx.Response) -> str:
    """Best-effort response body for error context, bounded in size."""
    try:
        return response.text[:500]
    except Exception:  # noqa: BLE001 - this is purely for debugging context
        return ""
