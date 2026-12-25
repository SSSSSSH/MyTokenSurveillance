"""
Codex collector.

"Codex" here is OpenAI's Codex coding agent/CLI, which almost all users
(including this project's `.codex` install on this machine) authenticate
to via a ChatGPT account login (`auth_mode = "chatgpt"` in
`~/.codex/auth.json`) rather than a pay-per-token `OPENAI_API_KEY`. Codex
usage in that mode is metered against the ChatGPT plan's rolling usage
limits (shown in the Codex CLI/IDE UI as "5h" / weekly / monthly
percentages), not a billable dollar balance.

HOW THIS COLLECTOR WORKS (real terminal automation)
---------------------------------------------------
There is no documented HTTP API for a personal/ChatGPT-plan Codex user's
remaining usage/quota. Instead, this collector drives the real `codex`
CLI binary (found via `command -v codex` / `shutil.which("codex")`) in a
hidden pseudo-terminal (ConPTY via the `pywinpty` package on Windows):

  1. spawn `codex` interactively under the PTY;
  2. wait until its interactive composer is ready (handling the
     first-run folder trust prompt / recap popup if they appear);
  3. type `/status` and press Enter -- the Codex TUI then renders its
     "Session status" panel containing the live quota line, e.g.
        Monthly limit:  [███████████████████░] 95% left (resets 16:42 on 13 Jan)
     (on paid plans this panel shows the 5h / weekly limit lines);
  4. strip the ANSI/VT escape codes from the captured terminal text and
     parse the `NN% left` limit line(s);
  5. always terminate the PTY session in a `finally` block so no codex
     process is left running, success or failure.

The whole operation is bounded by a firm timeout (see `_OVERALL_TIMEOUT_S`)
and runs in a worker thread so it never blocks the async event loop or
hangs the poll loop. All failures (binary missing, pywinpty missing, PTY
spawn failure, timeout waiting for the TUI / panel, parse failure) return
`error_result(...)` with a useful message; nothing is allowed to raise.

NOTE on `/usage` vs `/status` (verified live against codex-cli 0.180.0 on
this machine): the original research pointed at the `/usage` slash
command, but in this CLI version `/usage` opens an "Account usage and
resets" analytics menu (View analytics / Redeem reset / Recap) whose
Plan tab says "Limit history isn't available yet" -- it does not render
the current remaining-quota percentage. The `/status` slash command is
the panel that actually renders the live limit/percentage line
(`Monthly limit: [bar] 95% left ...`), so that is what we send. Both are
the same hidden-PTY terminal-automation technique; if a future Codex
version moves the percentage again, inspect the real captured text
(`raw["panel"]`) and adjust `_PCT_RE` / `_LIMIT_WORD_RE` / the command sent.

The value returned is the lowest percent-remaining across the limit
line(s) the panel displays (the most constrained window, which is what a
low-balance dashboard card should flag); all parsed limits and the
stripped panel text are kept in `raw` for debugging. Unit is `%`.
"""

from __future__ import annotations

import asyncio
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Optional

from .base import CollectorResult, error_result, ok_result
from ._cli_env import build_cli_env
from .pty_cleanup import register_pty, unregister_pty

SOURCE_NAME = "codex"
UNIT = "%"

# Firm caps (seconds). A normal poll takes ~4s on this machine; these are
# worst-case limits so a misbehaving CLI/PTY can never hang the poll loop.
_OVERALL_TIMEOUT_S = 15.0
_READY_TIMEOUT_S = 8.0
_PANEL_TIMEOUT_S = 4.0
# Async wrapper timeout: slightly above the internal cap so the thread's
# own deadline/cleanup normally wins.
_ASYNC_TIMEOUT_S = _OVERALL_TIMEOUT_S + 5.0
# Short per-read timeout so the worker thread is always interruptible; on an
# async timeout we set its stop_event and wait at most this long for it to
# finish PTY cleanup and exit (instead of leaving it detached in the executor).
_POLL_SLICE_SECONDS = 0.05
_ASYNC_CLEANUP_GRACE_S = 5.0

# Terminal geometry: wide enough that the /status panel renders its
# "label: [bar] NN% left (resets ...)" line on one line.
_PTY_ROWS = 50
_PTY_COLS = 200

# Strip CSI (colors, cursor moves), OSC (titles/hyperlinks; BEL or ST
# terminated), charset selection and keypad sequences.
_ANSI_RE = re.compile(
    r"\x1b\[[0-9;?]*[a-zA-Z]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\x1b[\(\)][0-9A-Za-z]"
    r"|\x1b[=>]"
)

