# MyTokenSurveillance

A one-page dashboard showing balances/quotas from 6 sources:

- Codex
- DeepSeek
- TuziAPI
- Antigravity
- GitHub Copilot
- VPN traffic ([jxdy.top](https://jxdy.top/))

Each source is collected on demand by a FastAPI backend and shown as a
card on a static HTML/JS frontend. **Refresh is client-driven:** the backend
has no background timer/scheduler; the frontend (Electron desktop client or
standalone browser dashboard) triggers selective collection via
`POST /api/refresh` for only the sources currently shown in the UI.

## Architecture

```
backend/
  main.py            FastAPI app: GET /api/status, POST /api/refresh, serves the frontend, startup hook
                      (shared-secret token + localhost Host/Origin guard on /api/*)
  scheduler.py        on-demand selective refresh helper (no APScheduler / no background timer)
  cache.py            In-memory snapshot cache, mirrored to data/snapshot_cache.json
  config.py           Reads .env (CACHE_FILE_PATH, HOST, PORT)
  collectors/
    base.py            CollectorResult dataclass + ok_result()/error_result() helpers
    __init__.py         COLLECTORS registry + run_collector_safely() safety wrapper
    codex.py             real (drives `codex` CLI under ConPTY for /status quota)
    deepseek.py          stub
    tuziapi.py           stub
    antigravity.py       real (drives `agy` CLI under ConPTY for /usage quota)
    github_copilot.py    real (via `gh api /copilot_internal/user`; needs `gh auth login`)
    vpn_traffic.py       stub
frontend/
  index.html          Chinese dashboard shell: header controls (manual refresh +
                      per-source show/hide toggles), responsive gauge-card grid
  style.css           dark theme, hand-rolled SVG half-donut gauges, error/low
                      highlight states, responsive layout
  app.js              client-driven refresh (auto/manual POST /api/refresh for
                      visible sources only), SVG gauge rendering, reset-time
                      parsing, visibility toggles, localStorage + Electron bridge
data/                  created at runtime; holds snapshot_cache.json (gitignored)
.env.example           env vars every collector will need
.env                    your local copy (gitignored, created automatically by start scripts)
start.ps1 / start.bat   Windows start scripts (venv + pip install + uvicorn)
electron/               Windows 桌面客户端（Electron + PyInstaller 冻结后端），
                       package.json / main.js / preload.js / settings.html /
                       scripts/build-backend.mjs / assets/ 图标
BUILD.md               桌面客户端 .exe 的构建与打包说明
```

## How it fits together

1. On startup, `main.py` loads any cached snapshots from `data/snapshot_cache.json`
   (so a restart still shows last-known values instead of a blank dashboard).
   **There is no background scheduler and no automatic poll on startup** --
   data stays cached (possibly stale) until the client triggers a refresh.
2. The client triggers collection on demand with `POST /api/refresh`. The
   optional JSON body is `{"sources": ["deepseek", "tuziapi", "vpn_traffic"]}`;
   the backend runs `collect()` **only** for those requested sources
   (concurrently via `run_collector_safely()`). With no body / no `sources`
   list it refreshes all 6 registered sources; an empty list refreshes none.
   Unknown source names are ignored. Because the frontend sends only the
   currently-visible (checked) sources, hidden sources are never polled.
   Each call is wrapped by `run_collector_safely()`, so one collector raising
   an exception (or returning something malformed) only turns *its own* card
   into an `error` status -- it never takes down the other sources or crashes
   the server. The handler logs `Refreshing sources: [...]` so the requested
   subset is visible in the backend log.
3. Every result (`CollectorResult`) is written into the in-memory
   `SnapshotCache`, which also mirrors the whole cache to
   `data/snapshot_cache.json` on every update (atomic write via a temp
   file + rename).
4. `GET /api/status` just returns the current in-memory cache as JSON --
   it never calls a provider API directly, so it is always instant.
5. The frontend (`frontend/app.js`) reads `/api/status` once on load, then
   re-renders the 6 gauge cards in place whenever a refresh completes (see
   "Dashboard UI & refresh behavior" below). A card is highlighted red if its `status` is
   `"error"`, or amber if `status` is `"ok"` but its `value` is below
   that source's threshold in the `LOW_BALANCE_THRESHOLDS` object at the
   top of `app.js` (edit that object to tune thresholds per source).

### Local API authentication (desktop + standalone)

`GET /api/status` and `POST /api/refresh` require a shared-secret token plus a
localhost `Host` (and, when a browser sends one, a same-origin localhost
`Origin`). Requests without a valid token get HTTP 401; non-localhost
`Host`/`Origin` (e.g. DNS-rebinding pages) get HTTP 403. This stops other
local processes or malicious webpages from reading account/quota data or
triggering real collectors (TuziAPI CAPTCHA attempts, `codex`/`agy` CLI
spawns, GitHub internal endpoint calls).

- **Electron desktop app:** the main process generates a random per-session
  token (or reuses `API_LOCAL_TOKEN` from the user's `.env`) and passes it to
  the backend via the child-process environment; the dashboard receives the
  same token only through the preload IPC bridge (`getApiToken`) and sends it
  as `Authorization: Bearer <token>`. No configuration is needed.
- **Standalone web mode:** set a fixed `API_LOCAL_TOKEN` in `.env`, or leave
  it blank and copy the random token printed once in the backend startup log
  (`Local API token generated ...`). Paste it into the dashboard's ⚙ 设置
  dialog (stored in `localStorage`), or open the page once as
  `http://127.0.0.1:8000/?token=<token>` (it is saved and stripped from the
  address bar). `curl` can pass it as `Authorization: Bearer <token>` or
  `?token=<token>`.

The on-disk snapshot cache is also sanitized on load/update: any non-finite
float (`NaN`/`Infinity`) from an older corrupted cache or a malformed provider
response is discarded/replaced with an error card and the clean cache is
rewritten, so `/api/status` cannot stay stuck at HTTP 500 after a bad value.

## Dashboard UI & refresh behavior

- **Language & layout:** the dashboard UI is in Chinese. Cards are laid out
  in a responsive grid (`repeat(auto-fit, minmax(300px, 1fr))`): 3 cards
  per row (2 rows) on a typical desktop width, 2 per row on tablets, 1 per
  row on phones -- all 6 sources are never forced into a single row.
- **Half-donut gauges:** each card uses a hand-rolled SVG semi-circle
  (no Chart.js, no new dependency, no CDN, works offline). The arc is
  normalized to 100 via `pathLength="100"`: the remaining portion is filled
  in the status color (green healthy, amber below threshold, red on
  `status: "error"`), the used portion stays muted gray, and transitions
  animate smoothly on each update. Center text shows the real reading in
  its real unit (`95%`, `41.12 CNY`, `51.61 GB`, `0 requests`).
  - Percent sources (Codex, Antigravity) use the reported percentage.
  - VPN traffic uses `remaining / raw.total_gb` (plus `used_gb` in the note).
  - GitHub Copilot uses `remaining / entitlement` (or `percent_remaining`).
  - Money sources (DeepSeek, TuziAPI) only return a balance, not a total,
    so their gauge ratio is computed against a configurable reference
    budget in `GAUGE_REFERENCE_CAPACITY` at the top of `app.js` (default
    `100 CNY` each). This only affects the arc fill; the center number and
    low-balance flag still use the real balance. Edit it to match your
    own monthly budget.
- **Name / value / reset time:** the source name sits above the gauge, the
  numeric value + unit in the center, and the reset/refresh time below.
  It is parsed from `raw` when available: Codex `raw.limits[].resets`
  (e.g. `16:42 on 13 Jan` -> next occurrence date), Antigravity
  `raw.refreshes_in` (`5d 22h 39m` added to `updated_at`), GitHub Copilot
  `raw.quota_reset_date`. Sources without reset data in `raw` (DeepSeek,
  TuziAPI, VPN) fall back to showing `updated_at` ("更新于 ...").
- **Show/hide toggles:** top-right checkboxes ("Codex", "DeepSeek",
  "TuziAPI", "Antigravity", "GitHub Copilot", "VPN") hide/show each card
  immediately. State is saved under `localStorage` key
  `mts.sourceVisibility.v1` and restored on reload; unchecking all shows
  an empty-state hint.
- **Manual refresh:** the top-right "手动刷新" button immediately sends
  `POST /api/refresh` with `{"sources": [...]}` containing only the
  currently-visible (checked) sources, then updates every card (including
  gauge animations, reset lines, and the "上次刷新" clock) from the full
  status JSON returned. Hidden sources are not sent, so they are not
  collected or updated. Fetch failures keep the last good render and show an
  error banner that clears on the next successful refresh.
- **Client-driven auto-refresh & selective fetching:** the backend has no
  polling schedule (`APScheduler` and `POLL_INTERVAL_MINUTES` were removed;
  the backend only loads the cached snapshot on startup). All refresh
  control lives in the frontend:
  - **Auto-refresh OFF (default):** no polling at all. The dashboard only
    updates when the user clicks "手动刷新".
   - **Auto-refresh ON with interval N seconds:** every N seconds the
     frontend calls `POST /api/refresh` with a `sources` list containing only
    the currently-visible sources (the checked boxes above the cards). The
    backend collects just those sources; hidden sources stay stale and are
    never polled/updated until the user shows them and a refresh runs.
  - The settings (auto-refresh toggle + interval) are read from Electron IPC
    / `settings.json` in the desktop client, or from `localStorage` key
     `mts.refreshSettings.v1` in standalone browser mode (the ⚙ 设置 button
     opens an in-page dialog there). The footer shows whether auto-refresh is
     ON/OFF and the active interval.
   - **Minimum interval floor (15 s):** the Electron settings UI/IPC, the
     settings loader, and the standalone modal all clamp/reject intervals
     below 15 seconds (max 86400), with a label/tooltip explaining why.
   - **TuziAPI CAPTCHA/login cooldown:** after a failed slide-CAPTCHA/login
     attempt, `backend/collectors/tuziapi.py` keeps an in-memory 45 s (60 s
     on HTTP 429) cooldown during which `collect()` returns a clear
     `rate-limit cooldown active` error instead of re-solving the CAPTCHA, so
     even a misconfigured client cannot hammer TuziAPI into 429/risk-control.
  - Caveat: because the backend no longer polls on its own, the first launch
    after this change shows the last cached snapshot until the user enables
    auto-refresh or clicks "手动刷新".
- **Desktop app settings persistence:** in the Windows desktop client
  (`electron/`, see [BUILD.md](BUILD.md)), the settings panel (应用 → 设置…,
  the tray's 设置…, or the ⚙ 设置 button in the header) manages the
  **自动刷新** toggle and interval (default OFF, 60s stored), while the 6
  **source visibility** checkboxes are also persisted to
  `%APPDATA%\MyTokenSurveillance\settings.json` (under `sourceVisibility`)
  via the same `settings:get` / `settings:save` IPC handlers. Both the
  refresh settings and the show/hide state are restored on app launch. On
  first upgrade from an older `settings.json` without `sourceVisibility`,
  the dashboard falls back to the existing `localStorage` visibility and
  migrates it into `settings.json`. In a normal browser (no Electron), both
  refresh settings and visibility live in `localStorage`.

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
On first start the backend logs a random local API token (`Local API token
generated ...`) unless `API_LOCAL_TOKEN` is set in `.env`; paste it into the
dashboard's ⚙ 设置 dialog (or open `/?token=<token>` once). See "Local API
authentication" above.

### Windows 桌面客户端（单文件 .exe，无需单独安装 Python/Node）

`electron/` 目录可以把后端 + 仪表盘打包成一个 Windows 桌面程序：应用自己
在随机空闲端口上启动内置的 FastAPI 后端，然后用应用窗口加载现有仪表盘，
关闭窗口时最小化到系统托盘，托盘/应用菜单提供“设置…”（自动刷新开关与
间隔，默认关闭、关闭时完全不轮询；开启后每 N 秒只刷新当前显示的数据源）和
“退出”（干净关闭后端）。刷新设置与 6 个数据源的显隐状态都保存在
`%APPDATA%\MyTokenSurveillance\settings.json`，重启后自动恢复。

**分发包不含任何真实凭据：** 构建时只会把空白的 `.env.example` 放进
`resources/`，仓库根目录的 `.env` 不会被复制进安装版/便携版 exe。使用者
需把自己填好的 `.env` 放在 exe 同目录（安装版可为安装目录）或
`%APPDATA%\MyTokenSurveillance\.env`，应用启动时会自动读取；详见
[BUILD.md](BUILD.md) 的“`.env` 与采集器凭据”一节。

```powershell
# 构建机一次性准备（详见 BUILD.md）
uv venv .venv
uv pip install --python .venv\Scripts\python.exe -r requirements.txt pyinstaller
cd electron
npm install

# 生成 electron/dist/MyTokenSurveillance-<version>-setup.exe 与 -portable.exe
npm run dist
```

完整的打包原理、`.env` 查找顺序、产物说明与注意事项见 **[BUILD.md](BUILD.md)**。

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
| `CACHE_FILE_PATH` | Path to the on-disk snapshot cache mirror |
| `HOST`, `PORT` | Where uvicorn binds (used by start.ps1 / start.bat) |
| `API_LOCAL_TOKEN` | Shared-secret token for `/api/status` + `/api/refresh`; Electron generates/passes one automatically, standalone can set a fixed value or use the token printed at startup |
| `CODEX_API_KEY`, `CODEX_SESSION_COOKIE` | Unused/reserved for back-compat; the Codex collector drives the local `codex` CLI and needs no env vars |
| `DEEPSEEK_API_KEY` | DeepSeek collector credentials |
| `TUZIAPI_API_KEY` | TuziAPI collector credentials |
| `ANTIGRAVITY_API_KEY`, `ANTIGRAVITY_COOKIE` | Unused/reserved for back-compat; the Antigravity collector drives the local `agy` CLI and needs no env vars |
| `GITHUB_COPILOT_TOKEN` | No longer used -- Copilot auth comes from the `gh` CLI login (see "Known limitations") |
| `VPN_TRAFFIC_BASE_URL`, `VPN_TRAFFIC_COOKIE`, `VPN_TRAFFIC_USERNAME`, `VPN_TRAFFIC_PASSWORD` | jxdy.top VPN panel credentials |

`POLL_INTERVAL_MINUTES` was removed: the backend no longer polls collectors on
a schedule. Refresh is now user-configured in the client (Electron settings
panel or browser `localStorage` / settings dialog), which triggers selective
collection via `POST /api/refresh`.

`.env` is gitignored -- never commit real credentials. Only `.env.example`
(with blank values) is tracked in git.

Packaged desktop builds (`electron/`, `npm run dist`) also never embed the
repo-root `.env`: they ship only the blank `.env.example`, and the end user
places their own `.env` next to the installed/portable exe or in
`%APPDATA%\MyTokenSurveillance\.env` (see [BUILD.md](BUILD.md)).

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
  exceptions and return `error_result(...)`. (The refresh helper also wraps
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
  since `collect()` runs whenever the client triggers a refresh for this source.

See `backend/collectors/codex.py` (and the other 5 stub modules) for the
minimal worked example to replace with a real implementation.

## Known limitations

- **Codex collector drives the local `codex` CLI under ConPTY (no HTTP API).**
  `backend/collectors/codex.py` is a real collector: there is no documented
  public HTTP API for a personal/ChatGPT-plan Codex CLI user's remaining
  usage/quota (OpenAI's only public usage API is the org-level,
  pay-as-you-go Admin API, and the percentages shown in the CLI/IDE come
  from an internal, undocumented ChatGPT backend call tied to the live
  session). The collector therefore launches the real `codex` CLI binary
  found on `PATH` (`command -v codex`; on this machine the npm global
  `@openai/codex` install, from which it resolves and runs the native
  `codex.exe` directly) in a hidden Windows pseudo-terminal (ConPTY via
  the `pywinpty` package), waits for the interactive prompt, and types the
  `/status` slash command as if by a human. (`/usage` in codex-cli 0.180.0
  opens an analytics menu that does not show the current remaining quota;
  `/status` is the panel that renders `Monthly limit: [bar] 95% left
  (resets 16:42 on 13 Jan)` -- or the 5h / weekly limit lines on paid
  plans.) It strips ANSI/VT escape codes from the rendered panel and
  parses the `NN% left` line(s), reporting the lowest percent remaining
  across the displayed windows (unit `%`; live reading on this account:
  `95% left` on the monthly limit, 2026-12-24). A fresh CLI process often
  answers the first `/status` with "refresh requested; run /status again
  shortly.", so the collector closes the panel and re-runs `/status` once
  the background refresh finishes. A collection takes ~4s on this machine and is
  capped at 15s; the PTY/`codex` process is always terminated afterwards
  (with a `taskkill /T /F` fallback) so nothing is left running. `raw`
  carries the parsed limit lines, reset text, and a snippet of the rendered
  panel.
  **Limitations / risks:** requires the `codex` CLI installed and logged in
  on the same machine/account as the backend process (it reads the user's
  real `~/.codex` state and may refresh/write the CLI's OAuth session); it
  spawns a full interactive Codex process on every refresh (~4s) and depends on
  the CLI's TUI text staying parseable -- a future CLI update that changes
  the `/status` wording/layout will break parsing, in which case the
  collector returns `status: "error"` with a captured-output snippet for
  diagnosis. A hard crash/kill of the backend between spawn and cleanup
  could leave a `codex.exe` behind (normal success/error/timeout paths
  terminate it in `finally`). `pywinpty`/ConPTY is Windows-only, so on
  other platforms the collector returns a clear error.
  `CODEX_API_KEY` / `CODEX_SESSION_COOKIE` remain reserved/unused in
  `.env.example`; no env vars are needed.

- **Antigravity collector drives the local `agy` CLI (no HTTP API).**
  `backend/collectors/antigravity.py` is a real collector: Antigravity has
  no documented public REST/HTTP API, and its local files under
  `~/.gemini/antigravity-cli/` (including `settings.json`) do not store the
  live quota. The collector therefore launches the installed Antigravity
  CLI (`agy`) in a hidden Windows pseudo-terminal (ConPTY via the
  `pywinpty` package), sends the `/usage` slash command as if typed by a
  human, waits for the rendered "Models & Quota" panel, and parses its
  "Weekly Limit Remaining" percentage (e.g. `99.19%`; unit `%`). A collection
  takes ~3s and is capped at 10s; the PTY/`agy` process is always
  terminated afterwards so nothing is left running. The card shows the
  remaining weekly limit percentage and turns amber below 20%.
  `raw` also carries the signed-in account, plan (when rendered), refresh
  countdown, model groups and CLI version.
  **Limitations / risks:** this requires the `agy` CLI to be installed
  (on `PATH` or at `%LOCALAPPDATA%\agy\bin\agy.exe`) and signed in once,
  and it depends on the CLI's TUI text staying parseable -- a future
  Antigravity update could change the `/usage` panel wording and break
  parsing, in which case the collector returns `status: "error"` with a
  snippet of the captured output for diagnosis. No env vars are needed;
  `ANTIGRAVITY_API_KEY` / `ANTIGRAVITY_COOKIE` remain reserved/unused in
  `.env.example`. `pywinpty`/ConPTY is Windows-only, so on other platforms
  this collector returns a clear error.

- **GitHub Copilot collector requires the `gh` CLI to be logged in.**
  `backend/collectors/github_copilot.py` reads your own Copilot
  premium-request quota by shelling out to the official GitHub CLI:
  `gh api /copilot_internal/user`. That endpoint is the same undocumented
  internal endpoint the real GitHub Copilot clients (and Orca) call; it is
  *not* part of GitHub's documented REST API (the documented
  `/orgs/...` and `/enterprises/.../copilot/metrics` endpoints are
  org/enterprise billing reports and cannot report an individual
  subscription's remaining quota), so GitHub could change or remove it
  without notice -- the collector fails closed with a clear `error` status
  instead of reporting a guessed number. Auth uses your existing `gh` CLI
  login (or `GH_TOKEN` / `GITHUB_TOKEN` if you exported one); no token is
  stored in `.env` (`GITHUB_COPILOT_TOKEN` is no longer needed).
  Status on this machine: `gh` v2.108.0 is **installed**, but
  `gh auth status` reports "You are not logged into any GitHub hosts", so
  the card currently shows `status: "error"` telling you to run
  `gh auth login`.
  **Manual step (one-time):** run `gh auth login` in a terminal and finish
  the interactive browser/device flow with your own GitHub account. (If
  `gh` is ever missing: `winget install --id GitHub.cli`, then
  `gh auth login`.) After that the card shows remaining premium requests
  (unit `requests`) and updates automatically on every refresh. The parser
  accepts the expected `quota_snapshots.premium_interactions` shape
  (`remaining`, `quota_remaining`, or `entitlement` *
  `percent_remaining`) and was tested against fixtures; the live response
  had not been inspected yet because the login step was still pending at
  implementation time. See the docstring at the top of
  `backend/collectors/github_copilot.py` for details.
