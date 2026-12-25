"""
Antigravity collector.

"Antigravity" here is Google's agentic coding IDE/CLI (built on the Gemini
models, launched publicly in November 2025) -- one of the agent providers
tracked alongside Codex/Copilot/Cursor in this dashboard.

HOW THIS WORKS (verified live on 2026-12-24 against Antigravity CLI 1.6.4)
--------------------------------------------------------------------------
Antigravity exposes no documented public REST/HTTP API for reading a
signed-in user's remaining quota, and the local state under
`~/.gemini/antigravity-cli/` does not persist the live quota either: the
`settings.json` file there holds only CLI settings (trusted workspaces, a
title hook), not quota/account numbers. The live quota is available from
the `agy` CLI itself: its TUI has a `/usage` slash command that renders a
"Models & Quota" panel with a "Weekly Limit Remaining" percentage bar
(e.g. `[####################] 99.19%` / "Refreshes in 5d 22h 54m") plus the
signed-in account and plan.

So this collector drives the real `agy` binary interactively inside a
hidden Windows pseudo-terminal (ConPTY via the `pywinpty` package -- the
same library/pattern used by the Codex collector), sends `/usage` as if
typed by a human, waits for the rendered panel, parses the percentage out
of the captured terminal text, and always terminates the PTY afterwards
so no `agy` process is left running. On this machine `agy` is on PATH at
`%LOCALAPPDATA%\\agy\\bin\\agy.exe`; we also look there directly if PATH
is unavailable to the service. Every failure (missing binary, missing
pywinpty, ConPTY spawn failure, timeout, not signed in, unparseable
output) is turned into `error_result(...)`; `collect()` never raises.

The reported `value` is the *lowest* "Weekly Limit Remaining" percentage
across the model groups shown in the panel (one group, "GEMINI MODELS",
for the current account), in `%`. Bounds/details (account, plan, refresh
countdown, group names, CLI version) are kept in `raw` for debugging.

ANTIGRAVITY_API_KEY / ANTIGRAVITY_COOKIE remain reserved in .env.example
but are unused: there is no HTTP endpoint to authenticate against.
"""

from __future__ import annotations

import asyncio
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Optional

from .base import CollectorResult, error_result, ok_result
from ._cli_env import build_cli_env
from .pty_cleanup import register_pty, unregister_pty

SOURCE_NAME = "antigravity"

# Firm cap for the whole drive-the-CLI operation. It runs every poll cycle,
# and a live query takes ~3s on this machine (spawn+ready ~0.4s, `/usage`
# panel ~2.5s), so 10s leaves plenty of headroom without stalling a poll.
POLL_TIMEOUT_SECONDS = 10.0
_ASYNC_TIMEOUT_S = POLL_TIMEOUT_SECONDS + 2.0
_READY_TIMEOUT_SECONDS = 5.0
_USAGE_GRACE_SECONDS = 0.3
_POLL_SLICE_SECONDS = 0.05
_ASYNC_CLEANUP_GRACE_S = 5.0
# Wide terminal so the TUI renders the canvas/panel without hard wrapping.
_PTY_DIMENSIONS = (50, 200)

# Antigravity CLI stores its login under the user's profile (~/.gemini) and
# may read Gemini/Google API vars; it must not receive the dashboard's .env
# secrets (DeepSeek/TuziAPI/VPN credentials).
_ANTIGRAVITY_ENV_VARS: tuple[str, ...] = (
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GEMINI_CONFIG_DIR",
    "ANTIGRAVITY_HOME",
)

_ANSI_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"           # CSI: colors, cursor moves, DSR, ...
    r"|\x1b\][\s\S]*?(?:\x07|\x1b\\)"    # OSC
    r"|\x1b[\(\)][0-9A-Za-z]"            # charset selection
    r"|\x1b[@-_]"                        # other 2-byte ESC sequences
)

