"""Registry and best-effort cleanup of active collector child processes.

Collectors that drive an interactive CLI (``codex`` / ``antigravity`` via
pywinpty/ConPTY) or a subprocess (``github_copilot`` -> ``gh``) may be in the
middle of a poll when the desktop backend is asked to shut down.  Electron's
parent watchdog in ``electron/backend_entry.py`` exits with ``os._exit(0)`` as
soon as the stdin pipe closes, which skips every collector's
``finally: _terminate_pty(proc)`` block.  Without a registry, the CLI children
can outlive the Electron app.

Collectors register a live session right after spawning it and unregister when
they finish.  Shutdown hooks call :func:`cleanup_active_sessions`, which gives
every active session a bounded chance to terminate (including the whole
Windows process tree via ``taskkill /T /F``) before the backend process exits.
"""

from __future__ import annotations

import atexit
import os
import signal
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple

from ._cli_env import build_cli_env

# Length of the bounded cleanup window used by the shutdown hooks.
DEFAULT_CLEANUP_TIMEOUT_S = 1.5

_lock = threading.Lock()
# id(proc) -> (proc, optional module-specific terminate function)
_sessions: Dict[int, Tuple[Any, Optional[Callable[[Any], None]]]] = {}
_atexit_registered = False


def _is_alive(proc: Any) -> bool:
    try:
        return bool(proc.isalive())
    except Exception:  # noqa: BLE001 - dead/closed PTY handle
        return False


def _kill_process_tree(pid: Any) -> None:
    """Hard-kill ``pid`` and its descendants (``taskkill /T /F`` on Windows)."""
    try:
        pid_int = int(pid)
    except Exception:  # noqa: BLE001
        return
    if pid_int <= 0:
        return
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid_int), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=build_cli_env(),
                timeout=5,
            )
        except Exception:  # noqa: BLE001
            pass
    else:
        try:
            os.kill(pid_int, signal.SIGKILL)
        except Exception:  # noqa: BLE001
            pass


def _force_terminate(proc: Any) -> None:
    """Last-resort synchronous termination + handle cleanup for any child."""
    pid = getattr(proc, "pid", None)
    terminate = getattr(proc, "terminate", None)
    if callable(terminate):
        try:
            terminate(force=True)
        except TypeError:
            try:
                terminate()
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            pass
    if pid:
        _kill_process_tree(pid)
    # PTY handles (pywinpty) must be closed to release their socket/agent.
    close = getattr(proc, "close", None)
    if callable(close):
        try:
            close(force=True)
        except Exception:  # noqa: BLE001
            try:
                close()
            except Exception:  # noqa: BLE001
                pass


def register_session(
    proc: Any, terminate_fn: Optional[Callable[[Any], None]] = None
) -> None:
    """Track an active PTY/child process until it is cleaned up."""
    if proc is None:
        return
    with _lock:
        _sessions[id(proc)] = (proc, terminate_fn)


def unregister_session(proc: Any) -> None:
    """Stop tracking ``proc`` (called from the collector's cleanup path)."""
    if proc is None:
        return
    with _lock:
        _sessions.pop(id(proc), None)


# Explicit aliases used by the PTY collectors and the subprocess collector.
register_pty = register_session
unregister_pty = unregister_session
register_process = register_session
unregister_process = unregister_session


def active_session_count() -> int:
    with _lock:
        return len(_sessions)


def cleanup_active_sessions(timeout: float = DEFAULT_CLEANUP_TIMEOUT_S) -> int:
    """Terminate every tracked session within ``timeout`` seconds.

    Each session's own terminate function runs in a daemon thread so the
    overall shutdown is bounded even if one of them blocks.  Anything still
    registered when the budget expires is hard-killed (process tree + close),
    then its entry is removed.  Safe to call more than once.
    """
    with _lock:
        entries = list(_sessions.items())
    if not entries:
        return 0

    deadline = time.monotonic() + max(0.0, float(timeout))
    threads: list[threading.Thread] = []

    def _run(proc: Any, terminate_fn: Optional[Callable[[Any], None]]) -> None:
        try:
            if terminate_fn is not None:
                terminate_fn(proc)
            else:
                _force_terminate(proc)
        except Exception:  # noqa: BLE001
            pass
        finally:
            unregister_session(proc)

    for _key, (proc, terminate_fn) in entries:
        thread = threading.Thread(
            target=_run,
            args=(proc, terminate_fn),
            name="mts-session-cleanup",
            daemon=True,
        )
        thread.start()
        threads.append(thread)

    for thread in threads:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        thread.join(remaining)

    # Hard-kill anything from our snapshot that is still running/registered.
    with _lock:
        leftovers = [proc for proc, _fn in _sessions.values()]
    for proc in leftovers:
        try:
            _force_terminate(proc)
        except Exception:  # noqa: BLE001
            pass
        unregister_session(proc)
    return len(entries)


def register_atexit_cleanup(timeout: float = DEFAULT_CLEANUP_TIMEOUT_S) -> None:
    """Ensure normal interpreter exit also cleans up active sessions."""
    global _atexit_registered
    with _lock:
        if _atexit_registered:
            return
        _atexit_registered = True
    atexit.register(lambda: cleanup_active_sessions(timeout))


def install_signal_handlers(timeout: float = DEFAULT_CLEANUP_TIMEOUT_S) -> None:
    """Chain cleanup in front of the current SIGINT/SIGTERM/SIGHUP handlers."""
    for name in ("SIGINT", "SIGTERM", "SIGBREAK", "SIGHUP"):
        signum = getattr(signal, name, None)
        if signum is None:
            continue
        try:
            previous = signal.getsignal(signum)
        except Exception:  # noqa: BLE001
            continue
        if getattr(previous, "_mts_cleanup_handler", False):
            continue

        def _make_handler(prev: Any, sig: int) -> Callable[..., None]:
            def _handler(signum: int, frame: Any) -> None:
                cleanup_active_sessions(timeout)
                if callable(prev):
                    prev(signum, frame)
                elif prev == signal.SIG_DFL:
                    try:
                        signal.signal(signum, signal.SIG_DFL)
                        os.kill(os.getpid(), signum)
                    except Exception:  # noqa: BLE001
                        pass

            try:
                _handler._mts_cleanup_handler = True  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
            return _handler

        try:
            signal.signal(signum, _make_handler(previous, signum))
        except (ValueError, OSError):  # not main thread / unsupported signal
            continue


def install_shutdown_hooks(timeout: float = DEFAULT_CLEANUP_TIMEOUT_S) -> None:
    """Install atexit + signal cleanup hooks (idempotent per hook)."""
    register_atexit_cleanup(timeout)
    install_signal_handlers(timeout)
