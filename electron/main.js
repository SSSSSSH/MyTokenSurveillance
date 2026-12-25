"use strict";

/**
 * MyTokenSurveillance 桌面客户端主进程。
 *
 * 职责：
 *   1. 在随机空闲端口上启动内置的 FastAPI/uvicorn 后端（PyInstaller 冻结的
 *      mts-backend.exe），轮询 /api/status 等待就绪；
 *   2. 用 BrowserWindow 加载 http://127.0.0.1:<随机端口>/ 展示现有仪表盘；
 *   3. 应用退出（托盘“退出”/菜单退出/系统注销）时，干净地关闭后端子进程；
 *   4. 设置面板（应用菜单“设置…”、托盘菜单“设置…”或仪表盘右上角“设置”按钮）
 *      管理自动刷新开关与间隔；数据源显隐状态也一并保存到 userData/settings.json
 *      并通过 IPC 同步给渲染进程。后端不再自行定时采集，前端只在自动刷新开启时
 *      按设置的间隔只刷新当前显示的数据源（POST /api/refresh）；
 *   5. 系统托盘图标：关闭窗口时最小化到托盘而不是退出，“打开”恢复窗口，
 *      “退出”才真正退出。
 *
 * 所有新增菜单/托盘/设置文案均为中文，与仪表盘保持一致。
 */

const {
  app,
  BrowserWindow,
  Tray,
  Menu,
  ipcMain,
  dialog,
  shell,
} = require("electron");
const { spawn, spawnSync } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const net = require("node:net");
const path = require("node:path");

const APP_NAME = "MyTokenSurveillance";
const SOURCE_KEYS = ["codex", "deepseek", "tuziapi", "antigravity", "github_copilot", "vpn_traffic"];
const DEFAULT_SETTINGS = Object.freeze({
  // 自动刷新默认关闭：关闭时仪表盘不做任何定时请求，仅手动刷新。
  autoRefresh: false,
  autoRefreshIntervalSec: 60,
  // 数据源显隐状态（6 个开关）。null 表示 settings.json 里尚未保存过，
  // 仪表盘会先回退到 localStorage 的旧偏好并立即迁移写回这里。
  sourceVisibility: null,
});
// 自动刷新间隔下限：避免过于频繁地触发采集（尤其 TuziAPI 的登录滑块验证码
// 端点可能返回 429 或触发账号风控）。IPC/UI/设置加载都会强制这个下限。
const MIN_INTERVAL_SEC = 15;
const MAX_INTERVAL_SEC = 86400;
const BACKEND_START_TIMEOUT_MS = 90_000;
const BACKEND_READY_POLL_MS = 250;
const BACKEND_MAX_ATTEMPTS = 3;

// 开发模式（electron .）与打包后共用同一个 userData 目录，设置/缓存/日志
// 在两种模式下互不隔离，方便测试“重启后设置仍然生效”。
app.setName(APP_NAME);
const userDataPath = path.join(app.getPath("appData"), APP_NAME);
app.setPath("userData", userDataPath);

const settingsPath = path.join(userDataPath, "settings.json");
const dataDir = path.join(userDataPath, "data");
const cacheFilePath = path.join(dataDir, "snapshot_cache.json");
const logDir = path.join(userDataPath, "logs");
const backendLogPath = path.join(logDir, "backend.log");

/** @type {BrowserWindow | null} */
let mainWindow = null;
/** @type {BrowserWindow | null} */
let splashWindow = null;
/** @type {BrowserWindow | null} */
let settingsWindow = null;
/** @type {Tray | null} */
let tray = null;
/** @type {Electron.Menu | null} */
let trayMenu = null;
/** @type {import("node:child_process").ChildProcess | null} */
let backendProc = null;
let backendPort = null;
let backendReady = false;
let isQuitting = false;
let cleanupDone = false;
let trayBalloonShown = false;
let logStream = null;
let envFileUsed = null;
let localApiToken = null;
const lastBackendLog = [];
let settings = { ...DEFAULT_SETTINGS };

