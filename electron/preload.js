"use strict";

/**
 * 预加载脚本：通过 contextBridge 把少量桌面能力暴露给仪表盘（app.js）与
 * 设置窗口（settings.html），保持 contextIsolation 开启、不暴露 Node.js。
 *
 * 仪表盘通过 window.mtsDesktop 得知自己运行在桌面客户端中，从而：
 *   - 右上角显示“设置”按钮；
 *   - 读取/订阅自动刷新设置，并覆盖前端轮询间隔（关闭时回退到默认 30 秒）。
 */

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("mtsDesktop", {
  isElectron: true,

  /** 读取已保存的设置：{ autoRefresh: boolean, autoRefreshIntervalSec: number } */
  getSettings: () => ipcRenderer.invoke("settings:get"),

  /** 保存设置（局部更新），返回 { ok, settings?, error? } */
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
});
