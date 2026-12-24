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
 * Also stages electron/resources/.env from the repo-root .env (when present)
 * so electron-builder can embed the owner's collector credentials in the
 * packaged app. Delete electron/resources/.env (or build with --no-env) if
 * you do not want secrets inside the distributable.
 */

import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const electronDir = path.resolve(scriptDir, "..");
const repoRoot = path.resolve(electronDir, "..");

const args = process.argv.slice(2);
const skipEnv = args.includes("--no-env");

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

// --- Stage resources (env + example) for electron-builder ------------------
const resourcesDir = path.join(electronDir, "resources");
fs.mkdirSync(resourcesDir, { recursive: true });
const repoEnv = path.join(repoRoot, ".env");
const stagedEnv = path.join(resourcesDir, ".env");
if (!skipEnv && fs.existsSync(repoEnv)) {
  fs.copyFileSync(repoEnv, stagedEnv);
  console.log("[build-backend] Staged repo .env -> electron/resources/.env (embedded into the packaged app).");
} else {
  if (fs.existsSync(stagedEnv)) fs.rmSync(stagedEnv, { force: true });
  console.log("[build-backend] No .env staged; the packaged app will look for .env next to the exe or in userData.");
}
const exampleEnv = path.join(repoRoot, ".env.example");
if (fs.existsSync(exampleEnv)) {
  fs.copyFileSync(exampleEnv, path.join(resourcesDir, ".env.example"));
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
  "--collect-submodules",
  "apscheduler",
  // pywinpty ships winpty-agent.exe / winpty.dll as package data (used by
  // the Codex and Antigravity collectors to drive their CLIs under ConPTY).
  "--collect-all",
  "winpty",
  "--hidden-import",
  "PIL.Image",
  "--hidden-import",
  "PIL.ImageFilter",
  "--hidden-import",
  "apscheduler.triggers.interval",
  "--hidden-import",
  "apscheduler.executors.asyncio",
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
