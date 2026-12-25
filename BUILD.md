# 桌面客户端构建说明（Electron + PyInstaller）

本仓库可以把 MyTokenSurveillance 打包成一个独立的 Windows 桌面程序：
双击即可启动，应用自己拉起内置的 FastAPI 后端、用独立窗口加载现有仪表盘，
不需要用户另外安装 Python / Node.js / npm，也不需要“先启动服务再开浏览器”。

## 打包方案

**Electron + PyInstaller 冻结后端**（而不是直接打包整个 Python venv）：

```
MyTokenSurveillance-<version>-setup.exe / -portable.exe   ← 单文件分发
└── Electron 43 (Chromium 渲染进程 + 主进程)
    ├── app.asar            主进程 main.js / preload.js / settings.html / splash.html / 图标
    └── resources/
        ├── backend/mts-backend.exe   PyInstaller onefile 冻结的 FastAPI + uvicorn 后端（约 25 MB）
        │                             └── 内嵌 backend/ Python 代码 + frontend/ 仪表盘静态资源
        └── .env.example              空白配置模板（绝不内嵌仓库真实 .env）
```

- `electron/backend_entry.py` 是 PyInstaller 入口：加载 `.env`，启动
  `uvicorn`，监听 Electron 传入的随机端口（`PORT`），并把
  `CACHE_FILE_PATH` 指到 Electron 提供的可写目录。运行时若关闭 stdin
  （Electron 退出/崩溃），内置看门狗线程会让后端自行退出，避免孤儿进程。
- `electron/main.js`（主进程）：
  1. 用 `net.Server.listen(0)` 找一个空闲端口（**不写死 8000**），以子进程方式
     启动 `mts-backend.exe`（`windowsHide`，环境变量注入 `.env` 和
     `HOST=127.0.0.1`、`PORT`、`CACHE_FILE_PATH`）；如果端口被抢占或启动失败
     会自动换端口重试（最多 3 次）；
  2. 轮询 `http://127.0.0.1:<port>/api/status` 直到返回 200（期间显示中文启动
     画面），然后打开 `BrowserWindow` 加载 `http://127.0.0.1:<port>/`，即现有的
     `frontend/index.html`（新仪表盘、开关、手动刷新、自动刷新全部原样工作）；
  3. 退出时按“关闭 stdin 让后端优雅退出 → `child.kill()` → `taskkill /T /F`
     杀进程树”的顺序结束后端，确保 `mts-backend.exe` 及其 CLI 子进程不残留。
- 设置面板（`settings.html` / `settings.js`，中文）：
  - 入口：菜单 **应用 → 设置…**（`Ctrl+,`）、托盘菜单 **设置…**、仪表盘右上角
    **⚙ 设置** 按钮；
  - **自动刷新** 开关 + **刷新间隔（秒）** 数字输入（1–86400，默认 60 秒）；
    默认关闭。关闭时前端**不做任何定时刷新**（仅“手动刷新”才更新）；开启后
    前端每 N 秒调用 `POST /api/refresh`，且只刷新当前勾选显示的数据源；
  - 持久化到 `%APPDATA%\MyTokenSurveillance\settings.json`（即
    `app.getPath("userData")`，开发模式和打包后共用同一目录）；文件里同时保存
    6 个数据源的显隐状态（`sourceVisibility`），重启应用后自动恢复显隐复选框和
    刷新设置；
  - 主进程通过 IPC（preload 暴露的 `window.mtsDesktop`）读写 `settings.json`：
    `settings:get` / `settings:save` 同时处理 `autoRefresh`、
    `autoRefreshIntervalSec` 与 `sourceVisibility`；保存后广播 `settings:changed`
    给仪表盘，仪表盘据此重设自动刷新定时器并同步显隐状态；
  - 普通浏览器（无 Electron）访问时，“⚙ 设置”打开页面内弹层，刷新设置与显隐
    状态都保存在 `localStorage`（`mts.refreshSettings.v1` /
    `mts.sourceVisibility.v1`）。
- 后端刷新架构（开发模式与打包版一致）：已完全移除 APScheduler 和
  `POLL_INTERVAL_MINUTES` 定时轮询；启动时只从磁盘缓存加载上次快照。
  前端按需调用 `POST /api/refresh`（可选请求体 `{"sources": [...]}`，只采集
  列出的数据源，缺省则采集全部 6 个），后端返回更新后的完整状态 JSON，并在
  `backend.log` 中记录 `Refreshing sources: [...]`。因此首次升级后若未开启
  自动刷新也未点“手动刷新”，界面会先显示上次缓存的数据。