// 主进程日志同时写到控制台和 backend.log，方便排查打包后双击启动的问题。
function logLine(message, level = "info") {
  const line = `[main] ${message}`;
  if (level === "error") console.error(line);
  else if (level === "warn") console.warn(line);
  else console.log(line);
  if (logStream) {
    try {
      logStream.write(`${new Date().toISOString()} ${line}\n`);
    } catch {
      /* 忽略日志写入失败 */
    }
  }
}

// ---------------------------------------------------------------------------
// 路径工具
// ---------------------------------------------------------------------------

function getAssetPath(name) {
  if (app.isPackaged) {
    // 图标通过 electron-builder 的 asarUnpack 解包到 app.asar.unpacked/assets，
    // Tray / BrowserWindow 可以直接读取。
    return path.join(process.resourcesPath, "app.asar.unpacked", "assets", name);
  }
  return path.join(__dirname, "assets", name);
}

function resolveBackendExe() {
  if (process.env.MTS_BACKEND_EXE) return path.resolve(process.env.MTS_BACKEND_EXE);
  if (app.isPackaged) return path.join(process.resourcesPath, "backend", "mts-backend.exe");
  return path.join(__dirname, "backend-dist", "mts-backend.exe");
}

// ---------------------------------------------------------------------------
// 设置持久化（userData/settings.json）
// ---------------------------------------------------------------------------

function sanitizeSettings(raw) {
  const out = { ...DEFAULT_SETTINGS };
  if (raw && typeof raw === "object") {
    if (typeof raw.autoRefresh === "boolean") out.autoRefresh = raw.autoRefresh;
    const n = Number(raw.autoRefreshIntervalSec);
    if (Number.isFinite(n)) {
      out.autoRefreshIntervalSec = Math.min(MAX_INTERVAL_SEC, Math.max(MIN_INTERVAL_SEC, Math.round(n)));
    }
    const visibility = sanitizeSourceVisibility(raw.sourceVisibility);
    if (visibility) out.sourceVisibility = visibility;
  }
  return out;
}

function sanitizeSourceVisibility(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const out = {};
  for (const key of SOURCE_KEYS) out[key] = typeof raw[key] === "boolean" ? raw[key] : true;
  return out;
}

function loadSettings() {
  try {
    const text = fs.readFileSync(settingsPath, "utf8");
    settings = sanitizeSettings(JSON.parse(text));
  } catch (err) {
    if (err && err.code !== "ENOENT") {
      logLine(`读取 ${settingsPath} 失败，使用默认设置：${err.message}`, "warn");
    }
    settings = { ...DEFAULT_SETTINGS };
  }
}

function writeSettings() {
  fs.mkdirSync(path.dirname(settingsPath), { recursive: true });
  const tmpPath = `${settingsPath}.tmp`;
  fs.writeFileSync(tmpPath, JSON.stringify(settings, null, 2), "utf8");
  fs.renameSync(tmpPath, settingsPath);
}

function broadcastSettings() {
  for (const win of BrowserWindow.getAllWindows()) {
    if (!win.isDestroyed()) {
      try {
        win.webContents.send("settings:changed", settings);
      } catch {
        /* 窗口可能正在销毁，忽略 */
      }
    }
  }
}

// ---------------------------------------------------------------------------
// .env 解析与查找
// ---------------------------------------------------------------------------

function parseEnvFile(text) {
  const out = {};
  for (const line of text.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    const eq = trimmed.indexOf("=");
    if (eq <= 0) continue;
    const key = trimmed.slice(0, eq).trim();
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(key)) continue;
    let value = trimmed.slice(eq + 1).trim();
    if (
      value.length >= 2 &&
      ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'")))
    ) {
      value = value.slice(1, -1);
    }
    out[key] = value;
  }
  return out;
}

function findEnvFile() {
  const candidates = [];
  if (process.env.MTS_ENV_FILE) candidates.push(process.env.MTS_ENV_FILE);
  if (!app.isPackaged) candidates.push(path.join(__dirname, "..", ".env"));
  if (process.env.PORTABLE_EXECUTABLE_DIR) {
    // 便携版 exe：优先使用便携 exe 所在目录下的 .env。
    candidates.push(path.join(process.env.PORTABLE_EXECUTABLE_DIR, ".env"));
  }
  candidates.push(path.join(path.dirname(process.execPath), ".env"));
  candidates.push(path.join(userDataPath, ".env"));
  candidates.push(path.join(process.resourcesPath, ".env"));

  for (const candidate of candidates) {
    if (!candidate) continue;
    try {
      if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) return candidate;
    } catch {
      /* 忽略不可访问的候选路径 */
    }
  }
  return null;
}