_ACCOUNT_RE = re.compile(r"Account:\s*(\S+)")
_PLAN_RE = re.compile(r"\bPLAN\b\s+([^\r\n]+)")
_CLI_VERSION_RE = re.compile(r"Antigravity CLI\s+v?([0-9][0-9A-Za-z._-]*)")
_GROUP_RE = re.compile(r"^([A-Z][A-Z0-9 &/-]*MODELS)\s*$", re.MULTILINE)
_REFRESH_RE = re.compile(r"Refreshes in\s+([^\r\n]+)")
# "Weekly Limit Remaining" is followed by a bar and the "NN.NN%" value.
_WEEKLY_RE = re.compile(r"Weekly Limit Remaining[\s\S]{0,400}?(\d{1,3}(?:\.\d+)?)\s*%")
# Fallback if the heading/bar line wraps differently: any progress bar %.
_BAR_PERCENT_RE = re.compile(r"\[[█▓▒░■□\-#.= ]{5,}\]\s*(\d{1,3}(?:\.\d+)?)\s*%")
_LOGIN_HINT_RE = re.compile(
    r"(sign[ -]?in|log[ -]?in|not (?:logged|signed) in|authenticate|authentication required)",
    re.IGNORECASE,
)


def _strip_ansi(text: str) -> str:
    """Remove ANSI/VT escape sequences and carriage returns from PTY output."""
    return _ANSI_RE.sub("", text).replace("\r", "")


def _find_agy() -> Optional[str]:
    """Locate the Antigravity CLI binary (`agy`)."""
    candidates: list[str] = []
    on_path = shutil.which("agy")
    if on_path:
        candidates.append(on_path)
    if sys.platform == "win32":
        local_appdata = os.environ.get("LOCALAPPDATA")
        if local_appdata:
            bin_dir = os.path.join(local_appdata, "agy", "bin")
            candidates.extend([os.path.join(bin_dir, "agy.exe"), os.path.join(bin_dir, "agy")])
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return candidate
    return None


def _parse_usage(text: str) -> Optional[dict[str, Any]]:
    """Parse the rendered Antigravity `/usage` panel text.

    Returns a dict with at least `weekly_limit_remaining_percent`, or None
    if the panel/percentage was not present in `text`.
    """
    percentages: list[float] = []
    for raw in _WEEKLY_RE.findall(text):
        try:
            value = float(raw)
        except ValueError:
            continue
        if math.isfinite(value) and 0.0 <= value <= 100.0:
            percentages.append(value)
    if not percentages and "Weekly Limit Remaining" in text:
        # Heading present but layout differed; accept a rendered progress bar.
        for raw in _BAR_PERCENT_RE.findall(text):
            try:
                value = float(raw)
            except ValueError:
                continue
            if math.isfinite(value) and 0.0 <= value <= 100.0:
                percentages.append(value)
    if not percentages:
        return None

    account_match = _ACCOUNT_RE.search(text)
    plan_match = _PLAN_RE.search(text)
    refresh_match = _REFRESH_RE.search(text)
    version_match = _CLI_VERSION_RE.search(text)
    groups = list(dict.fromkeys(g.strip() for g in _GROUP_RE.findall(text)))

    parsed: dict[str, Any] = {
        "weekly_limit_remaining_percent": min(percentages),
        "all_weekly_limits_percent": percentages,
    }
    if account_match:
        parsed["account"] = account_match.group(1)
    if plan_match:
        parsed["plan"] = plan_match.group(1).strip()
    if refresh_match:
        parsed["refreshes_in"] = refresh_match.group(1).strip()
    if groups:
        parsed["model_groups"] = groups
    if version_match:
        parsed["cli_version"] = version_match.group(1)
    return parsed


def _is_ready(text: str) -> bool:
    """True once the agy TUI has painted its input prompt."""
    return "? for shortcuts" in text or "Type /" in text


def _usage_ready(text: str) -> bool:
    """True once the usage panel has rendered its quota number."""
    return _parse_usage(text) is not None


def _tail(text: str, limit: int = 600) -> str:
    """Compact single-line tail of captured output for error diagnostics."""
    compact = " ".join(text.split())
    return compact[-limit:] if len(compact) > limit else compact


