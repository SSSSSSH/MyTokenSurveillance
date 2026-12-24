# MyTokenSurveillance

A one-page dashboard showing balances/quotas from 6 sources:

- Codex
- DeepSeek
- TuziAPI
- Antigravity
- GitHub Copilot
- VPN traffic ([jxdy.top](https://jxdy.top/))

Each source is polled on a schedule by a FastAPI backend and shown as a
card on a static HTML/JS frontend. **All 6 collectors currently return
hardcoded stub values** -- this is a scaffold; the real integrations
come next (see "Collector interface contract" below).

## Architecture

```
backend/
  main.py            FastAPI app: GET /api/status, serves the frontend, startup hook
  scheduler.py        APScheduler job that polls all collectors on an interval
  cache.py            In-memory snapshot cache, mirrored to data/snapshot_cache.json
  config.py           Reads .env (POLL_INTERVAL_MINUTES, CACHE_FILE_PATH, HOST, PORT)
  collectors/
    base.py            CollectorResult dataclass + ok_result()/error_result() helpers
    __init__.py         COLLECTORS registry + run_collector_safely() safety wrapper
    codex.py             stub
    deepseek.py          stub
    tuziapi.py           stub
    antigravity.py       real (always errors - see "Known limitations")
    github_copilot.py    stub
    vpn_traffic.py       stub
frontend/
  index.html          6-card grid page
  style.css           dark-theme card styling incl. error/low-balance highlight states
  app.js              polls /api/status, renders cards, flags error/low-balance
data/                  created at runtime; holds snapshot_cache.json (gitignored)
.env.example           env vars every collector will need
.env                    your local copy (gitignored, created automatically by start scripts)
start.ps1 / start.bat   Windows start scripts (venv + pip install + uvicorn)
```

## How it fits together

1. On startup, `main.py` loads any cached snapshots from `data/snapshot_cache.json`
   (so a restart still shows last-known values instead of a blank dashboard),
   then starts the APScheduler job and fires one immediate poll.
2. Every `POLL_INTERVAL_MINUTES` (default 5), the scheduler calls every
   registered collector **concurrently**. Each call is wrapped by
   `run_collector_safely()`, so one collector raising an exception (or
   returning something malformed) only turns *its own* card into an
   `error` status -- it never takes down the other 5 or crashes the
   server.
3. Every result (`CollectorResult`) is written into the in-memory
   `SnapshotCache`, which also mirrors the whole cache to
   `data/snapshot_cache.json` on every update (atomic write via a temp
   file + rename).
4. `GET /api/status` just returns the current in-memory cache as JSON --
   it never calls a provider API directly, so it is always instant.
5. The frontend (`frontend/app.js`) polls `/api/status` every 10 seconds
   and re-renders the 6 cards. A card is highlighted red if its `status`
   is `"error"`, or amber if `status` is `"ok"` but its `value` is below
   that source's threshold in the `LOW_BALANCE_THRESHOLDS` object at the
   top of `app.js` (edit that object to tune thresholds per source).

## Setup & run (Windows)

Requires Python 3.10+ on PATH.

```powershell
.\start.ps1
# or, for auto-reload during development:
.\start.ps1 -Reload
```

Or with cmd.exe:

```bat
start.bat
```

Either script will, on first run:
1. Create a virtualenv in `.venv`.
2. Install dependencies from `requirements.txt`.
3. Copy `.env.example` to `.env` if `.env` doesn't exist yet.
4. Start the server with `uvicorn backend.main:app` bound to `HOST`/`PORT`
   from `.env` (defaults to `127.0.0.1:8000`).

Then open **http://127.0.0.1:8000/** in a browser.

### Manual setup (any OS)

```bash
python -m venv .venv
source .venv/bin/activate   # or .venv\Scripts\activate on Windows
pip install -r requirements.txt
cp .env.example .env        # fill in real credentials as collectors are implemented
uvicorn backend.main:app --reload
```

## Environment variables

See `.env.example` for the full, authoritative list. Summary:

| Variable | Purpose |
| --- | --- |
| `POLL_INTERVAL_MINUTES` | How often all collectors are polled (default 5) |
| `CACHE_FILE_PATH` | Path to the on-disk snapshot cache mirror |
| `HOST`, `PORT` | Where uvicorn binds (used by start.ps1 / start.bat) |
| `CODEX_API_KEY`, `CODEX_SESSION_COOKIE` | Codex collector credentials |
| `DEEPSEEK_API_KEY` | DeepSeek collector credentials |
| `TUZIAPI_API_KEY` | TuziAPI collector credentials |
| `ANTIGRAVITY_API_KEY`, `ANTIGRAVITY_COOKIE` | Antigravity collector credentials |
| `GITHUB_COPILOT_TOKEN` | GitHub PAT, scope `read:org`/`manage_billing:copilot` -- reserved, currently unused (see "Known limitations") |
| `VPN_TRAFFIC_BASE_URL`, `VPN_TRAFFIC_COOKIE`, `VPN_TRAFFIC_USERNAME`, `VPN_TRAFFIC_PASSWORD` | jxdy.top VPN panel credentials |

`.env` is gitignored -- never commit real credentials. Only `.env.example`
(with blank values) is tracked in git.

## Collector interface contract

**This is the contract every future collector worker must follow.** Full
docstring with rationale lives in `backend/collectors/base.py`; summary:

Each source is its own module in `backend/collectors/` exposing:

```python
SOURCE_NAME = "my_source"          # must match the registry key below

async def collect() -> CollectorResult:
    ...
```

`CollectorResult` (a dataclass in `backend/collectors/base.py`) has these
fields:

| Field | Type | Meaning |
| --- | --- | --- |
| `source` | `str` | stable machine name, e.g. `"codex"` |
| `value` | `float \| None` | the balance/quota/usage number; `None` if unavailable |
| `unit` | `str` | display unit, e.g. `"USD"`, `"credits"`, `"GB"`, `"requests"` |
| `updated_at` | `str` | ISO-8601 UTC timestamp of this reading |
| `status` | `"ok" \| "error"` | `"error"` whenever the reading could not be trusted |
| `raw` | `Any` | optional raw provider response, kept for debugging |
| `error` | `str \| None` | optional short message, set only when `status == "error"` |

Rules:
- `collect()` is `async` and **must never raise** -- catch your own
  exceptions and return `error_result(...)`. (The scheduler also wraps
  every call defensively, so a crash still can't bring down the other 5
  sources, but a collector-level catch gives a much more useful error
  message than a generic "collector raised" one.)
- Use the `ok_result(source, value, unit, raw=...)` / `error_result(source, unit, error=..., raw=...)`
  helpers in `base.py` rather than constructing `CollectorResult` by hand
  -- they fill in `updated_at` and keep the status bookkeeping consistent.
- Read credentials from `os.environ` (names reserved in `.env.example`),
  never hardcode secrets.
- Register the new/real collector in `backend/collectors/__init__.py`'s
  `COLLECTORS` dict (stub collectors are already registered there).
- Keep HTTP calls fast with an explicit timeout (e.g. `httpx.AsyncClient(timeout=10)`)
  since `collect()` runs on every poll cycle.

See `backend/collectors/codex.py` (and the other 5 stub modules) for the
minimal worked example to replace with a real implementation.

## Known limitations

- **Codex collector has no real data source.** `backend/collectors/codex.py`
  is implemented (not a stub) but always returns `status: "error"`, because
  there is no reliable, documented public API for a personal/ChatGPT-plan
  Codex CLI user's remaining usage/quota. OpenAI's only public usage API
  (the Admin API `/v1/organization/usage/*` endpoints) covers org-level
  pay-as-you-go API billing, requires a separate Admin API key, and doesn't
  apply to ChatGPT-plan-based Codex usage (the common case -- Codex
  authenticates via a ChatGPT account login, not an `OPENAI_API_KEY`). The
  percentages shown in the Codex CLI/IDE come from an internal, undocumented
  ChatGPT backend call tied to the live session; this project intentionally
  does not reverse-engineer and depend on that. A local scan of this
  machine's `~/.codex` state also found no cached quota value, only
  bookkeeping of *when* the UI last tried to fetch one.
  **Manual workaround:** check usage in the ChatGPT/Codex app under
  Settings > Usage, or watch the usage indicator in the Codex CLI/IDE UI.
  See the TODO and research notes at the top of `backend/collectors/codex.py`
  if a public endpoint is ever documented.

- **Antigravity collector has no real data source.**
  `backend/collectors/antigravity.py` is implemented (not a stub) but
  always returns `status: "error"`, because Google's Antigravity IDE (the
  Gemini-based agentic coding IDE) has no documented public REST/HTTP API
  and no documented local config/state file that reports a signed-in
  user's remaining quota or credits. Usage is only ever visible inside the
  Antigravity desktop app itself, or -- for API-key-based access instead
  of the IDE's built-in Google sign-in -- via Google's own Gemini API / AI
  Studio usage dashboards, which is a different surface than "my
  Antigravity IDE quota" and not something a background poller can read.
  **Manual workaround:** check remaining quota/credits in the Antigravity
  IDE's own status bar/account panel. `ANTIGRAVITY_API_KEY` /
  `ANTIGRAVITY_COOKIE` remain reserved in `.env.example` in case Google
  documents a usage endpoint later; see the TODO at the top of
  `backend/collectors/antigravity.py`.

- **GitHub Copilot collector has no real data source.**
  `backend/collectors/github_copilot.py` is implemented (not a stub) but
  always returns `status: "error"`, because GitHub has no documented REST
  API for an individual/personal account to read its own Copilot
  premium-request quota or usage. GitHub's only Copilot usage/billing REST
  endpoints (`GET /orgs/{org}/copilot/metrics/...` and
  `GET /enterprises/{enterprise}/copilot/metrics/...`) are org- and
  enterprise-scoped: they report usage aggregated across all seats and
  require an org owner / billing manager / enterprise admin token with the
  `read:org` or `manage_billing:copilot` scope -- there is no `/user/...`
  equivalent, and these endpoints cannot answer "what's left on my own
  Individual/Pro subscription". That number is only shown in the GitHub
  web UI and in IDE Copilot usage indicators.
  **Manual workaround:** check remaining premium requests at
  [github.com/settings/billing](https://github.com/settings/billing), or
  in your editor's Copilot status/usage indicator. `GITHUB_COPILOT_TOKEN`
  remains reserved in `.env.example` in case GitHub ships a per-user quota
  endpoint later; see the TODO and research notes at the top of
  `backend/collectors/github_copilot.py`.