function loadDotEnv() {
  const envFile = findEnvFile();
  envFileUsed = envFile;
  if (!envFile) {
    logLine("未找到 .env：采集器可能缺少凭据（可放在 exe 同目录或 userData 目录）。", "warn");
    return {};
  }
  try {
    const vars = parseEnvFile(fs.readFileSync(envFile, "utf8"));
    logLine(`已加载 .env：${envFile}（${Object.keys(vars).length} 项）`);
    return vars;
  } catch (err) {
    logLine(`读取 ${envFile} 失败：${err.message}`, "warn");
    return {};
  }
}

// ---------------------------------------------------------------------------
// 后端进程管理
// ---------------------------------------------------------------------------

function openLogStream() {
  try {
    fs.mkdirSync(logDir, { recursive: true });
    logStream = fs.createWriteStream(backendLogPath, { flags: "a", encoding: "utf8" });
    logStream.on("error", () => {});
    logStream.write(`\n===== ${new Date().toISOString()} 启动桌面客户端 v${app.getVersion()} =====\n`);
  } catch (err) {
    logLine(`无法写入日志文件：${err.message}`, "warn");
    logStream = null;
  }
}

function attachBackendLogs(child) {
  const record = (prefix, chunk) => {
    const text = chunk.toString("utf8");
    if (logStream) logStream.write(text);
    for (const line of text.split(/\r?\n/)) {
      const trimmed = line.trimEnd();
      if (!trimmed) continue;
      lastBackendLog.push(`${prefix}${trimmed}`);
      if (lastBackendLog.length > 80) lastBackendLog.shift();
    }
  };
  if (child.stdout) child.stdout.on("data", (chunk) => record("[backend] ", chunk));
  if (child.stderr) child.stderr.on("data", (chunk) => record("[backend:err] ", chunk));
  // 关闭 stdin 时后端看门狗会退出；忽略管道已关闭带来的 EPIPE。
  if (child.stdin) child.stdin.on("error", () => {});
}

function findFreePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.unref();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      const port = address && typeof address === "object" ? address.port : 0;
      if (!port) {
        server.close();
        reject(new Error("无法分配空闲端口"));
        return;
      }
      server.close((err) => (err ? reject(err) : resolve(port)));
    });
  });
}

function checkBackendStatus(port, token, timeoutMs = 1200) {
  return new Promise((resolve) => {
    const headers = token ? { Authorization: `Bearer ${token}` } : {};
    const req = http.get(
      { host: "127.0.0.1", port, path: "/api/status", headers, timeout: timeoutMs },
      (res) => {
        res.resume();
        resolve(res.statusCode === 200);
      }
    );
    req.on("timeout", () => {
      req.destroy();
      resolve(false);
    });
    req.on("error", () => resolve(false));
  });
}

function waitForBackend(child, port, token, timeoutMs) {
  return new Promise((resolve) => {
    let settled = false;
    let timer = null;
    const startedAt = Date.now();

    const finish = (result) => {
      if (settled) return;
      settled = true;
      if (timer) clearTimeout(timer);
      child.removeListener("exit", onExit);
      resolve(result);
    };
    const onExit = (code, signal) => {
      finish({
        ok: false,
        error: `后端进程在就绪前退出（code=${code}${signal ? `, signal=${signal}` : ""}）`,
      });
    };
    child.once("exit", onExit);

    const poll = async () => {
      if (settled) return;
      if (Date.now() - startedAt > timeoutMs) {
        finish({ ok: false, error: `等待后端就绪超时（${Math.round(timeoutMs / 1000)} 秒）` });
        return;
      }
      const ok = await checkBackendStatus(port, token);
      if (settled) return;
      if (ok) {
        finish({ ok: true });
        return;
      }
      timer = setTimeout(poll, BACKEND_READY_POLL_MS);
    };
    poll();
  });
}