class _PtySession:
    """Accumulate output from a pywinpty process with bounded reads."""

    def __init__(self, proc: Any, stop_event: Optional[threading.Event] = None) -> None:
        self.proc = proc
        self.stop_event = stop_event
        self._raw = bytearray()
        try:
            # pywinpty's read() blocks on this socket; a short timeout lets
            # us enforce wall-clock deadlines while still draining output.
            proc.fileobj.settimeout(_POLL_SLICE_SECONDS)
        except Exception:
            pass

    def text(self) -> str:
        return _strip_ansi(bytes(self._raw).decode("utf-8", errors="replace"))

    def pump_until(
        self,
        deadline: float,
        stop: Optional[Callable[[str], bool]] = None,
        grace: float = 0.0,
    ) -> str:
        """Read output until `stop(text)` is true (+ optional grace), EOF,
        or the monotonic `deadline`."""
        grace_end: Optional[float] = None
        while True:
            if self.stop_event is not None and self.stop_event.is_set():
                raise RuntimeError("Antigravity usage collection cancelled (timeout)")
            now = time.monotonic()
            if grace_end is not None:
                if now >= grace_end:
                    break
            elif now >= deadline:
                break
            try:
                chunk = self.proc.fileobj.recv(8192)
            except socket.timeout:
                continue
            except OSError:
                break
            if not chunk:
                break  # EOF: process/PTY closed
            self._raw.extend(chunk)
            if stop is not None and grace_end is None and stop(self.text()):
                if grace > 0:
                    grace_end = min(deadline, time.monotonic() + grace)
                else:
                    break
        return self.text()


def _is_alive(proc: Any) -> bool:
    try:
        return bool(proc.isalive())
    except Exception:  # noqa: BLE001 - dead/closed PTY handle
        return False


