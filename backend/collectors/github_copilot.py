"""
GitHub Copilot collector.

Reads the signed-in user's own Copilot premium-request quota by shelling out
to the official GitHub CLI (`gh`):

    gh api /copilot_internal/user

`/copilot_internal/user` is the *undocumented internal* GitHub endpoint the
real GitHub Copilot clients call to render their usage indicator. It is NOT
part of GitHub's documented REST API: the documented Copilot usage/billing
endpoints (`GET /orgs/{org}/copilot/metrics/...` and
`GET /enterprises/{enterprise}/copilot/metrics/...`) are org/enterprise
scoped billing reports that require an admin token and cannot answer "how
many premium requests are left on my personal subscription". Orca itself
reads Copilot usage from this same internal endpoint through the user's
already-authenticated `gh` session.

The response is a JSON object whose `quota_snapshots` member holds one quota
object per product surface, including `premium_interactions`:

    {
      "copilot_plan": "individual",
      "quota_reset_date_utc": "2026-01-01T00:00:00.000Z",
      "quota_snapshots": {
        "chat": {...},
        "completions": {...},
        "premium_interactions": {
          "entitlement": 300,
          "overage_count": 0,
          "overage_permitted": false,
          "percent_remaining": 95.0,
          "quota_id": "premium_interactions",
          "quota_remaining": 285.0,
          "remaining": 285,
          "unlimited": false,
          ...
        }
      }
    }

NOTE ON LIVE VERIFICATION: on this machine `gh` (v2.108.0) IS installed but
`gh auth status` reports "You are not logged into any GitHub hosts", and no
GH_TOKEN/GITHUB_TOKEN is set. Because the owner's GitHub login cannot be done
non-interactively (it needs a browser / the owner's own account), the live
response could not be inspected here. The parser therefore reads the value
defensively from several known fields in priority order (`remaining`,
`quota_remaining`, then `entitlement * percent_remaining / 100`, then
`percent_remaining` alone) and fails closed with a clear `error_result()` if
none are present or if the shape changes. Because the endpoint is
undocumented, GitHub can change or remove it without notice.

AUTH: this collector never stores or reads a GitHub token itself. `gh` uses
the owner's existing CLI login session (or GH_TOKEN / GITHUB_TOKEN if the
owner has exported one, which `gh` honours automatically). `GITHUB_COPILOT_TOKEN`
in `.env.example` is no longer required (kept only for back-compat).

MANUAL STEPS (when the card shows an error):
  - `gh` not installed:  winget install --id GitHub.cli
  - `gh` not logged in:  gh auth login
Both are reported verbatim in the returned error message, and every failure
path (not found, not authenticated, timeout, non-zero exit, invalid JSON,
missing fields, unexpected payload shape) returns `error_result()` -- this
`collect()` never raises.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import shutil
import subprocess
from typing import Any, Optional, Tuple

from .base import CollectorResult, error_result, ok_result
from ._cli_env import build_cli_env
from .pty_cleanup import register_process, unregister_process

SOURCE_NAME = "github_copilot"

_ENDPOINT = "/copilot_internal/user"
_TIMEOUT_SECONDS = 15.0
_ERR_SNIPPET_CHARS = 400

# `gh` only needs its own auth/config/network variables; never the full
# backend environment (which contains DeepSeek/TuziAPI/VPN credentials).
_GH_ENV_VARS: tuple[str, ...] = (
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "GH_ENTERPRISE_TOKEN",
    "GITHUB_ENTERPRISE_TOKEN",
    "GH_HOST",
    "GH_CONFIG_DIR",
    "GH_PROMPT_DISABLED",
    "GH_NO_UPDATE_NOTIFIER",
    "GH_PAGER",
    "GH_DEBUG",
    "NO_COLOR",
    "CLICOLOR",
)

_GH_NOT_FOUND_MSG = (
    "`gh` CLI not found. Install it once with "
    "`winget install --id GitHub.cli` (or see https://cli.github.com/), "
    "then run `gh auth login`; this card will then update automatically."
)
_GH_NOT_LOGGED_IN_MSG = (
    "GitHub CLI is installed but not logged in. Run `gh auth login` once in "
    "a terminal with your own GitHub account (interactive browser/device "
    "flow); this card will then update automatically -- no token needs to be "
    "added to .env."
)


def _find_gh() -> Optional[str]:
    """Locate the `gh` executable on PATH (plus default Windows install dirs)."""
    found = shutil.which("gh")
    if found:
        return found
    if os.name == "nt":
        for base in (os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
            if not base:
                continue
            candidate = os.path.join(base, "GitHub CLI", "gh.exe")
            if os.path.isfile(candidate):
                return candidate
    return None


def _gh_command(gh_path: str) -> list[str]:
    """Build the argv for `gh api /copilot_internal/user`."""
    args = ["api", _ENDPOINT]
    if os.name == "nt" and gh_path.lower().endswith((".cmd", ".bat")):
        # CreateProcess cannot execute a .cmd/.bat directly, so go via cmd.exe.
        comspec = os.environ.get("COMSPEC") or "cmd.exe"
        return [comspec, "/d", "/c", gh_path, *args]
    return [gh_path, *args]


def _snippet(text: str) -> str:
    text = (text or "").strip()
    if len(text) > _ERR_SNIPPET_CHARS:
        return text[:_ERR_SNIPPET_CHARS] + "..."
    return text


def _run_gh(gh_path: str) -> subprocess.CompletedProcess:
    """Run the gh command synchronously (called in a worker thread)."""
    # Explicit minimal environment: do not inherit the dashboard's secrets.
    env = build_cli_env(_GH_ENV_VARS)
    # Prevent gh from trying to prompt/update in a background poller.
    env.setdefault("GH_PROMPT_DISABLED", "1")
    env.setdefault("GH_NO_UPDATE_NOTIFIER", "1")
    env.setdefault("NO_COLOR", "1")
    argv = _gh_command(gh_path)
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    # Track the live child so a backend shutdown can kill it even while
    # communicate() is blocked here (see pty_cleanup.cleanup_active_sessions).
    register_process(proc)
    try:
        try:
            stdout, stderr = proc.communicate(timeout=_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            try:
                if os.name == "nt" and proc.pid:
                    subprocess.run(
                        ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        env=build_cli_env(),
                        timeout=3,
                    )
                else:
                    proc.kill()
            except Exception:  # noqa: BLE001
                pass
            try:
                proc.communicate(timeout=2)
            except Exception:  # noqa: BLE001
                pass
            raise
        return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)
    finally:
        unregister_process(proc)


def _looks_like_auth_failure(returncode: int, combined_output: str) -> bool:
    out = combined_output.lower()
    # `gh api` exits 4 when authentication is required; also match gh's
    # stable human-readable prompts for the not-logged-in cases.
    return returncode == 4 or any(
        marker in out
        for marker in (
            "gh auth login",
            "not logged into any github hosts",
            "requires authentication",
            "authentication token",
            "http 401",
            "bad credentials",
        )
    )


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _extract_premium_quota(payload: Any) -> Tuple[Optional[float], str]:
    """
    Pull the premium-request remaining quota out of the
    `/copilot_internal/user` JSON payload.

    Returns `(value, unit)`. Raises `ValueError` with a precise message when
    the payload does not have the expected fields (so collect() can return a
    clear error_result instead of reporting a wrong number).
    """
    if not isinstance(payload, dict):
        raise ValueError(
            f"unexpected response JSON type {type(payload).__name__}, expected object"
        )

    snapshots = payload.get("quota_snapshots")
    if not isinstance(snapshots, dict):
        raise ValueError(
            "response has no 'quota_snapshots' object "
            f"(top-level keys: {sorted(payload.keys())})"
        )

    quota = snapshots.get("premium_interactions")
    if not isinstance(quota, dict):
        raise ValueError(
            "response has no 'quota_snapshots.premium_interactions' object "
            f"(quota_snapshots keys: {sorted(snapshots.keys())})"
        )

    if quota.get("unlimited") is True:
        # Unlimited plan: no finite remaining number to display.
        return None, "unlimited"

    remaining = quota.get("remaining")
    if not _is_number(remaining):
        remaining = quota.get("quota_remaining")
    if _is_number(remaining):
        if not math.isfinite(float(remaining)):
            raise ValueError(f"non-finite remaining quota value: {remaining!r}")
        return float(remaining), "requests"

    entitlement = quota.get("entitlement")
    percent_remaining = quota.get("percent_remaining")
    if _is_number(entitlement) and _is_number(percent_remaining):
        computed = round(float(entitlement) * float(percent_remaining) / 100.0, 2)
        if not math.isfinite(computed):
            raise ValueError(
                "non-finite computed Copilot quota from entitlement/percent_remaining"
            )
        return computed, "requests"
    if _is_number(percent_remaining):
        if not math.isfinite(float(percent_remaining)):
            raise ValueError(f"non-finite percent_remaining value: {percent_remaining!r}")
        return float(percent_remaining), "%"

    raise ValueError(
        "response 'quota_snapshots.premium_interactions' has no numeric "
        "remaining/quota_remaining/percent_remaining/entitlement field "
        f"(keys: {sorted(quota.keys())})"
    )


async def collect() -> CollectorResult:
    try:
        gh_path = _find_gh()
        if not gh_path:
            return error_result(
                SOURCE_NAME,
                unit="requests",
                error=_GH_NOT_FOUND_MSG,
                raw={"reason": "gh_not_found"},
            )

        try:
            proc = await asyncio.to_thread(_run_gh, gh_path)
        except subprocess.TimeoutExpired:
            return error_result(
                SOURCE_NAME,
                unit="requests",
                error=(
                    f"`gh api {_ENDPOINT}` timed out after {_TIMEOUT_SECONDS:g}s; "
                    "check network connectivity to api.github.com."
                ),
                raw={"reason": "timeout", "timeout_seconds": _TIMEOUT_SECONDS},
            )
        except (FileNotFoundError, OSError) as exc:
            return error_result(
                SOURCE_NAME,
                unit="requests",
                error=f"Could not execute `gh`: {exc}. {_GH_NOT_FOUND_MSG}",
                raw={"reason": "exec_failed", "detail": str(exc)},
            )

        stdout = proc.stdout or ""
        stderr = proc.stderr or ""

        if proc.returncode != 0:
            combined = f"{stderr}\n{stdout}"
            if _looks_like_auth_failure(proc.returncode, combined):
                return error_result(
                    SOURCE_NAME,
                    unit="requests",
                    error=_GH_NOT_LOGGED_IN_MSG,
                    raw={
                        "reason": "not_authenticated",
                        "exit_code": proc.returncode,
                        "stderr": _snippet(combined),
                    },
                )
            return error_result(
                SOURCE_NAME,
                unit="requests",
                error=(
                    f"`gh api {_ENDPOINT}` failed with exit code {proc.returncode}: "
                    f"{_snippet(combined) or '(no output)'}"
                ),
                raw={
                    "exit_code": proc.returncode,
                    "stdout": _snippet(stdout),
                    "stderr": _snippet(stderr),
                },
            )

        try:
            payload = json.loads(stdout)
        except (json.JSONDecodeError, TypeError) as exc:
            return error_result(
                SOURCE_NAME,
                unit="requests",
                error=(
                    f"`gh api {_ENDPOINT}` returned invalid JSON: {exc}"
                ),
                raw={
                    "reason": "bad_json",
                    "stdout": _snippet(stdout),
                    "stderr": _snippet(stderr),
                },
            )

        try:
            value, unit = _extract_premium_quota(payload)
        except ValueError as exc:
            return error_result(
                SOURCE_NAME,
                unit="requests",
                error=f"Unexpected Copilot quota response: {exc}",
                raw=payload,
            )

        return ok_result(SOURCE_NAME, value, unit, raw=payload)

    except Exception as exc:  # noqa: BLE001 - collector contract: never raise
        return error_result(
            SOURCE_NAME,
            unit="requests",
            error=f"github_copilot collector error: {exc}",
            raw={"reason": "unexpected_exception", "detail": str(exc)},
        )