/**
 * 结束后端子进程：
 *   1. 关闭 stdin -> 后端看门狗检测到父进程管道关闭，正常退出（首选）；
 *   2. 超时后 child.kill()；
 *   3. 短宽限期后无论子进程是否已自行退出，都执行 Windows taskkill /T /F
 *      杀掉以该 PID 为根的整棵进程树（含 PyInstaller 的 Python 子进程以及
 *      codex/agy/winpty-agent/gh 等 CLI 后代），避免它们成为孤儿进程。
 */
function stopChild(child, timeoutMs = 2500) {
  return new Promise((resolve) => {
    if (!child) {
      resolve();
      return;
    }
    const pid = child.pid;
    if (!pid) {
      resolve();
      return;
    }
    let done = false;
    let t1 = null;
    let t2 = null;
    const finish = () => {
      if (done) return;
      done = true;
      if (t1) clearTimeout(t1);
      if (t2) clearTimeout(t2);
      resolve();
    };
    const isAlive = () => child.exitCode === null && child.signalCode === null;
    const killProcessTree = () => {
      try {
        if (process.platform === "win32") {
          spawnSync("taskkill", ["/PID", String(pid), "/T", "/F"], {
            windowsHide: true,
            stdio: "ignore",
            timeout: 5000,
          });
        } else {
          try {
            process.kill(pid, "SIGKILL");
          } catch {
            /* 忽略 */
          }
        }
      } catch {
        /* 忽略 */
      }
    };

    try {
      if (child.stdin && !child.stdin.destroyed) child.stdin.end();
    } catch {
      /* 忽略 */
    }

    const graceMs = Math.min(1200, Math.max(300, timeoutMs - 1000));
    t1 = setTimeout(() => {
      if (isAlive()) {
        try {
          child.kill();
        } catch {
          /* 忽略 */
        }
      }
      t2 = setTimeout(() => {
        // Always run the tree-kill fallback even if the child already
        // reported an exit: the PyInstaller onefile bootloader exiting does
        // not guarantee its Python child / collector descendants are gone.
        killProcessTree();
        finish();
      }, 400);
    }, graceMs);
  });
}

async function stopBackend() {
  backendReady = false;
  const child = backendProc;
  backendProc = null;
  if (child) await stopChild(child, 2500);
}

function closeLogStream() {
  if (logStream) {
    try {
      logStream.end();
    } catch {
      /* 忽略 */
    }
    logStream = null;
  }
}

function handleBackendCrash(code, signal) {
  if (isQuitting) return;
  isQuitting = true;
  logLine(`后端服务运行中意外退出 code=${code} signal=${signal}`, "error");
  const tail = lastBackendLog.slice(-15).join("\n");
  dialog
    .showMessageBox({
      type: "error",
      title: "后台服务已退出",
      message: "本地后台服务意外退出，应用即将关闭。",
      detail: `退出代码：${code}${signal ? `（signal=${signal}）` : ""}\n日志文件：${backendLogPath}\n\n最近日志：\n${tail || "（无输出）"}`,
      buttons: ["退出"],
      noLink: true,
    })
    .finally(() => {
      quitApp();
    });
}