def _terminate_pty(proc: Any) -> None:
    """Best-effort cleanup so no agy process outlives a poll.

    Always closes the pywinpty handle in a ``finally`` block -- even when
    ``terminate(force=True)`` already made ``isalive()`` report False --
    because ``close()`` is what releases the ConPTY socket/winpty-agent
    handles.  On Windows a still-live PTY is hard-killed together with its
    process tree via ``taskkill /T /F`` (same pattern as ``codex.py``).
    """
    if proc is None:
        return
    try:
        try:
            unregister_pty(proc)
        except Exception:  # noqa: BLE001
            pass
        if _is_alive(proc):
            try:
                proc.terminate(force=True)
            except Exception:  # noqa: BLE001
                pass
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline and _is_alive(proc):
            time.sleep(0.05)
        if _is_alive(proc):
            # Last-resort hard kill of the whole process tree on Windows so
            # we never leave an orphaned agy.exe / winpty-agent.exe behind.
            pid = getattr(proc, "pid", None)
            if sys.platform == "win32" and pid:
                try:
                    subprocess.run(
                        ["taskkill", "/PID", str(pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        env=build_cli_env(),
                        timeout=3,
                    )
                except Exception:  # noqa: BLE001
                    pass
    finally:
        try:
            proc.close(force=True)
        except Exception:  # noqa: BLE001
            pass


def _query_usage_sync(stop_event: Optional[threading.Event] = None) -> dict[str, Any]:
    """Drive `agy` in a ConPTY and return parsed usage info.

    Runs in a worker thread (see `collect`). Raises on any failure; the
    public `collect()` converts that to `error_result(...)`. `stop_event`
    lets an async-level timeout cancel the read loop promptly so the thread
    (and its PTY cleanup in `finally`) finishes instead of leaking.
    """
    if stop_event is not None and stop_event.is_set():
        raise RuntimeError("Antigravity usage collection cancelled (timeout)")
    try:
        from winpty import Backend, PtyProcess
    except ImportError as exc:  # pragma: no cover - dependency is in requirements.txt
        raise RuntimeError(
            "pywinpty is not installed; run `pip install -r requirements.txt` "
            "(needed to drive the Antigravity CLI under ConPTY)"
        ) from exc

    agy = _find_agy()
    if not agy:
        raise RuntimeError(
            "Antigravity CLI binary 'agy' not found on PATH or at "
            "%LOCALAPPDATA%\\agy\\bin\\agy.exe"
        )

    deadline = time.monotonic() + POLL_TIMEOUT_SECONDS
    proc = None
    try:
        try:
            proc = PtyProcess.spawn(
                [agy],
                env=build_cli_env(_ANTIGRAVITY_ENV_VARS),
                dimensions=_PTY_DIMENSIONS,
                backend=Backend.ConPTY,
            )
        except Exception as exc:
            raise RuntimeError(f"failed to spawn agy under ConPTY: {exc}") from exc
        register_pty(proc, _terminate_pty)

        session = _PtySession(proc, stop_event)

        # 1) Wait for the TUI prompt (or a bounded idle-ish fallback).
        ready_deadline = min(deadline, time.monotonic() + _READY_TIMEOUT_SECONDS)
        initial = session.pump_until(ready_deadline, stop=_is_ready)
        if not proc.isalive() and not initial.strip():
            raise RuntimeError("agy exited immediately without producing output")
        if not _is_ready(initial):
            if _LOGIN_HINT_RE.search(initial):
                raise RuntimeError(
                    "Antigravity CLI is not signed in; run `agy` once and sign in "
                    f"(output: {_tail(initial)})"
                )
            if not initial.strip():
                raise RuntimeError(
                    f"agy produced no TUI output within {_READY_TIMEOUT_SECONDS:.1f}s"
                )
            # Unknown prompt rendering: try sending /usage anyway.
        if not proc.isalive():
            raise RuntimeError(
                f"agy exited before /usage could be sent (output: {_tail(initial)})"
            )

        # 2) Send `/usage` as if typed by a human.
        if stop_event is not None and stop_event.is_set():
            raise RuntimeError("Antigravity usage collection cancelled (timeout)")
        proc.write("/usage\r")

        # 3) Wait for the rendered usage panel (or the overall deadline).
        usage_text = session.pump_until(
            deadline, stop=_usage_ready, grace=_USAGE_GRACE_SECONDS
        )

        # 4) Parse the real captured panel text.
        parsed = _parse_usage(usage_text)
        if parsed is None:
            combined = initial + "\n" + usage_text
            if _LOGIN_HINT_RE.search(usage_text) or _LOGIN_HINT_RE.search(combined):
                raise RuntimeError(
                    "Antigravity CLI is not signed in or showed a login prompt "
                    f"(output: {_tail(usage_text)})"
                )
            raise RuntimeError(
                "usage panel did not render a 'Weekly Limit Remaining' "
                f"percentage in time (output: {_tail(usage_text)})"
            )
        return parsed
    finally:
        _terminate_pty(proc)


async def collect() -> CollectorResult:
    """Poll Antigravity's weekly quota by driving the live `agy` CLI."""
    stop_event = threading.Event()
    timeout = _ASYNC_TIMEOUT_S
    future = asyncio.get_running_loop().run_in_executor(
        None, _query_usage_sync, stop_event
    )
    try:
        data = await asyncio.wait_for(asyncio.shield(future), timeout=timeout)
    except asyncio.TimeoutError:
        stop_event.set()
        # Let the worker thread see stop_event, terminate its PTY in the
        # finally block, and exit (bounded by its short socket timeout).
        try:
            await asyncio.wait_for(
                asyncio.shield(future), timeout=_ASYNC_CLEANUP_GRACE_S
            )
        except Exception:  # noqa: BLE001 - best-effort cleanup wait
            pass
        return error_result(
            SOURCE_NAME,
            unit="%",
            error=(
                "Antigravity usage query timed out after "
                f"{timeout:.0f}s driving `agy` under ConPTY; PTY cleanup was requested."
            ),
            raw={"reason": "timeout"},
        )
    except Exception as exc:  # noqa: BLE001 - collector contract: never raise
        return error_result(
            SOURCE_NAME,
            unit="%",
            error=str(exc) or f"{type(exc).__name__} while querying Antigravity CLI",
            raw={"reason": "cli_drive_failed"},
        )

    try:
        value = float(data["weekly_limit_remaining_percent"])
    except Exception as exc:  # noqa: BLE001 - defensive: malformed parse result
        return error_result(
            SOURCE_NAME,
            unit="%",
            error=f"failed to parse Antigravity usage percentage: {exc}",
            raw={"reason": "parse_failed", "parsed": data},
        )
    if not math.isfinite(value):
        return error_result(
            SOURCE_NAME,
            unit="%",
            error=f"Antigravity usage percentage was not finite: {value!r}",
            raw={"reason": "parse_failed", "parsed": data},
        )

    return ok_result(SOURCE_NAME, value=value, unit="%", raw=data)