- 系统托盘（`tray.ico`）：关闭窗口时隐藏到托盘而不是退出；托盘菜单为
  **打开**（恢复窗口）、**设置…**、**退出**（真正退出并关闭后端）。气泡提示
  首次最小化时说明可从托盘恢复。
- 所有新增菜单/托盘/设置/提示文案均为中文。

## 环境要求（仅构建机需要）

- Windows 10/11 x64
- Node.js 20+（本机验证：v22.19.0 / npm 10.9.3）
- Python 3.10–3.12（本机验证：3.12.9）以及 `uv`（可选，用于快速建虚拟环境）
- 首次打包时 electron-builder 需要联网下载 NSIS / winCodeSign 等打包工具，
  Electron 运行时包（137 MB）也会下载到 `%LOCALAPPDATA%\electron\Cache`。

> 注意：本机 Python 没有 `venv` 模块，因此下面用 `uv venv` 创建构建虚拟环境；
> 若你的 Python 自带 venv，也可以用 `python -m venv .venv`。

## 构建步骤

```powershell
# 1) 在仓库根目录创建构建用虚拟环境并安装后端依赖 + PyInstaller
cd D:\TestProject\MyTokenSurveillance
uv venv .venv
uv pip install --python .venv\Scripts\python.exe -r requirements.txt pyinstaller

# 2) 安装 Electron / electron-builder 依赖
cd electron
npm install

# 3) 一键构建：PyInstaller 冻结后端 + electron-builder 生成安装版与便携版
npm run dist
```

`npm run dist` 实际执行两步（也可以分开执行）：

```powershell
npm run backend   # 只重建 electron/backend-dist/mts-backend.exe（PyInstaller onefile，约 25 MB）
npm run dist      # 或 npm run dist:nsis / npm run dist:portable
```

产物在 `electron/dist/`：

| 文件 | 说明 |
| --- | --- |
| `MyTokenSurveillance-1.0.0-setup.exe` | NSIS 安装版（中文安装向导，可选安装目录，创建桌面/开始菜单快捷方式） |
| `MyTokenSurveillance-1.0.0-portable.exe` | 便携版单文件 exe，双击运行，无需安装 |
| `win-unpacked/` | 未压缩的目录版（调试用） |

只想要其中一种：

```powershell
npm run dist:nsis       # 仅安装版
npm run dist:portable   # 仅便携版
npm run pack            # 仅生成 win-unpacked 目录，不生成安装包
```

其他脚本：

- `npm start`：开发模式运行（需要先执行一次 `npm run backend`）。
- `npm run icons`：用 Pillow 重新生成 `electron/assets/icon.ico`、`tray.ico`、
  `icon.png`（图标已提交到仓库，正常构建不需要执行）。

构建脚本 `electron/scripts/build-backend.mjs` 会按顺序查找可用的 Python：
环境变量 `MTS_PYTHON` → 仓库根 `.venv\Scripts\python.exe` →
`.venv-build\Scripts\python.exe` → PATH 上的 `python` / `py`，并校验其中已安装
`PyInstaller`、`fastapi`、`uvicorn`。可用 `set MTS_PYTHON=C:\path\python.exe` 覆盖。

## `.env` 与采集器凭据

后端读取的凭据/配置（`DEEPSEEK_API_KEY`、`TUZIAPI_*`、`VPN_TRAFFIC_*` 等）
由主进程解析 `.env` 后注入后端子进程环境（刷新频率不再由 `.env` 控制，而是在
客户端设置里配置）。查找顺序：

1. 环境变量 `MTS_ENV_FILE` 指定的路径；
2. 开发模式：仓库根目录 `.env`；
3. 便携版 exe 所在目录（`PORTABLE_EXECUTABLE_DIR`）下的 `.env`；
4. exe 所在目录下的 `.env`；
5. `%APPDATA%\MyTokenSurveillance\.env`；
6. 打包内嵌的 `resources\.env`（仅兼容旧版本；新构建不再包含）。