async function startBackend() {
  const exePath = resolveBackendExe();
  if (!fs.existsSync(exePath)) {
    throw new Error(
      `找不到后端程序：${exePath}\n请先在 electron 目录执行 npm run backend，生成 backend-dist/mts-backend.exe。`
    );
  }
  fs.mkdirSync(dataDir, { recursive: true });
  const dotenvVars = loadDotEnv();
  // Shared-secret token for the local API: reuse API_LOCAL_TOKEN from .env
  // when configured, otherwise generate a random per-session token. It is
  // passed to the backend via the child env and exposed to the dashboard
  // renderer only through the preload IPC bridge (never served over HTTP).
  if (!localApiToken) {
    const envToken =
      typeof dotenvVars.API_LOCAL_TOKEN === "string" ? dotenvVars.API_LOCAL_TOKEN.trim() : "";
    localApiToken = envToken || crypto.randomBytes(32).toString("hex");
    logLine(
      envToken
        ? "使用 .env 中的 API_LOCAL_TOKEN 作为本地 API 令牌"
        : "已为本次会话生成本地 API 令牌（通过 preload IPC 提供给仪表盘）"
    );
  }
  let lastError = null;

  for (let attempt = 1; attempt <= BACKEND_MAX_ATTEMPTS; attempt++) {
    const port = await findFreePort();
    logLine(`启动后端（第 ${attempt}/${BACKEND_MAX_ATTEMPTS} 次），端口 ${port}，程序 ${exePath}`);

    const child = spawn(exePath, [], {
      cwd: dataDir,
      env: {
        // .env 提供采集器凭据等；当前进程环境优先，
        // HOST/PORT 与缓存路径由 Electron 强制指定。
        ...dotenvVars,
        ...process.env,
        HOST: "127.0.0.1",
        PORT: String(port),
        CACHE_FILE_PATH: cacheFilePath,
        API_LOCAL_TOKEN: localApiToken,
        MTS_PARENT_WATCHDOG: "1",
        PYTHONUNBUFFERED: "1",
        PYTHONIOENCODING: "utf-8",
      },
      windowsHide: true,
      stdio: ["pipe", "pipe", "pipe"],
    });
    backendProc = child;
    attachBackendLogs(child);

    child.on("error", (err) => {
      logLine(`后端子进程错误：${err.message}`, "error");
    });
    child.on("exit", (code, signal) => {
      logLine(`后端进程退出 code=${code} signal=${signal}`);
      if (backendProc === child) backendProc = null;
      if (!isQuitting && backendReady && backendPort === port) {
        handleBackendCrash(code, signal);
      }
    });

    const ready = await waitForBackend(child, port, localApiToken, BACKEND_START_TIMEOUT_MS);
    if (ready.ok) {
      backendPort = port;
      backendReady = true;
      logLine(`后端已就绪：http://127.0.0.1:${port}/`);
      return { port };
    }

    lastError = ready.error;
    logLine(`后端启动失败：${ready.error}`, "warn");
    if (backendProc === child) backendProc = null;
    await stopChild(child, 1500);
  }

  throw new Error(`${lastError || "后端启动失败"}\n日志文件：${backendLogPath}`);
}

// ---------------------------------------------------------------------------
// 窗口 / 托盘 / 菜单
// ---------------------------------------------------------------------------

function createSplashWindow() {
  splashWindow = new BrowserWindow({
    width: 440,
    height: 260,
    frame: false,
    resizable: false,
    movable: false,
    show: true,
    center: true,
    backgroundColor: "#0d111c",
    title: "MyTokenSurveillance",
    icon: getAssetPath("icon.ico"),
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });
  splashWindow.loadFile(path.join(__dirname, "splash.html"));
  splashWindow.on("closed", () => {
    splashWindow = null;
  });
}

function createMainWindow(port) {
  mainWindow = new BrowserWindow({
    width: 1280,
    height: 860,
    minWidth: 960,
    minHeight: 620,
    show: false,
    backgroundColor: "#0d111c",
    title: "MyTokenSurveillance · 额度监控",
    icon: getAssetPath("icon.ico"),
    autoHideMenuBar: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      spellcheck: false,
      // 关闭后台节流：窗口最小化到托盘时，前端按用户设置的间隔自动刷新
      // 仍能准时触发（监控类应用需要后台继续刷新）。
      backgroundThrottling: false,
    },
  });

  mainWindow.once("ready-to-show", () => {
    if (splashWindow && !splashWindow.isDestroyed()) {
      splashWindow.destroy();
    }
    splashWindow = null;
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.show();
      mainWindow.focus();
    }
  });

  // 关闭窗口 -> 最小化到托盘（不退出应用）；只有托盘/菜单“退出”才真正退出。
  mainWindow.on("close", (event) => {
    if (!isQuitting) {
      event.preventDefault();
      mainWindow.hide();
      showTrayBalloonOnce();
    }
  });

  mainWindow.on("closed", () => {
    mainWindow = null;
  });

  mainWindow.webContents.on("did-fail-load", (_event, errorCode, errorDescription, validatedURL, isMainFrame) => {
    if (!isMainFrame || isQuitting) return;
    logLine(`页面加载失败：${errorCode} ${errorDescription} ${validatedURL}`, "error");
  });

  // 外部链接交给系统浏览器打开，不在应用内新开窗口。
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:\/\//i.test(url)) shell.openExternal(url);
    return { action: "deny" };
  });

  mainWindow.loadURL(`http://127.0.0.1:${port}/`);
}

