#!/usr/bin/env node
/**
 * Freeze the FastAPI backend into a standalone Windows exe with PyInstaller.
 *
 * Output: electron/backend-dist/mts-backend.exe
 *
 * Requirements:
 *   - A Python venv at <repo>/.venv (created by BUILD.md instructions or
 *     `uv venv .venv` + `uv pip install -r requirements.txt pyinstaller`) or
 *     any Python interpreter with requirements.txt + pyinstaller installed.
 *   - Override the interpreter with the MTS_PYTHON env var if needed, e.g.
 *     set MTS_PYTHON=C:\Python312\python.exe
 *
 * Also stages electron/resources/.env.example (blank template) for
 * electron-builder. The repo-root .env is NEVER copied into the packaged
 * resources: distributables must not contain the owner's real credentials.
 * End users place their own .env next to the installed app (or in
 * %APPDATA%\MyTokenSurveillance\.env), as documented in BUILD.md/README.md.
 *   --no-env is accepted as a legacy no-op (never embedding is now the only
 *   behaviour; --with-env is intentionally not supported).
 */

import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const electronDir = path.resolve(scriptDir, "..");
const repoRoot = path.resolve(electronDir, "..");

const args = process.argv.slice(2);
if (args.includes("--with-env")) {
  console.error(
    "[build-backend] --with-env is disabled: packaged builds must never contain " +
      "real credentials. Put .env next to the app or in %APPDATA%\\MyTokenSurveillance\\.env instead."
  );
  process.exit(1);
}

function findPython() {
  const candidates = [
    process.env.MTS_PYTHON,
    path.join(repoRoot, ".venv", "Scripts", "python.exe"),
    path.join(repoRoot, ".venv-build", "Scripts", "python.exe"),
    "python",
    "py",
  ].filter(Boolean);
  for (const candidate of candidates) {
    if (candidate !== "python" && candidate !== "py" && !fs.existsSync(candidate)) continue;
    const probe = spawnSync(candidate, ["-c", "import PyInstaller, fastapi, uvicorn"], { encoding: "utf8" });
    if (probe.status === 0) return candidate;
  }
  return null;
}

const python = findPython();
if (!python) {
  console.error(
    "[build-backend] No Python with PyInstaller/fastapi/uvicorn found.\n" +
      "  Create the build venv first (see BUILD.md):\n" +
      "    uv venv .venv\n" +
      "    uv pip install --python .venv\\Scripts\\python.exe -r requirements.txt pyinstaller\n" +
      "  or set MTS_PYTHON to a suitable python.exe."
  );
  process.exit(1);
}

const frontendDir = path.join(repoRoot, "frontend");
if (!fs.existsSync(path.join(frontendDir, "index.html"))) {
  console.error("[build-backend] frontend/index.html not found; cannot bundle the dashboard.");
  process.exit(1);
}

// --- Stage resources for electron-builder -----------------------------------
// Security: never copy the repo-root .env (real API keys/passwords/cookies)
// into electron/resources/, because electron-builder packs that directory
// into every installer/portable exe. Only the blank .env.example template is
// shipped; the end user supplies their own .env at runtime.
const resourcesDir = path.join(electronDir, "resources");
fs.mkdirSync(resourcesDir, { recursive: true });
const stagedEnv = path.join(resourcesDir, ".env");
if (fs.existsSync(stagedEnv)) {
  fs.rmSync(stagedEnv, { force: true });
}
// Also remove any other dotenv variants (but keep .env.example) left behind
// by older builds so no real secrets can slip into the distributable.
for (const name of fs.readdirSync(resourcesDir)) {
  if (name.startsWith(".env.") && name !== ".env.example") {
    fs.rmSync(path.join(resourcesDir, name), { force: true });
  }
}
console.log(
  "[build-backend] Not embedding repo .env; the packaged app will look for " +
    "the user's own .env next to the exe or in %APPDATA%\\MyTokenSurveillance\\.env."
);
const exampleEnv = path.join(repoRoot, ".env.example");
if (fs.existsSync(exampleEnv)) {
  fs.copyFileSync(exampleEnv, path.join(resourcesDir, ".env.example"));
  console.log("[build-backend] Staged blank .env.example -> electron/resources/.env.example.");
}

// --- Run PyInstaller --------------------------------------------------------
const distDir = path.join(electronDir, "backend-dist");
const buildDir = path.join(electronDir, "backend-build");
fs.rmSync(distDir, { recursive: true, force: true });
fs.rmSync(buildDir, { recursive: true, force: true });

const pyinstallerArgs = [
  "-m",
  "PyInstaller",
  "--noconfirm",
  "--clean",
  "--onefile",
  "--name",
  "mts-backend",
  "--distpath",
  distDir,
  "--workpath",
  buildDir,
  "--specpath",
  buildDir,
  // The backend package lives at <repo>/backend, one level above electron/.
  "--paths",
  repoRoot,
  // Bundle the dashboard next to backend/main.py inside the onefile archive;
  // backend/main.py resolves PROJECT_ROOT to _MEIPASS and serves frontend/.
  "--add-data",
  `${frontendDir};frontend`,
  // uvicorn picks protocol/loop implementations dynamically at runtime.
  "--collect-submodules",
  "uvicorn",
  // pywinpty ships winpty-agent.exe / winpty.dll as package data (used by
  // the Codex and Antigravity collectors to drive their CLIs under ConPTY).
  "--collect-all",
  "winpty",
  "--hidden-import",
  "PIL.Image",
  "--hidden-import",
  "PIL.ImageFilter",
  path.join(electronDir, "backend_entry.py"),
];

console.log(`[build-backend] Freezing with ${python} ...`);
const result = spawnSync(python, pyinstallerArgs, { cwd: electronDir, stdio: "inherit" });
if (result.status !== 0) {
  console.error(`[build-backend] PyInstaller failed with exit code ${result.status}`);
  process.exit(result.status ?? 1);
}

const exePath = path.join(distDir, "mts-backend.exe");
if (!fs.existsSync(exePath)) {
  console.error(`[build-backend] Expected output missing: ${exePath}`);
  process.exit(1);
}
const sizeMb = (fs.statSync(exePath).size / (1024 * 1024)).toFixed(1);
console.log(`[build-backend] Built ${exePath} (${sizeMb} MB)`);