# Quota lines rendered by the Codex `/status` panel look like:
#   "Monthly limit:       [███████████████████░] 95% left (resets 16:42 on 13 Jan)"
#   "5h limit: [████░░] 40% left"
# The TUI positions text with absolute cursor escapes (removed by
# _strip_ansi), so spaces/case/word-boundaries around "limit" and the
# percentage are not always intact in the stripped text. We therefore
# anchor on the unambiguous "NN% left/remaining" part and require the word
# "limit" shortly before it (ignoring an optional progress bar between).
_PCT_RE = re.compile(
    r"(?P<pct>\d{1,3}(?:\.\d+)?)\s*%\s*(?P<word>left|remaining)\b",
    re.IGNORECASE,
)
_LIMIT_WORD_RE = re.compile(r"limit\s*[:\uFF1A]?\s*(?:\[[^\]\n]{1,80}\]\s*)?$", re.IGNORECASE)
_RESETS_RE = re.compile(r"\(resets?\s*([^)\n]{1,60})\)", re.IGNORECASE)

# Codex CLI reads its own state dir (auth.json lives there) and optional
# OpenAI credentials; it never needs the dashboard's .env secrets.
_CODEX_ENV_VARS: tuple[str, ...] = (
    "CODEX_HOME",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "OPENAI_ORG_ID",
    "OPENAI_PROJECT_ID",
)


class _CollectError(Exception):
    """Internal failure carrying a short user-facing message + debug raw."""

    def __init__(self, message: str, raw: Any = None):
        super().__init__(message)
        self.message = message
        self.raw = raw


def _strip_ansi(text: str) -> str:
    """Remove ANSI/VT escape sequences and carriage returns from PTY output."""
    return _ANSI_RE.sub("", text).replace("\r", "")


def _tail(text: str, limit: int = 1200) -> str:
    """Last `limit` characters of `text`, for error diagnostics."""
    text = _strip_ansi(text)
    return text[-limit:] if len(text) > limit else text


def _arch_token() -> str:
    machine = platform.machine().lower()
    if machine in ("amd64", "x86_64", "x64"):
        return "x86_64"
    if machine in ("arm64", "aarch64"):
        return "aarch64"
    return machine


