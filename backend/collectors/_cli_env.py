"""
Minimal explicit environment builder for collector child processes.

The backend process inherits every credential the owner put in ``.env``
(``DEEPSEEK_API_KEY``, ``TUZIAPI_LOGIN_PASSWORD``, ``VPN_TRAFFIC_*``, ...).
Collectors that shell out to third-party CLIs (``gh``, ``codex``, ``agy``)
must NOT pass that whole environment to those child processes: an external
CLI (or anything it shells out to) would otherwise be able to read every
secret in the dashboard's config.

Instead, each collector passes an allowlisted environment containing only:

* the standard OS variables needed to start a process / ConPTY session on
  Windows (PATH, PATHEXT, SystemRoot, ComSpec, TEMP/TMP, user profile dirs);
* the provider-specific variables that CLI genuinely reads.

Everything else from ``os.environ`` is dropped by construction.
"""

from __future__ import annotations

import os
from typing import Iterable, Mapping, Optional

# Standard process/OS variables required for subprocess spawning and for
# Windows ConPTY/pywinpty and assorted CLI runtimes (Node, Go, Rust, .NET,
# credential stores) to locate the user's home/config directories. None of
# these are dashboard secrets.
_BASE_ENV_VARS: tuple[str, ...] = (
    "PATH",
    "PATHEXT",
    "COMSPEC",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "TEMP",
    "TMP",
    "TMPDIR",
    "USERPROFILE",
    "HOME",
    "HOMEDRIVE",
    "HOMEPATH",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "COMMONPROGRAMFILES",
    "COMMONPROGRAMFILES(X86)",
    "USERNAME",
    "USERDOMAIN",
    "OS",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "COLORTERM",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "CURL_CA_BUNDLE",
    "REQUESTS_CA_BUNDLE",
)


def build_cli_env(
    extra_vars: Iterable[str] = (),
    *,
    source: Optional[Mapping[str, str]] = None,
    overrides: Optional[Mapping[str, str]] = None,
) -> dict[str, str]:
    """Return a fresh minimal env dict for a collector's child process.

    ``extra_vars`` are additional *variable names* (provider-specific) that
    the particular CLI is known to read; they are copied only when present in
    the parent environment. ``overrides`` are always set in the result (used
    for non-secret flags like ``GH_PROMPT_DISABLED=1``).
    """
    parent = os.environ if source is None else source
    env: dict[str, str] = {}
    for name in (*_BASE_ENV_VARS, *extra_vars):
        value = parent.get(name)
        if value is not None:
            env[name] = value
    if overrides:
        env.update(overrides)
    return env