**安全：构建产物绝不包含真实 `.env`。** `npm run backend` / `npm run dist`
只把仓库根目录的 `.env.example`（所有凭据值为空）复制到
`electron/resources/.env.example`，并在构建前删除 `electron/resources/.env`
以及任何遗留的 `.env.*` 文件；`electron-builder` 的 `extraResources` 过滤器
也只打包 `.env.example`。因此安装版/便携版 exe 中不含任何构建机的
`DEEPSEEK_API_KEY`、`TUZIAPI_*`、`VPN_TRAFFIC_*` 等真实凭据。

终端用户需要自己准备配置：把安装目录（便携版为 exe 所在目录）下的
`.env.example` 复制为 `.env` 并填入自己的凭据，或直接放到
`%APPDATA%\MyTokenSurveillance\.env`（推荐，安装目录只读时也可用）。
主进程启动时会按上面的查找顺序读取它并注入后端；缺少 `.env` 时应用仍可
启动，但依赖凭据的采集器会显示错误，CLI 类采集器（`codex`/`agy`/`gh`）
仍使用本机 CLI 的登录态。

部分采集器依赖本机 CLI（`codex`、`agy`、`gh`）及各自的登录态，它们不进安装包；
目标机器上若没有这些 CLI 或未登录，对应卡片会显示“异常”及原因，其余卡片不受影响。
`%APPDATA%\MyTokenSurveillance\logs\backend.log` 记录主进程与后端日志，可用于排查。

## 数据与设置位置

| 路径 | 内容 |
| --- | --- |
| `%APPDATA%\MyTokenSurveillance\settings.json` | 刷新设置 + 数据源显隐（`{"autoRefresh": false, "autoRefreshIntervalSec": 60, "sourceVisibility": {"codex": true, "deepseek": true, "tuziapi": true, "antigravity": true, "github_copilot": true, "vpn_traffic": true}}`） |
| `%APPDATA%\MyTokenSurveillance\data\snapshot_cache.json` | 后端快照缓存（重启后保留上次数据） |
| `%APPDATA%\MyTokenSurveillance\logs\backend.log` | 主进程 + 后端日志 |

（`%APPDATA%` 即 `C:\Users\<用户>\AppData\Roaming`。）

## 自动化冒烟测试（可选）

设置环境变量 `MTS_SMOKE_TEST=1` 启动时会额外挂载 `global.__mtsSmokeTest`
（仅测试用，正常启动不生效），配合 `--inspect` / `--remote-debugging-port`
可以脚本化验证：托盘菜单项（打开/设置…/退出）、关闭窗口隐藏到托盘、
设置持久化、退出时后端进程退出码为 0 等。例如开发模式：

```powershell
$env:MTS_SMOKE_TEST = "1"
electron . --inspect=9229 --remote-debugging-port=9223
```

## 常见问题 / 注意事项

- **首次启动较慢**：PyInstaller onefile 每次启动要先解压到临时目录（本机约
  1–4 秒），便携版还要先把整个 Electron 应用解压到临时目录（本机冷启动
  实测约 10–20 秒，安装版约 3–6 秒，取决于磁盘/杀毒软件）。期间会显示
  “正在启动本地后台服务…”启动画面，就绪后自动进入仪表盘。
- **杀毒软件误报**：未签名的 PyInstaller onefile exe + 未签名的 Electron 安装包
  可能被个别杀毒软件（如 360、Windows Defender SmartScreen）提示；可选择
  “仍要运行”，或为 exe 做代码签名。本机（装有 360/腾讯电脑管家环境）构建与运行
  未出现拦截。
- **端口**：后端只监听 `127.0.0.1` 上的随机空闲端口，不会占用/冲突 8000。
- **平台**：仅构建了 Windows x64 版本；Codex/Antigravity 采集器本身依赖
  Windows ConPTY，macOS/Linux 需要另行适配。
- **退出方式**：关闭窗口只会隐藏到托盘；请用托盘菜单“退出”或菜单
  **应用 → 退出**（`Ctrl+Q`）完全退出。若 Electron 被任务管理器强制结束，
  后端的 stdin 看门狗会在 1–2 秒内让它自动退出。
- **npm 下载 Electron 慢**：可设置
  `set ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/` 后重新安装；
  electron-builder 所需的 NSIS 等工具会下载到
  `%LOCALAPPDATA%\electron-builder\Cache`。
