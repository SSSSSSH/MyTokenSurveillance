"use strict";

/**
 * 预加载脚本：通过 contextBridge 把少量桌面能力暴露给仪表盘（app.js）与
 * 设置窗口（settings.html），保持 contextIsolation 开启、不暴露 Node.js。
 *
 * 仪表盘通过 window.mtsDesktop 得知自己运行在桌面客户端中，从而：
 *   - 右上角“设置”按钮打开独立设置窗口；
 *   - 读取/订阅自动刷新开关、间隔与 6 个数据源的显隐状态（持久化在
 *     settings.json），显隐变化也会通过 saveSettings 写回主进程。
 */

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("mtsDesktop", {
  isElectron: true,

  /**
   * 读取已保存的设置：
   * { autoRefresh: boolean, autoRefreshIntervalSec: number,
   *   sourceVisibility: { [source]: boolean } | null }
   */
  getSettings: () => ipcRenderer.invoke("settings:get"),

  /** 保存设置（局部更新，支持 autoRefresh / autoRefreshIntervalSec / sourceVisibility），返回 { ok, settings?, error? } */
  saveSettings: (patch) => ipcRenderer.invoke("settings:save", patch),

  /**
   * 订阅设置变更。主进程保存设置后会把最新设置推送给所有窗口。
   * 返回取消订阅函数。
   */
  onSettingsChanged: (callback) => {
    if (typeof callback !== "function") return () => {};
    const listener = (_event, settings) => {
      try {
        callback(settings);
      } catch (err) {
        console.error("处理设置变更失败：", err);
      }
    };
    ipcRenderer.on("settings:changed", listener);
    return () => ipcRenderer.removeListener("settings:changed", listener);
  },

  /** 打开设置窗口 */
  openSettings: () => ipcRenderer.send("settings:open"),

  /** 关闭当前设置窗口 */
  closeSettings: () => ipcRenderer.send("settings:close"),

  /** 应用信息（版本、后端端口、日志路径等），用于“关于/诊断”展示 */
  getAppInfo: () => ipcRenderer.invoke("app:info"),

  /**
   * 本地后端 API 令牌（仅桌面客户端可用）。仪表盘请求 /api/status 与
   * /api/refresh 时需通过 `Authorization: Bearer <token>` 携带；令牌由主
   * 进程生成或从 .env 的 API_LOCAL_TOKEN 读取，并只通过此 IPC 暴露给界面。
   */
  getApiToken: () => ipcRenderer.invoke("api:token"),
});