function showMainWindow() {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  if (mainWindow.isMinimized()) mainWindow.restore();
  if (!mainWindow.isVisible()) mainWindow.show();
  mainWindow.focus();
}

function showTrayBalloonOnce() {
  if (trayBalloonShown || !tray || tray.isDestroyed()) return;
  trayBalloonShown = true;
  try {
    tray.displayBalloon({
      iconType: "info",
      title: "MyTokenSurveillance",
      content: "应用已最小化到系统托盘，点击托盘图标可重新打开；在托盘菜单选择“退出”可完全关闭。",
    });
  } catch {
    /* 某些系统托盘不支持气泡通知，忽略 */
  }
}

function createTray() {
  tray = new Tray(getAssetPath("tray.ico"));
  tray.setToolTip("MyTokenSurveillance 额度监控");
  trayMenu = Menu.buildFromTemplate([
    { label: "打开", click: () => showMainWindow() },
    { label: "设置…", click: () => openSettingsWindow() },
    { type: "separator" },
    { label: "退出", click: () => quitApp() },
  ]);
  tray.setContextMenu(trayMenu);
  tray.on("click", () => showMainWindow());
  tray.on("double-click", () => showMainWindow());
}

function openSettingsWindow() {
  if (settingsWindow && !settingsWindow.isDestroyed()) {
    settingsWindow.show();
    settingsWindow.focus();
    return;
  }
  const parent = mainWindow && !mainWindow.isDestroyed() && mainWindow.isVisible() ? mainWindow : undefined;
  settingsWindow = new BrowserWindow({
    width: 500,
    height: 470,
    resizable: false,
    maximizable: false,
    minimizable: false,
    show: true,
    parent,
    title: "设置 - MyTokenSurveillance",
    icon: getAssetPath("icon.ico"),
    backgroundColor: "#0d111c",
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });
  settingsWindow.setMenuBarVisibility(false);
  settingsWindow.loadFile(path.join(__dirname, "settings.html"));
  settingsWindow.on("closed", () => {
    settingsWindow = null;
  });
}