def _find_windows_native_exe(shim: str) -> Optional[str]:
    """
    npm's global `codex` on Windows is a `codex.cmd` Node wrapper that
    spawns the real native `codex.exe` from the `@openai/codex` /
    `@openai/codex-win32-*` package tree. Prefer that exact native
    executable (cleaner PTY process + process-tree termination than going
    through cmd.exe + node), resolved the same way the wrapper's
    `bin/codex.js` does: package-local platform dep first, then hoisted.
    (Do not rglob all of node_modules/@openai -- an interrupted npm update
    can leave a stale hidden `.codex-*` staging dir with an older build.)
    """
    shim_path = Path(shim)
    # e.g. C:\Users\<user>\AppData\Roaming\npm\codex.cmd
    npm_root = shim_path.parent
    arch = _arch_token()
    if arch == "x86_64":
        target_triple, platform_pkg = "x86_64-pc-windows-msvc", "codex-win32-x64"
    elif arch == "aarch64":
        target_triple, platform_pkg = "aarch64-pc-windows-msvc", "codex-win32-arm64"
    else:
        return None

    openai_root = npm_root / "node_modules" / "@openai"
    codex_pkg = openai_root / "codex"
    candidates = [
        # npm normal layout: nested optional dependency under @openai/codex.
        codex_pkg / "node_modules" / "@openai" / platform_pkg / "vendor" / target_triple / "bin" / "codex.exe",
        # hoisted optional dependency next to @openai/codex.
        openai_root / platform_pkg / "vendor" / target_triple / "bin" / "codex.exe",
        # older layout: vendor bundled directly in @openai/codex.
        codex_pkg / "vendor" / target_triple / "bin" / "codex.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def _resolve_codex_command() -> list[str]:
    """
    Resolve the `codex` CLI to an argv prefix suitable for PTY spawn.
    Raises `_CollectError` with a clear message when it cannot be found.
    """
    exe = shutil.which("codex")
    if not exe:
        raise _CollectError(
            "Codex CLI binary not found on PATH (`codex`). Install it "
            "(e.g. `npm install -g @openai/codex`) and make sure `codex` is "
            "on the PATH of the process running this backend.",
            raw={"reason": "codex_binary_not_found"},
        )

    if sys.platform == "win32":
        suffix = Path(exe).suffix.lower()
        if suffix == ".exe":
            return [exe]
        native = _find_windows_native_exe(exe)
        if native:
            return [native]
        # Fall back to running the npm shim through cmd.exe inside the PTY.
        if suffix in (".cmd", ".bat"):
            return [os.environ.get("COMSPEC", "cmd.exe"), "/c", exe]
    return [exe]


def _is_alive(proc: Any) -> bool:
    try:
        return bool(proc.isalive())
    except Exception:  # noqa: BLE001 - dead/closed PTY handle
        return False


def _is_cancelled(stop_event: Optional[threading.Event]) -> bool:
    return stop_event is not None and stop_event.is_set()


def _sleep(stop_event: Optional[threading.Event], seconds: float) -> None:
    """Sleep unless cancelled; raises _CollectError promptly when cancelled."""
    if stop_event is not None:
        if stop_event.wait(seconds):
            raise _CollectError("Codex collection cancelled (timeout)", raw={"reason": "cancelled"})
    else:
        time.sleep(seconds)


def _read_pty_chunk(proc: Any, timeout: float = _POLL_SLICE_SECONDS) -> Optional[str]:
    """
    Bounded read from the PTY reader socket.

    pywinpty's PtyProcess.read() blocks in recv() and then loops recv(1)
    forever if a chunk ends mid-UTF-8 sequence (truncated/malformed bytes).
    Read the underlying socket directly with a short timeout and decode
    defensively instead, so the call always returns within `timeout`.
    Returns "" on timeout/no data, None on EOF/closed/error.
    """
    fileobj = getattr(proc, "fileobj", None)
    if fileobj is None:
        return None
    try:
        fileobj.settimeout(max(0.01, timeout))
    except Exception:  # noqa: BLE001 - no usable socket; do not risk an unbounded read
        return None
    try:
        data = fileobj.recv(8192)
    except TimeoutError:
        return ""
    except (OSError, ValueError):
        return None
    if not data:
        return None
    if data == b"0011Ignore":
        return ""
    return data.decode("utf-8", errors="replace")


def _drain(
    proc: Any,
    hard_deadline: float,
    idle: float = 0.25,
    max_wait: float = 0.75,
    stop_event: Optional[threading.Event] = None,
) -> str:
    """
    Non-blocking read of whatever the PTY has produced for up to `max_wait`
    seconds (bounded by `hard_deadline`), stopping early after `idle`
    seconds of silence or on EOF. Polls pywinpty's reader socket with a short
    per-read timeout and checks `stop_event`, so async-level cancellation
    makes this worker thread exit promptly.
    """
    chunks: list[str] = []
    now = time.monotonic()
    stop_at = min(hard_deadline, now + max_wait)
    last_data = now
    while True:
        if _is_cancelled(stop_event):
            raise _CollectError("Codex collection cancelled (timeout)", raw={"reason": "cancelled"})
        now = time.monotonic()
        if now >= stop_at:
            break
        timeout = min(_POLL_SLICE_SECONDS, max(0.01, stop_at - now))
        chunk = _read_pty_chunk(proc, timeout)
        if chunk is None:
            break
        if chunk:
            chunks.append(chunk)
            last_data = time.monotonic()
        else:
            if not _is_alive(proc):
                break
            if time.monotonic() - last_data > idle:
                break
    return "".join(chunks)


def _send_enter(proc: Any) -> None:
    try:
        proc.write("\r")
    except Exception:  # noqa: BLE001
        pass


def _send_text_then_enter(
    proc: Any,
    text: str,
    hard_deadline: float,
    stop_event: Optional[threading.Event] = None,
) -> str:
    """
    Type a slash command like a human and submit it. Sending "/status\\r"
    in one write is unreliable in codex-cli 0.180.0 (the TUI can read both
    together as one input chunk and leave `/status` sitting in the
    composer), so write the text, wait until the TUI has actually echoed
    it in its composer / slash-command popup, pause a beat, then send
    Enter as a separate keypress. Returns the output drained while waiting.
    """
    echo_text = ""
    for attempt in range(2):
        if _is_cancelled(stop_event):
            raise _CollectError("Codex collection cancelled (timeout)", raw={"reason": "cancelled"})
        proc.write(text)
        echo_deadline = min(hard_deadline, time.monotonic() + 1.8)
        start = time.monotonic()
        echoed = False
        while time.monotonic() < echo_deadline:
            chunk = _drain(
                proc, echo_deadline, idle=0.12, max_wait=0.25, stop_event=stop_event
            )
            if chunk:
                echo_text += chunk
                if text in _strip_ansi(echo_text):
                    echoed = True
                    break
            elif not _is_alive(proc):
                break
            if time.monotonic() - start > 1.2 and not echoed:
                break
        if echoed or attempt == 1:
            _sleep(stop_event, 0.15)
            proc.write("\r")
            return echo_text
        # TUI didn't echo the text (still starting?); clear any partial
        # input and retry once after a short pause.
        try:
            proc.write("\x15")
        except Exception:  # noqa: BLE001
            pass
        _sleep(stop_event, 0.35)
        echo_text += _drain(
            proc, hard_deadline, idle=0.1, max_wait=0.35, stop_event=stop_event
        )
    _sleep(stop_event, 0.15)
    proc.write("\r")
    return echo_text


def _terminate_pty(proc: Any) -> None:
    """Best-effort clean termination of the PTY session and its process."""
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
            # we never leave an orphaned codex.exe behind.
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


def _parse_limits(text: str) -> list[dict[str, Any]]:
    """
    Parse quota lines like "... limit: [bar] 95% left (resets ...)" out of
    ANSI-stripped terminal text. Returns one dict per distinct
    (label, percent, resets) match, in display order.
    """
    limits: list[dict[str, Any]] = []
    seen: set[tuple[str, float, Optional[str]]] = set()
    for m in _PCT_RE.finditer(text):
        prefix = text[max(0, m.start() - 120): m.start()]
        lm = _LIMIT_WORD_RE.search(prefix)
        if not lm:
            continue
        before_limit = prefix[: lm.start()]
        # Pull a human-friendly label from the tail of the text before
        # "limit" (cursor positioning may have glued words together, e.g.
        # "esc closeMonthlylimit" -> recognize "monthly").
        ctx = before_limit[-32:].lower()
        label = "limit"
        for name in (
            "monthly limit",
            "weekly limit",
            "daily limit",
            "5-hour limit",
            "5h limit",
            "session limit",
            "usage limit",
        ):
            if name.replace(" limit", "") in ctx:
                label = name
                break
        if label == "limit":
            raw_label = re.sub(r"[^A-Za-z0-9 /-]+", " ", before_limit[-32:]).strip()
            last = raw_label.split(" ")[-1] if raw_label else ""
            if last:
                label = f"{last} limit"
        try:
            pct = float(m.group("pct"))
        except ValueError:
            continue
        if not (0.0 <= pct <= 100.0):
            continue
        resets: Optional[str] = None
        tail = text[m.end(): m.end() + 100]
        rm = _RESETS_RE.search(tail)
        if rm:
            resets = rm.group(1).strip()
        key = (label.lower(), pct, resets)
        if key in seen:
            continue
        seen.add(key)
        limits.append({"label": label, "percent_left": pct, "resets": resets})
    return limits


def _collect_sync(stop_event: Optional[threading.Event] = None) -> CollectorResult:
    """Synchronous implementation; always returns a CollectorResult."""
    started = time.monotonic()
    overall_deadline = started + _OVERALL_TIMEOUT_S
    proc: Any = None
    raw_capture = ""

    try:
        if _is_cancelled(stop_event):
            raise _CollectError("Codex collection cancelled (timeout)", raw={"reason": "cancelled"})
        argv = _resolve_codex_command()

        # Import lazily so a missing/non-Windows pywinpty surfaces as a
        # clean error_result instead of breaking module import / the app.
        try:
            from winpty import PtyProcess  # type: ignore
        except Exception as exc:  # noqa: BLE001 - ImportError or DLL load error
            raise _CollectError(
                "Python package `pywinpty` is required to drive the Codex CLI "
                f"under a pseudo-terminal (PTY), but it could not be imported: {exc}. "
                "Install it with `pip install pywinpty` (it is in requirements.txt).",
                raw={"reason": "pywinpty_unavailable", "detail": str(exc)},
            ) from exc

        # Run from the temp directory: /status needs no project context, and
        # an empty non-git folder avoids Codex's per-project folder-trust
        # prompt (and avoids touching any project's trust settings).
        try:
            cwd = tempfile.gettempdir()
        except Exception:  # noqa: BLE001
            cwd = os.path.expanduser("~")

        try:
            proc = PtyProcess.spawn(
                argv,
                cwd=cwd,
                env=build_cli_env(_CODEX_ENV_VARS),
                dimensions=(_PTY_ROWS, _PTY_COLS),
            )
        except Exception as exc:  # noqa: BLE001
            raise _CollectError(
                f"Failed to spawn `codex` under a pseudo-terminal (PTY): {exc}",
                raw={"reason": "pty_spawn_failed", "argv": argv, "detail": str(exc)},
            ) from exc
        try:
            proc.fileobj.settimeout(_POLL_SLICE_SECONDS)
        except Exception:  # noqa: BLE001 - _read_pty_chunk also sets it per call
            pass
        register_pty(proc, _terminate_pty)

        # --- Phase 1: wait until the interactive composer is ready. ---------
        ready_deadline = min(overall_deadline, time.monotonic() + _READY_TIMEOUT_S)
        recent = ""  # rolling stripped text of the current TUI frame(s)
        trust_handled = False
        recap_handled = False
        ready = False

        while time.monotonic() < ready_deadline:
            chunk = _drain(
                proc, ready_deadline, idle=0.2, max_wait=1.0, stop_event=stop_event
            )
            if chunk:
                raw_capture += chunk
                recent = (_strip_ansi(recent) + _strip_ansi(chunk))[-4000:]
            else:
                if not _is_alive(proc):
                    break

            low = recent.lower()
            if (
                "trust this folder" in low
                and "trust and continue" in low
                and not trust_handled
            ):
                # Default highlighted option is "1. Trust and continue".
                _send_enter(proc)
                trust_handled = True
                recent = ""
                continue
            if "codex recap" in low and "esc" in low and not recap_handled:
                # First-run "Your 2026 Codex Recap" promo overlay; dismiss it.
                try:
                    proc.write("\x1b")
                except Exception:  # noqa: BLE001
                    pass
                recap_handled = True
                recent = ""
                continue
            if "ask codex to do anything" in low:
                ready = True
                break

        if not ready:
            tail = _tail(raw_capture)
            low_tail = tail.lower()
            hint = ""
            if ("sign in" in low_tail or "log in" in low_tail or "login" in low_tail):
                hint = (
                    " The Codex CLI looks logged out -- run `codex` in a "
                    "terminal and log in with your ChatGPT account first."
                )
            raise _CollectError(
                "Timed out waiting for the Codex interactive prompt "
                f"(is `codex` working / logged in?).{hint}",
                raw={
                    "reason": "timeout_waiting_for_prompt",
                    "panel": tail,
                    "duration_s": round(time.monotonic() - started, 2),
                },
            )

        # Let the composer settle, then open the status/quota panel.
        _sleep(stop_event, 0.3)
        raw_capture += _drain(
            proc, overall_deadline, idle=0.15, max_wait=0.5, stop_event=stop_event
        )

        try:
            raw_capture += _send_text_then_enter(
                proc, "/status", overall_deadline, stop_event=stop_event
            )
        except Exception as exc:  # noqa: BLE001
            raise _CollectError(
                f"Failed to send `/status` to the Codex PTY session: {exc}",
                raw={"reason": "pty_write_failed", "detail": str(exc)},
            ) from exc

        # --- Phase 2: wait for the "Session status" quota panel. ------------
        # On a fresh CLI process the first `/status` often says
        # "Limits: refresh requested; run /status again shortly." and asks
        # the app-server to fetch the live rate limits in the background.
        # In that case close the panel (Esc), give the refresh a moment,
        # and re-run `/status` (up to a couple of retries).
        panel_raw = ""
        panel_stripped = ""
        limits: list[dict[str, Any]] = []
        attempt = 0
        max_attempts = 3
        while attempt < max_attempts and time.monotonic() < overall_deadline:
            if attempt > 0:
                try:
                    proc.write("\x1b")  # close the open status panel
                except Exception:  # noqa: BLE001
                    pass
                # Give the background rate-limit refresh time to finish.
                _sleep(stop_event, 0.5 + 0.25 * attempt)
                raw_capture += _drain(
                    proc, overall_deadline, idle=0.12, max_wait=0.4, stop_event=stop_event
                )
                if not _is_alive(proc):
                    break
                try:
                    raw_capture += _send_text_then_enter(
                        proc, "/status", overall_deadline, stop_event=stop_event
                    )
                except Exception:  # noqa: BLE001
                    break
                panel_raw = ""
                panel_stripped = ""

            attempt_deadline = min(overall_deadline, time.monotonic() + _PANEL_TIMEOUT_S)
            attempt_started = time.monotonic()
            resent_enter = False
            while time.monotonic() < attempt_deadline:
                chunk = _drain(
                    proc, attempt_deadline, idle=0.2, max_wait=0.5, stop_event=stop_event
                )
                if chunk:
                    raw_capture += chunk
                    panel_raw += chunk
                    panel_stripped = _strip_ansi(panel_raw)
                    limits = _parse_limits(panel_stripped)
                    if limits:
                        break
                    low_panel = panel_stripped.lower()
                    if (
                        "refresh requested" in low_panel
                        or "run /status again" in low_panel
                    ):
                        # Refresh is in flight; retry `/status` shortly.
                        if time.monotonic() - attempt_started > 0.35:
                            break
                if not chunk and not _is_alive(proc):
                    break
                # Safety net: if the panel hasn't opened ~1.2s after Enter
                # (e.g. the Enter was swallowed by the composer), send Enter
                # once more.
                if (
                    not resent_enter
                    and "session status" not in panel_stripped.lower()
                    and time.monotonic() - attempt_started > 1.2
                    and _is_alive(proc)
                ):
                    try:
                        proc.write("\r")
                    except Exception:  # noqa: BLE001
                        pass
                    resent_enter = True
            if limits:
                break
            attempt += 1

        if not limits:
            tail = _tail(panel_raw or raw_capture)
            raise _CollectError(
                "Codex `/status` panel did not show a recognizable usage-limit "
                "line (expected e.g. `Monthly limit: [bar] 95% left`). The CLI "
                "may have changed its output format or the account may be logged out.",
                raw={
                    "reason": "usage_panel_not_parsed",
                    "panel": tail,
                    "duration_s": round(time.monotonic() - started, 2),
                },
            )

        # Report the most constrained displayed window (lowest % remaining).
        value = min(lim["percent_left"] for lim in limits)
        panel_text = _strip_ansi(panel_raw)
        panel_text = panel_text.strip()
        if len(panel_text) > 1500:
            panel_text = panel_text[-1500:]
        return ok_result(
            SOURCE_NAME,
            value=value,
            unit=UNIT,
            raw={
                "source": "codex /status TUI panel via PTY",
                "limits": limits,
                "panel": panel_text,
                "duration_s": round(time.monotonic() - started, 2),
            },
        )

    except _CollectError as exc:
        return error_result(SOURCE_NAME, unit=UNIT, error=exc.message, raw=exc.raw)
    except Exception as exc:  # noqa: BLE001 - collector must never raise
        return error_result(
            SOURCE_NAME,
            unit=UNIT,
            error=f"Unexpected error reading Codex usage via PTY: {exc}",
            raw={"reason": "unexpected_error", "detail": repr(exc)},
        )
    finally:
        _terminate_pty(proc)


async def collect() -> CollectorResult:
    """
    Read live Codex usage/quota by driving the `codex` CLI in a hidden PTY.
    Runs the blocking PTY work in a worker thread and is bounded by a firm
    timeout; never raises. On timeout the worker's stop_event is set and we
    wait briefly for it to terminate its PTY and exit (the read loop polls
    with a short timeout), so timed-out calls do not leak executor threads.
    """
    stop_event = threading.Event()
    future = asyncio.get_running_loop().run_in_executor(None, _collect_sync, stop_event)
    try:
        return await asyncio.wait_for(asyncio.shield(future), timeout=_ASYNC_TIMEOUT_S)
    except asyncio.TimeoutError:
        stop_event.set()
        # Give the worker thread a bounded chance to observe stop_event,
        # terminate the PTY in its finally block, and return.
        try:
            await asyncio.wait_for(asyncio.shield(future), timeout=_ASYNC_CLEANUP_GRACE_S)
        except Exception:  # noqa: BLE001 - best-effort cleanup wait
            pass
        return error_result(
            SOURCE_NAME,
            unit=UNIT,
            error=(
                f"Timed out after {_ASYNC_TIMEOUT_S:.0f}s reading Codex usage "
                "from the `codex` CLI via PTY; PTY cleanup was requested."
            ),
            raw={"reason": "overall_timeout"},
        )
    except Exception as exc:  # noqa: BLE001 - collector must never raise
        return error_result(
            SOURCE_NAME,
            unit=UNIT,
            error=f"Unexpected error in Codex collector: {exc}",
            raw={"reason": "unexpected_error", "detail": repr(exc)},
        )
