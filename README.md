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
    antigravity.py       stub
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
| `GITHUB_COPILOT_TOKEN` | GitHub token with Copilot billing/usage access |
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