function buildAppMenu() {
  const template = [
    {
      label: "应用",
      submenu: [
        { label: "打开仪表盘", accelerator: "CmdOrCtrl+Shift+O", click: () => showMainWindow() },
        { label: "设置…", accelerator: "CmdOrCtrl+,", click: () => openSettingsWindow() },
        { type: "separator" },
        { label: "退出", accelerator: "CmdOrCtrl+Q", click: () => quitApp() },
      ],
    },
    {
      label: "编辑",
      submenu: [
        { role: "undo", label: "撤销" },
        { role: "redo", label: "重做" },
        { type: "separator" },
        { role: "cut", label: "剪切" },
        { role: "copy", label: "复制" },
        { role: "paste", label: "粘贴" },
        { role: "selectAll", label: "全选" },
      ],
    },
    {
      label: "视图",
      submenu: [
        {
          label: "重新加载仪表盘",
          accelerator: "CmdOrCtrl+R",
          click: () => {
            if (mainWindow && !mainWindow.isDestroyed()) mainWindow.webContents.reload();
          },
        },
        {
          label: "强制重新加载",
          accelerator: "CmdOrCtrl+Shift+R",
          click: () => {
            if (mainWindow && !mainWindow.isDestroyed()) mainWindow.webContents.reloadIgnoringCache();
          },
        },
        { type: "separator" },
        { role: "resetZoom", label: "实际大小" },
        { role: "zoomIn", label: "放大" },
        { role: "zoomOut", label: "缩小" },
        { type: "separator" },
        { role: "togglefullscreen", label: "切换全屏" },
        { role: "toggleDevTools", label: "开发者工具" },
      ],
    },
    {
      label: "帮助",
      submenu: [{ label: "关于 MyTokenSurveillance", click: () => showAbout() }],
    },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

function showAbout() {
  const parent = BrowserWindow.getFocusedWindow() || null;
  dialog.showMessageBox(parent, {
    type: "info",
    title: "关于 MyTokenSurveillance",
    message: "MyTokenSurveillance 桌面客户端",
    detail: [
      `版本：${app.getVersion()}`,
      `Electron：${process.versions.electron}　Chromium：${process.versions.chrome}　Node：${process.versions.node}`,
      `后端地址：${backendPort ? `http://127.0.0.1:${backendPort}` : "未启动"}`,
      `设置文件：${settingsPath}`,
      `数据目录：${userDataPath}`,
      `日志文件：${backendLogPath}`,
      `环境文件：${envFileUsed || "未找到 .env"}`,
    ].join("\n"),
    buttons: ["确定"],
    noLink: true,
  });
}

// ---------------------------------------------------------------------------
// IPC
// ---------------------------------------------------------------------------

function registerIpcHandlers() {
  ipcMain.handle("settings:get", () => settings);
  // Expose the per-session local API token to our own renderer windows only
  // (contextIsolation + preload); the token is never served over HTTP.
  ipcMain.handle("api:token", () => localApiToken || "");

  ipcMain.handle("settings:save", (_event, patch) => {
    if (!patch || typeof patch !== "object") {
      return { ok: false, error: "无效的设置数据" };
    }
    const next = { ...settings };
    if (typeof patch.autoRefresh === "boolean") next.autoRefresh = patch.autoRefresh;
    if (patch.autoRefreshIntervalSec !== undefined) {
      const n = Number(patch.autoRefreshIntervalSec);
      if (!Number.isFinite(n) || !Number.isInteger(n) || n < MIN_INTERVAL_SEC || n > MAX_INTERVAL_SEC) {
        return {
          ok: false,
          error:
            `刷新间隔需为 ${MIN_INTERVAL_SEC}–${MAX_INTERVAL_SEC} 之间的整数（秒）；` +
            `下限 ${MIN_INTERVAL_SEC} 秒用于避免过于频繁地触发采集（如 TuziAPI 滑块验证码可能触发 429/账号风控）`,
        };
      }
      next.autoRefreshIntervalSec = n;
    }
    if (patch.sourceVisibility !== undefined) {
      const visibility = sanitizeSourceVisibility(patch.sourceVisibility);
      if (!visibility) {
        return { ok: false, error: "无效的数据源显示设置" };
      }
      next.sourceVisibility = visibility;
    }
    settings = sanitizeSettings(next);
    try {
      writeSettings();
    } catch (err) {
      return { ok: false, error: `保存设置失败：${err.message}` };
    }
    logLine(`设置已保存：${JSON.stringify(settings)}`);
    broadcastSettings();
    return { ok: true, settings };
  });

  ipcMain.on("settings:open", () => openSettingsWindow());
  ipcMain.on("settings:close", (event) => {
    const win = BrowserWindow.fromWebContents(event.sender);
    if (win && !win.isDestroyed()) win.close();
  });

  ipcMain.handle("app:info", () => ({
    version: app.getVersion(),
    isPackaged: app.isPackaged,
    backendPort,
    userDataPath,
    settingsPath,
    backendLogPath,
    envFile: envFileUsed,
    hasLocalApiToken: Boolean(localApiToken),
  }));
}

// ---------------------------------------------------------------------------
// 启动 / 退出
// ---------------------------------------------------------------------------

function quitApp() {
  if (isQuitting) return;
  isQuitting = true;
  app.quit();
}

// 仅供自动化冒烟测试使用的钩子（必须显式设置 MTS_SMOKE_TEST=1 才启用；
// 正常双击/启动时 global.__mtsSmokeTest 为 undefined，不产生任何影响）。
function installSmokeTestHook() {
  if (process.env.MTS_SMOKE_TEST !== "1") return;
  global.__mtsSmokeTest = {
    getState: () => ({
      isQuitting,
      cleanupDone,
      backendReady,
      backendPort,
      backendPids: backendProc ? [backendProc.pid] : [],
      mainWindowExists: !!(mainWindow && !mainWindow.isDestroyed()),
      mainWindowVisible: !!(mainWindow && !mainWindow.isDestroyed() && mainWindow.isVisible()),
      settingsWindowExists: !!(settingsWindow && !settingsWindow.isDestroyed()),
      trayExists: !!(tray && !tray.isDestroyed()),
      trayMenuLabels: trayMenu
        ? trayMenu.items.map((item) => item.label || (item.type === "separator" ? "---" : item.type))
        : [],
      settings: { ...settings },
      settingsPath,
      backendLogPath,
      envFileUsed,
    }),
    showMainWindow,
    openSettingsWindow,
    clickTrayItem: (label) => {
      if (!trayMenu) return false;
      const item = trayMenu.items.find((entry) => entry.label === label);
      if (!item || typeof item.click !== "function") return false;
      item.click();
      return true;
    },
    quitApp,
  };
}

async function onReady() {
  openLogStream();
  loadSettings();
  logLine(`启动 v${app.getVersion()}，userData=${userDataPath}`);
  logLine(`当前设置：${JSON.stringify(settings)}`);
  installSmokeTestHook();
  registerIpcHandlers();
  buildAppMenu();
  createSplashWindow();
  createTray();

  try {
    const { port } = await startBackend();
    createMainWindow(port);
  } catch (err) {
    logLine(`启动失败：${err && err.stack ? err.stack : err}`, "error");
    if (splashWindow && !splashWindow.isDestroyed()) splashWindow.destroy();
    isQuitting = true;
    const tail = lastBackendLog.slice(-15).join("\n");
    dialog.showErrorBox(
      "MyTokenSurveillance 启动失败",
      `${err && err.message ? err.message : err}\n\n最近的后端日志：\n${tail || "（无输出）"}\n\n完整日志：${backendLogPath}`
    );
    cleanupDone = true;
    logLine("启动失败，退出", "error");
    await stopBackend().catch(() => {});
    closeLogStream();
    app.exit(1);
  }
}

const gotSingleInstanceLock = app.requestSingleInstanceLock();
if (!gotSingleInstanceLock) {
  app.quit();
} else {
  app.on("second-instance", () => {
    // 再次双击 exe：把已在托盘中的窗口唤到前台。
    showMainWindow();
  });

  app.whenReady().then(onReady).catch((err) => {
    logLine(`初始化异常：${err && err.stack ? err.stack : err}`, "error");
    try {
      dialog.showErrorBox("MyTokenSurveillance 启动失败", String(err && err.stack ? err.stack : err));
    } catch {
      /* 忽略 */
    }
    app.exit(1);
  });

  app.on("activate", () => {
    showMainWindow();
  });

  // 关闭窗口只是隐藏到托盘，应用保持运行；真正退出由“退出”菜单触发。
  app.on("window-all-closed", () => {
    /* 保持托盘常驻，不调用 app.quit() */
  });

  app.on("before-quit", (event) => {
    isQuitting = true;
    if (!cleanupDone) {
      event.preventDefault();
      cleanupDone = true;
      (async () => {
        try {
          await stopBackend();
        } catch (err) {
          logLine(`关闭后端时出错：${err && err.message ? err.message : err}`, "warn");
        }
        try {
          if (tray && !tray.isDestroyed()) tray.destroy();
        } catch {
          /* 忽略 */
        }
        logLine("已退出");
        closeLogStream();
        app.exit(0);
      })();
    }
  });

  for (const signalName of ["SIGINT", "SIGTERM", "SIGHUP"]) {
    try {
      process.on(signalName, () => quitApp());
    } catch {
      /* 忽略不支持的信号 */
    }
  }

  // 极端情况（主进程被强制结束前的最后同步回调）：尽量结束后端。
  process.on("exit", () => {
    const child = backendProc;
    if (!child || !child.pid) return;
    // child.kill() would only terminate the PyInstaller onefile bootloader,
    // not its Python child / CLI grandchildren; kill the whole tree instead.
    if (process.platform === "win32") {
      try {
        spawnSync("taskkill", ["/PID", String(child.pid), "/T", "/F"], {
          windowsHide: true,
          stdio: "ignore",
          timeout: 5000,
        });
      } catch {
        /* 忽略 */
      }
    } else {
      try {
        child.kill("SIGKILL");
      } catch {
        /* 忽略 */
      }
    }
  });
}
