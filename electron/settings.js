"use strict";

/**
 * 设置窗口逻辑：加载 / 校验 / 保存自动刷新设置。
 * 通过 preload 暴露的 window.mtsDesktop 与主进程通信。
 */

(() => {
  const bridge = window.mtsDesktop;
  const autoRefreshEl = document.getElementById("auto-refresh");
  const intervalEl = document.getElementById("interval-sec");
  const statusEl = document.getElementById("status");
  const infoEl = document.getElementById("info");
  const saveBtn = document.getElementById("save-btn");
  const cancelBtn = document.getElementById("cancel-btn");

  // 与主进程一致的下限：避免高频采集触发 TuziAPI 验证码 429/账号风控。
  const MIN_SEC = 15;
  const MAX_SEC = 86400;

  function setStatus(text, kind) {
    statusEl.textContent = text || "";
    statusEl.className = `status${kind ? ` is-${kind}` : ""}`;
  }

  function syncIntervalEnabled() {
    intervalEl.disabled = !autoRefreshEl.checked;
  }

  function applySettings(settings) {
    if (!settings) return;
    autoRefreshEl.checked = settings.autoRefresh === true;
    const sec = Number(settings.autoRefreshIntervalSec);
    intervalEl.value = String(Number.isFinite(sec) && sec > 0 ? sec : 60);
    syncIntervalEnabled();
  }

  function fillInfo() {
    if (!bridge || typeof bridge.getAppInfo !== "function") return;
    bridge
      .getAppInfo()
      .then((info) => {
        if (!info) return;
        infoEl.textContent = `设置文件：${info.settingsPath}　·　版本：${info.version}`;
      })
      .catch(() => {});
  }

  async function save() {
    if (!bridge || typeof bridge.saveSettings !== "function") {
      setStatus("当前环境不支持保存设置。", "error");
      return;
    }
    const enabled = autoRefreshEl.checked;
    const raw = intervalEl.value.trim();
    const interval = Number(raw);
    if (!raw || !Number.isFinite(interval) || !Number.isInteger(interval) || interval < MIN_SEC || interval > MAX_SEC) {
      setStatus(
        `刷新间隔需为 ${MIN_SEC}–${MAX_SEC} 之间的整数（秒）；下限 ${MIN_SEC} 秒用于避免过于频繁地触发采集（如 TuziAPI 滑块验证码可能触发 429/账号风控）。`,
        "error"
      );
      intervalEl.focus();
      return;
    }

    saveBtn.disabled = true;
    try {
      const result = await bridge.saveSettings({
        autoRefresh: enabled,
        autoRefreshIntervalSec: interval,
      });
      if (!result || !result.ok) {
        setStatus((result && result.error) || "保存失败，请重试。", "error");
        return;
      }
      applySettings(result.settings);
      const summary = result.settings.autoRefresh
        ? `已保存：自动刷新已开启，每 ${result.settings.autoRefreshIntervalSec} 秒刷新当前显示的数据源。`
        : "已保存：自动刷新已关闭（仅在点击“手动刷新”时更新当前显示的数据源）。";
      setStatus(summary, "ok");
      setTimeout(() => {
        if (bridge && typeof bridge.closeSettings === "function") bridge.closeSettings();
      }, 550);
    } catch (err) {
      setStatus(`保存失败：${err && err.message ? err.message : err}`, "error");
    } finally {
      saveBtn.disabled = false;
    }
  }

  async function init() {
    autoRefreshEl.addEventListener("change", () => {
      syncIntervalEnabled();
      setStatus("");
    });
    intervalEl.addEventListener("input", () => setStatus(""));
    saveBtn.addEventListener("click", save);
    cancelBtn.addEventListener("click", () => {
      if (bridge && typeof bridge.closeSettings === "function") bridge.closeSettings();
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        if (bridge && typeof bridge.closeSettings === "function") bridge.closeSettings();
      } else if (event.key === "Enter") {
        event.preventDefault();
        save();
      }
    });

    try {
      const settings = bridge && typeof bridge.getSettings === "function" ? await bridge.getSettings() : null;
      applySettings(settings);
    } catch (err) {
      setStatus(`读取设置失败：${err && err.message ? err.message : err}`, "error");
    }
    fillInfo();
  }

  init();
})();
