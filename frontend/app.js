/**
 * MyTokenSurveillance 前端仪表盘。
 *
 * 页面加载时读取一次 GET /api/status（只读后端内存缓存，不会触发任何第三方采集），
 * 为每个数据源渲染一张半圆仪表盘卡片：
 *   - "status-ok"      采集正常且余额高于阈值：剩余部分绿色，已用部分灰色。
 *   - "status-low"     status === "ok" 但 value 低于 LOW_BALANCE_THRESHOLDS
 *                      中该数据源的阈值：剩余部分琥珀色。
 *   - "status-error"   后端报告 status !== "ok"（采集失败）：卡片标红。
 *   - "status-pending" 该数据源尚未出现在 /api/status 中（冷启动首次采集
 *                      完成前）：灰色占位。
 *
 * 刷新架构（后端不再有定时调度器，采集完全由前端按需触发）：
 *   - 自动刷新开启且间隔 > 0：每 N 秒 POST /api/refresh，请求体只带当前
 *     勾选显示的数据源（{"sources": [...]}），后端只采集这些数据源并返回
 *     最新完整状态；隐藏的数据源不会被轮询/更新。
 *   - 自动刷新关闭（默认）：不做任何定时请求，只有点击“手动刷新”按钮才
 *     POST /api/refresh（同样只带当前显示的数据源）。
 *   - 刷新设置（开关 + 间隔）与数据源显隐状态：在 Electron 桌面客户端中由
 *     主进程持久化到 settings.json 并通过 IPC 同步；普通浏览器中回退到
 *     localStorage。
 *
 * 无构建步骤、无第三方前端库：纯 vanilla JS/CSS + 手写 SVG 半圆仪表。
 */

(() => {
  "use strict";

  // 显示顺序 + 文案。key 必须与后端 collectors 返回的 source 字段一致。
  // toggleLabel 是右上角显隐开关上的文字（按需求用简短名称）。
  const SOURCE_ORDER = [
    { key: "codex", label: "Codex", toggleLabel: "Codex" },
    { key: "deepseek", label: "DeepSeek", toggleLabel: "DeepSeek" },
    { key: "tuziapi", label: "TuziAPI", toggleLabel: "TuziAPI" },
    { key: "antigravity", label: "Antigravity", toggleLabel: "Antigravity" },
    { key: "github_copilot", label: "GitHub Copilot", toggleLabel: "GitHub Copilot" },
    { key: "vpn_traffic", label: "VPN 流量 (jxdy.top)", toggleLabel: "VPN" },
  ];

  // --- 可配置的低余额阈值 ---------------------------------------------
  // 每个数据源低于此值时卡片标记为 "偏低"（琥珀色）。未配置的数据源
  // 永不会因余额低被标记（仅采集失败时标红）。单位需与采集器一致。
  const LOW_BALANCE_THRESHOLDS = {
    codex: 5, // 剩余百分比（codex CLI /status 面板）
    deepseek: 5, // CNY/USD
    tuziapi: 10, // CNY
    antigravity: 20, // 剩余百分比（agy CLI /usage 面板）
    github_copilot: 25, // requests
    vpn_traffic: 10, // GB
  };

  // --- 余额型数据源的仪表参考额度 --------------------------------------
  // DeepSeek / TuziAPI 的原始响应只给当前余额、没有总额，半圆仪表需要
  // 一个“满额”基准才能画出剩余比例。这里配置参考额度（单位与采集器
  // 返回的 unit 一致），只影响仪表弧线占比，不影响卡片中央显示的真实
  // 余额，也不影响低余额告警。按自己的月度预算改这两个数字即可。
  const GAUGE_REFERENCE_CAPACITY = {
    deepseek: 100, // CNY/USD
    tuziapi: 100, // CNY
  };

  // 默认刷新设置：自动刷新默认关闭（关闭时完全不定时请求，仅手动刷新）。
  const DEFAULT_REFRESH_SETTINGS = Object.freeze({
    autoRefresh: false,
    autoRefreshIntervalSec: 60,
  });
  // 最小 15 秒：避免过高频采集触发 TuziAPI 滑块验证码 429/账号风控。
  const MIN_INTERVAL_SEC = 15;
  const MAX_INTERVAL_SEC = 86400;
  // localStorage 中保存右上角显隐开关状态的 key（浏览器独立模式使用；
  // Electron 中作为 settings.json 尚未保存显隐状态时的迁移兜底）。
  const STORAGE_KEY = "mts.sourceVisibility.v1";
  // localStorage 中保存自动刷新开关 + 间隔的 key（仅浏览器独立模式使用）。
  const REFRESH_SETTINGS_STORAGE_KEY = "mts.refreshSettings.v1";
  // localStorage 中保存本地后端 API 令牌的 key（仅浏览器独立模式使用；
  // 令牌显示在后端启动日志中，或来自 .env 的 API_LOCAL_TOKEN）。
  const API_TOKEN_STORAGE_KEY = "mts.apiToken.v1";

  // 半圆仪表几何：viewBox 240x136，圆心 (120,122)，半径 96，左端点到右端点。
  // pathLength="100" 把整条弧线归一化为 100，剩余百分比直接映射为 dasharray/dashoffset。
  const GAUGE_PATH = "M 24 122 A 96 96 0 0 1 216 122";
  const SVG_NS = "http://www.w3.org/2000/svg";

  const STATE_LABELS = {
    "status-ok": "正常",
    "status-low": "偏低",
    "status-error": "异常",
    "status-pending": "等待中",
  };

  const MONTH_INDEX = {
    jan: 0, feb: 1, mar: 2, apr: 3, may: 4, jun: 5,
    jul: 6, aug: 7, sep: 8, oct: 9, nov: 10, dec: 11,
  };

  const state = {
    visibility: {}, // key -> boolean（是否显示该卡片）
    cards: new Map(), // key -> card handle
    inFlight: null, // 正在进行的刷新/加载请求 Promise
    lastFetchAt: 0, // 上次成功获取状态的时间戳（ms）
    refreshSettings: { ...DEFAULT_REFRESH_SETTINGS }, // { autoRefresh, autoRefreshIntervalSec }
    refreshSettingsKey: "", // 最近一次应用设置的 "开关|间隔" 组合，用于避免仅显隐变化时重置定时器
    isDesktop: false, // 是否运行在 Electron 桌面客户端中
  };

  // --- 自动刷新定时器（仅当自动刷新开启且间隔 > 0 时存在） ----------------
  let refreshTimer = null;

  // --- 小工具 -----------------------------------------------------------

  function pad2(n) {
    return String(n).padStart(2, "0");
  }

  function clampPercent(n) {
    if (typeof n !== "number" || !Number.isFinite(n)) return 0;
    return Math.max(0, Math.min(100, n));
  }

  function formatNumber(value) {
    if (typeof value !== "number" || !Number.isFinite(value)) return "--";
    if (Number.isInteger(value)) return String(value);
    const rounded = Math.round(value * 100) / 100;
    return String(rounded);
  }

  function parseDate(value) {
    if (!value) return null;
    const d = new Date(value);
    return Number.isNaN(d.getTime()) ? null : d;
  }

  // 把 "2027-01-01" 这类纯日期按本地时区解析，避免 UTC 偏移导致跨天。
  function parseDateOnlyLocal(value) {
    if (typeof value !== "string") return null;
    const m = value.trim().match(/^(\d{4})-(\d{2})-(\d{2})$/);
    if (!m) return null;
    const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 0, 0, 0, 0);
    return Number.isNaN(d.getTime()) ? null : d;
  }

  function formatDateOnly(date, now = new Date()) {
    const yearPart = date.getFullYear() === now.getFullYear() ? "" : `${date.getFullYear()}年`;
    return `${yearPart}${date.getMonth() + 1}月${date.getDate()}日`;
  }

  function formatDateTime(date, { seconds = false, now = new Date() } = {}) {
    const datePart = formatDateOnly(date, now);
    const timePart = `${pad2(date.getHours())}:${pad2(date.getMinutes())}${seconds ? `:${pad2(date.getSeconds())}` : ""}`;
    return `${datePart} ${timePart}`;
  }

  function formatClock(date) {
    return `${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`;
  }

  function formatTimestamp(iso) {
    if (!iso) return "未知时间";
    const d = parseDate(iso);
    return d ? formatDateTime(d, { seconds: true }) : String(iso);
  }

  function formatRelativeFuture(target, now = new Date()) {
    const diffMs = target.getTime() - now.getTime();
    if (!Number.isFinite(diffMs)) return "";
    if (diffMs <= 0) return "已到时间";
    const totalMinutes = Math.floor(diffMs / 60000);
    if (totalMinutes < 1) return "不到 1 分钟后";
    if (totalMinutes < 60) return `${totalMinutes} 分钟后`;
    const totalHours = Math.floor(totalMinutes / 60);
    if (totalHours < 24) {
      const mins = totalMinutes % 60;
      return mins ? `${totalHours} 小时 ${mins} 分钟后` : `${totalHours} 小时后`;
    }
    const days = Math.floor(totalHours / 24);
    const hours = totalHours % 24;
    return hours ? `${days} 天 ${hours} 小时后` : `${days} 天后`;
  }

  // --- 重置 / 刷新时间解析 ----------------------------------------------

  // Codex CLI 的 resets 文本形如 "16:42 on 13 Jan"（也可能带年份）。
  function parseCodexResets(text, now) {
    if (typeof text !== "string") return null;
    const cleaned = text.trim();
    let day, monthStr, hour, minute, yearStr;

    // 时间在前："16:42 on 13 Jan" / "16:42 13 Jan 2027"
    let m = cleaned.match(/^(\d{1,2}):(\d{2})\s*(?:on\s*)?(\d{1,2})\s+([A-Za-z]{3,})(?:\s+(\d{4}))?$/i);
    if (m) {
      [, hour, minute, day, monthStr, yearStr] = m;
    } else {
      // 日期在前："13 Jan 16:42"
      m = cleaned.match(/^(\d{1,2})\s+([A-Za-z]{3,})\s+(\d{1,2}):(\d{2})(?:\s+(\d{4}))?$/i);
      if (!m) return null;
      [, day, monthStr, hour, minute, yearStr] = m;
    }

    const month = MONTH_INDEX[monthStr.slice(0, 3).toLowerCase()];
    const d = Number(day);
    const hh = Number(hour);
    const mm = Number(minute);
    if (month === undefined || !(d >= 1 && d <= 31) || hh > 23 || mm > 59) return null;

    let year = yearStr ? Number(yearStr) : now.getFullYear();
    let candidate = new Date(year, month, d, hh, mm, 0, 0);
    if (Number.isNaN(candidate.getTime())) return null;
    // 文本只有“日 月”没有年份：若候选时间已经过去（超过 36 小时容差，
    // 兼容缓存快照略旧的情况），说明是明年的重置时间，年份 +1。
    if (!yearStr && candidate.getTime() < now.getTime() - 36 * 3600 * 1000) {
      candidate = new Date(year + 1, month, d, hh, mm, 0, 0);
    }
    return candidate;
  }

  // 解析 "5d 22h 39m" 这类刷新倒计时为毫秒。
  function parseDurationMs(text) {
    if (typeof text !== "string") return null;
    const re = /(\d+(?:\.\d+)?)\s*(days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b/gi;
    let total = 0;
    let found = false;
    let m;
    while ((m = re.exec(text)) !== null) {
      const value = parseFloat(m[1]);
      const unit = m[2].toLowerCase();
      let factor = 0;
      if (unit.startsWith("d")) factor = 86400000;
      else if (unit.startsWith("h")) factor = 3600000;
      else if (unit.startsWith("m")) factor = 60000;
      else if (unit.startsWith("s")) factor = 1000;
      if (factor) {
        total += value * factor;
        found = true;
      }
    }
    return found ? total : null;
  }

  /**
   * 从 snapshot.raw 中提取各数据源的重置/刷新时间。
   * 返回 { date: Date|null, dateOnly: boolean, rawText: string|null }。
   */
  function getResetInfo(sourceDef, snapshot, now) {
    const empty = { date: null, dateOnly: false, rawText: null };
    if (!snapshot || snapshot.status !== "ok") return empty;
    const raw = snapshot.raw && typeof snapshot.raw === "object" ? snapshot.raw : {};
    const updated = parseDate(snapshot.updated_at);

    switch (sourceDef.key) {
      case "codex": {
        const limits = Array.isArray(raw.limits)
          ? raw.limits.filter((l) => l && typeof l === "object")
          : [];
        if (!limits.length) return empty;
        // 选择与卡片数值对应的最受限窗口（value 是各窗口中的最低剩余百分比）。
        const matching =
          limits.find(
            (l) => typeof l.percent_left === "number" && Math.abs(l.percent_left - snapshot.value) < 1e-9
          ) || limits[0];
        if (typeof matching.resets !== "string" || !matching.resets.trim()) return empty;
        const rawText = matching.resets.trim();
        return { date: parseCodexResets(rawText, now), dateOnly: false, rawText };
      }
      case "antigravity": {
        if (typeof raw.refreshes_in !== "string" || !raw.refreshes_in.trim()) return empty;
        const rawText = raw.refreshes_in.trim();
        const durationMs = parseDurationMs(rawText);
        const date = durationMs !== null && updated ? new Date(updated.getTime() + durationMs) : null;
        return { date, dateOnly: false, rawText };
      }
      case "github_copilot": {
        const rawDate =
          typeof raw.quota_reset_date === "string" && raw.quota_reset_date.trim()
            ? raw.quota_reset_date.trim()
            : typeof raw.quota_reset_date_utc === "string" && raw.quota_reset_date_utc.trim()
              ? raw.quota_reset_date_utc.trim()
              : null;
        if (!rawDate) return empty;
        let date = parseDateOnlyLocal(rawDate);
        if (!date) date = parseDate(rawDate);
        if (date && date.getFullYear() < 2000) date = null; // 0001-01-01 之类的占位值
        if (!date) return { date: null, dateOnly: true, rawText: rawDate };
        // 只有日期没有时刻的配额重置按日期展示。
        return { date, dateOnly: true, rawText: rawDate };
      }
      default:
        // DeepSeek / TuziAPI / VPN 的原始响应没有重置时间，回退到 updated_at。
        return empty;
    }
  }

  function describeResetLine(sourceDef, snapshot, now, info) {
    if (!snapshot) return "等待首次采集…";
    if (info.date) {
      const when = info.dateOnly ? formatDateOnly(info.date, now) : formatDateTime(info.date, { now });
      return `重置：${when} · ${formatRelativeFuture(info.date, now)}`;
    }
    if (info.rawText) return `重置：${info.rawText}`;
    return `更新于：${formatTimestamp(snapshot.updated_at)}`;
  }

  function describeUpdatedLine(snapshot) {
    if (!snapshot || !snapshot.updated_at) return "";
    return `数据时间：${formatTimestamp(snapshot.updated_at)}`;
  }

  // --- 仪表比例 / 说明文案 ----------------------------------------------

  /**
   * 计算半圆仪表要填充的剩余百分比（0-100），并给出一行小字说明。
   * 百分比型数据源直接用 value；VPN 用 remaining/total；
   * GitHub Copilot 用 remaining/entitlement（或 percent_remaining）；
   * 余额型数据源（DeepSeek / TuziAPI）用余额 / GAUGE_REFERENCE_CAPACITY 换算。
   */
  function computeGauge(sourceDef, snapshot) {
    const result = {
      percent: 0,
      usedPercent: 100,
      note: "",
      tooltip: "",
      hasData: false,
    };
    if (
      !snapshot ||
      snapshot.status !== "ok" ||
      typeof snapshot.value !== "number" ||
      !Number.isFinite(snapshot.value)
    ) {
      if (snapshot && snapshot.status === "error") {
        result.note = "采集失败，暂无可用数据";
        result.tooltip = "采集失败，暂无可用数据";
      } else {
        result.tooltip = "等待首次采集…";
      }
      return result;
    }

    const value = snapshot.value;
    const unit = typeof snapshot.unit === "string" ? snapshot.unit.trim() : "";
    const raw = snapshot.raw && typeof snapshot.raw === "object" ? snapshot.raw : {};
    const valueText = `${formatNumber(value)}${unit === "%" ? "%" : unit ? ` ${unit}` : ""}`;
    let percent = 0;
    let note = "";
    let tooltip = "";

    if (unit === "%") {
      percent = value;
      const pct = clampPercent(percent);
      note = `已用 ${formatNumber(clampPercent(100 - percent))}%`;
      tooltip = `剩余 ${valueText}，已用 ${formatNumber(clampPercent(100 - percent))}%`;
      result.hasData = true;
      result.percent = pct;
      result.usedPercent = 100 - pct;
      result.note = note;
      result.tooltip = tooltip;
      return result;
    }

    if (sourceDef.key === "vpn_traffic") {
      const total = typeof raw.total_gb === "number" && raw.total_gb > 0 ? raw.total_gb : null;
      const used = typeof raw.used_gb === "number" && Number.isFinite(raw.used_gb) ? raw.used_gb : null;
      if (total !== null) {
        percent = (value / total) * 100;
        if (used !== null) {
          note = `已用 ${formatNumber(used)} / ${formatNumber(total)} GB`;
          tooltip = `剩余 ${formatNumber(value)} GB，已用 ${formatNumber(used)} GB / 总计 ${formatNumber(total)} GB`;
        } else {
          note = `总计 ${formatNumber(total)} GB`;
          tooltip = `剩余 ${formatNumber(value)} GB / 总计 ${formatNumber(total)} GB`;
        }
      } else {
        percent = 0;
        note = `剩余 ${valueText}`;
        tooltip = `剩余 ${valueText}（原始响应缺少总计流量，无法换算比例）`;
      }
    } else if (sourceDef.key === "github_copilot") {
      const quota =
        raw.quota_snapshots && typeof raw.quota_snapshots === "object"
          ? raw.quota_snapshots.premium_interactions
          : null;
      if (quota && quota.unlimited === true) {
        percent = 100;
        note = "当前套餐额度不限";
        tooltip = "额度不限";
      } else if (quota && typeof quota.entitlement === "number" && quota.entitlement > 0) {
        const entitlement = quota.entitlement;
        const remaining = typeof quota.remaining === "number" ? quota.remaining : value;
        percent = (remaining / entitlement) * 100;
        note = `已用 ${formatNumber(Math.max(0, entitlement - remaining))} / ${formatNumber(entitlement)} requests`;
        tooltip = `剩余 ${formatNumber(remaining)} / ${formatNumber(entitlement)} requests（${formatNumber(clampPercent(percent))}%）`;
      } else if (unit === "requests") {
        percent = 0;
        note = "当前套餐未含可用 premium requests 额度";
        tooltip = `剩余 ${formatNumber(value)} requests，当前套餐可用额度为 0`;
      } else {
        percent = 0;
        note = `剩余 ${valueText}`;
        tooltip = `剩余 ${valueText}`;
      }
    } else {
      // 余额型数据源：按参考额度换算剩余比例。
      const capacity = GAUGE_REFERENCE_CAPACITY[sourceDef.key];
      if (typeof capacity === "number" && capacity > 0) {
        percent = (value / capacity) * 100;
        note = `参考额度 ${formatNumber(capacity)} ${unit} · 剩余 ${formatNumber(percent)}%`.trim();
        tooltip = `参考额度 ${formatNumber(capacity)}${unit ? ` ${unit}` : ""}：剩余 ${formatNumber(value)}${unit ? ` ${unit}` : ""}（占参考额度 ${formatNumber(percent)}%）`;
      } else {
        percent = 0;
        note = "";
        tooltip = `剩余 ${valueText}`;
      }
    }

    const pct = clampPercent(percent);
    result.hasData = true;
    result.percent = pct;
    result.usedPercent = 100 - pct;
    result.note = note;
    result.tooltip = tooltip;
    return result;
  }

  // --- 卡片状态 ----------------------------------------------------------

  function cardStateClass(snapshot) {
    if (!snapshot) return "status-pending";
    if (snapshot.status !== "ok") return "status-error";
    const threshold = LOW_BALANCE_THRESHOLDS[snapshot.source];
    if (typeof threshold === "number" && typeof snapshot.value === "number" && snapshot.value < threshold) {
      return "status-low";
    }
    return "status-ok";
  }

  // --- 显隐开关（Electron settings.json IPC / 浏览器 localStorage 持久化） --

  function loadVisibility() {
    const visibility = {};
    for (const def of SOURCE_ORDER) visibility[def.key] = true;
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return visibility;
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return visibility;
      for (const def of SOURCE_ORDER) {
        if (typeof parsed[def.key] === "boolean") visibility[def.key] = parsed[def.key];
      }
    } catch (err) {
      console.warn("读取显示偏好失败，使用默认全部显示：", err);
    }
    return visibility;
  }

  function saveVisibility() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(state.visibility));
    } catch (err) {
      console.warn("保存显示偏好失败（本次会话内仍生效）：", err);
    }
  }

  // 从设置对象（Electron settings.json）里同步显隐状态；返回是否读到了有效值。
  function applyVisibilityFromSettings(rawVisibility) {
    if (!rawVisibility || typeof rawVisibility !== "object" || Array.isArray(rawVisibility)) return false;
    let found = false;
    for (const def of SOURCE_ORDER) {
      if (typeof rawVisibility[def.key] === "boolean") {
        state.visibility[def.key] = rawVisibility[def.key];
        found = true;
      }
    }
    if (found) {
      saveVisibility(); // 同时镜像到 localStorage
      applyVisibility();
    }
    return found;
  }

  // Electron 桌面端：把显隐状态写回 settings.json（通过 IPC）。
  function persistVisibilityToDesktop() {
    const bridge = window.mtsDesktop;
    if (!state.isDesktop || !bridge || typeof bridge.saveSettings !== "function") return;
    Promise.resolve(
      bridge.saveSettings({ sourceVisibility: { ...state.visibility } })
    ).catch((err) => console.warn("保存数据源显隐设置到 settings.json 失败：", err));
  }

  function buildToggles() {
    const container = document.getElementById("source-toggles");
    for (const def of SOURCE_ORDER) {
      const label = document.createElement("label");
      label.className = "source-toggle";
      label.dataset.source = def.key;

      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.id = `toggle-${def.key}`;
      checkbox.checked = state.visibility[def.key] !== false;
      checkbox.addEventListener("change", () => {
        state.visibility[def.key] = checkbox.checked;
        saveVisibility();
        persistVisibilityToDesktop();
        applyVisibility();
      });

      const text = document.createElement("span");
      text.textContent = def.toggleLabel;

      label.append(checkbox, text);
      container.append(label);
    }
  }

  function applyVisibility() {
    let visibleCount = 0;
    for (const def of SOURCE_ORDER) {
      const visible = state.visibility[def.key] !== false;
      if (visible) visibleCount += 1;

      const card = state.cards.get(def.key);
      if (card) card.el.classList.toggle("is-hidden", !visible);

      const checkbox = document.getElementById(`toggle-${def.key}`);
      if (checkbox) {
        checkbox.checked = visible;
        const label = checkbox.closest(".source-toggle");
        if (label) label.classList.toggle("is-active", visible);
      }
    }
    const emptyState = document.getElementById("empty-state");
    if (emptyState) emptyState.hidden = visibleCount > 0;
  }

  // --- 卡片构建与更新 ----------------------------------------------------

  function createCard(sourceDef) {
    const article = document.createElement("article");
    article.className = "card status-pending";
    article.id = `card-${sourceDef.key}`;
    article.dataset.source = sourceDef.key;

    const top = document.createElement("div");
    top.className = "card-top";

    const sourceName = document.createElement("span");
    sourceName.className = "card-source";
    sourceName.textContent = sourceDef.label;

    const badge = document.createElement("span");
    badge.className = "status-badge";
    const dot = document.createElement("span");
    dot.className = "status-dot";
    dot.setAttribute("aria-hidden", "true");
    const badgeText = document.createElement("span");
    badgeText.className = "status-text";
    badgeText.textContent = STATE_LABELS["status-pending"];
    badge.append(dot, badgeText);

    top.append(sourceName, badge);

    const gaugeWrap = document.createElement("div");
    gaugeWrap.className = "gauge-wrap";

    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("class", "gauge-svg");
    svg.setAttribute("viewBox", "0 0 240 136");
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", `${sourceDef.label} 额度仪表盘`);

    const track = document.createElementNS(SVG_NS, "path");
    track.setAttribute("class", "gauge-track");
    track.setAttribute("d", GAUGE_PATH);
    track.setAttribute("pathLength", "100");

    const fill = document.createElementNS(SVG_NS, "path");
    fill.setAttribute("class", "gauge-fill");
    fill.setAttribute("d", GAUGE_PATH);
    fill.setAttribute("pathLength", "100");
    fill.setAttribute("stroke-dasharray", "100");
    fill.setAttribute("stroke-dashoffset", "100");
    fill.style.opacity = "0";

    svg.append(track, fill);

    const center = document.createElement("div");
    center.className = "gauge-center";
    const valueEl = document.createElement("span");
    valueEl.className = "gauge-value";
    valueEl.textContent = "--";
    const unitEl = document.createElement("span");
    unitEl.className = "gauge-unit";
    unitEl.hidden = true;
    center.append(valueEl, unitEl);

    gaugeWrap.append(svg, center);

    const meta = document.createElement("div");
    meta.className = "card-meta";
    const resetLine = document.createElement("div");
    resetLine.className = "card-reset";
    resetLine.textContent = "等待首次采集…";
    const updatedLine = document.createElement("div");
    updatedLine.className = "card-updated";
    updatedLine.hidden = true;
    const noteLine = document.createElement("div");
    noteLine.className = "card-note";
    noteLine.hidden = true;
    meta.append(resetLine, updatedLine, noteLine);

    const errorLine = document.createElement("div");
    errorLine.className = "card-error";
    errorLine.hidden = true;

    article.append(top, gaugeWrap, meta, errorLine);

    return {
      def: sourceDef,
      el: article,
      badge,
      badgeText,
      gaugeWrap,
      svg,
      fill,
      valueEl,
      unitEl,
      resetLine,
      updatedLine,
      noteLine,
      errorLine,
    };
  }

  function updateCard(card, snapshot, now) {
    const def = card.def;
    const stateClass = cardStateClass(snapshot);
    card.el.className = `card ${stateClass}`;
    card.el.classList.toggle("is-hidden", state.visibility[def.key] === false);

    // 状态徽标
    card.badgeText.textContent = STATE_LABELS[stateClass] || "";
    const unitRaw = snapshot && typeof snapshot.unit === "string" ? snapshot.unit.trim() : "";
    if (stateClass === "status-low") {
      const threshold = LOW_BALANCE_THRESHOLDS[def.key];
      card.badge.title = `低于低余额阈值 ${threshold}${unitRaw === "%" ? "%" : unitRaw ? ` ${unitRaw}` : ""}`;
    } else if (stateClass === "status-error") {
      card.badge.title = "采集失败";
    } else if (stateClass === "status-pending") {
      card.badge.title = "等待首次采集";
    } else {
      card.badge.title = "采集正常";
    }

    // 中央数值 + 单位
    const hasValue =
      !!snapshot &&
      snapshot.status === "ok" &&
      typeof snapshot.value === "number" &&
      Number.isFinite(snapshot.value);
    if (hasValue) {
      card.valueEl.textContent = formatNumber(snapshot.value);
      card.unitEl.textContent = unitRaw;
      card.unitEl.className = `gauge-unit${unitRaw === "%" ? " unit-percent" : ""}`;
      card.unitEl.hidden = !unitRaw;
    } else {
      card.valueEl.textContent = "--";
      card.unitEl.textContent = "";
      card.unitEl.className = "gauge-unit";
      card.unitEl.hidden = true;
    }

    // 半圆仪表弧线
    const gauge = computeGauge(def, snapshot);
    card.fill.style.strokeDashoffset = String(100 - gauge.percent);
    card.fill.style.opacity = gauge.percent > 0.05 ? "1" : "0";
    card.gaugeWrap.title = gauge.tooltip;
    const srText = hasValue
      ? `${formatNumber(snapshot.value)}${unitRaw === "%" ? "%" : unitRaw ? ` ${unitRaw}` : ""}`
      : "暂无数据";
    card.svg.setAttribute(
      "aria-label",
      `${def.label} 额度仪表盘：剩余 ${srText}，已用 ${formatNumber(gauge.usedPercent)}%。${gauge.tooltip}`
    );

    // 重置 / 刷新时间 + 数据时间 + 说明
    const info = getResetInfo(def, snapshot, now);
    card.resetLine.textContent = describeResetLine(def, snapshot, now, info);
    const hasReset = Boolean(info.date || info.rawText);
    card.updatedLine.hidden = !hasReset;
    card.updatedLine.textContent = hasReset ? describeUpdatedLine(snapshot) : "";
    card.noteLine.hidden = !gauge.note;
    card.noteLine.textContent = gauge.note || "";

    // 错误信息
    if (snapshot && snapshot.status !== "ok" && snapshot.error) {
      const errText = String(snapshot.error);
      card.errorLine.hidden = false;
      card.errorLine.textContent = errText;
      card.errorLine.title = errText;
    } else {
      card.errorLine.hidden = true;
      card.errorLine.textContent = "";
      card.errorLine.removeAttribute("title");
    }
  }

  function buildCards() {
    const grid = document.getElementById("card-grid");
    for (const def of SOURCE_ORDER) {
      const card = createCard(def);
      state.cards.set(def.key, card);
      grid.append(card.el);
    }
  }

  function render(statusMap) {
    const now = new Date();
    for (const def of SOURCE_ORDER) {
      const snapshot = statusMap && typeof statusMap === "object" ? statusMap[def.key] : null;
      const card = state.cards.get(def.key);
      if (card) updateCard(card, snapshot || null, now);
    }
    applyVisibility();
  }

  // --- 状态读取（GET /api/status）与按需刷新（POST /api/refresh） ---------

  const refreshBtn = document.getElementById("refresh-btn");
  const refreshLabel = refreshBtn.querySelector(".refresh-label");
  const globalUpdatedEl = document.getElementById("global-updated");
  const fetchErrorEl = document.getElementById("fetch-error");
  const pollIndicator = document.getElementById("poll-indicator");
  const refreshPolicyLabel = document.getElementById("refresh-policy-label");
  const settingsBtn = document.getElementById("settings-btn");

  function setBusy(busy) {
    refreshBtn.disabled = busy;
    refreshBtn.classList.toggle("is-busy", busy);
    refreshLabel.textContent = busy ? "刷新中…" : "手动刷新";
    pollIndicator.classList.toggle("is-fetching", busy);
  }

  function validateStatusPayload(data) {
    if (!data || typeof data !== "object" || Array.isArray(data)) {
      throw new Error("响应不是预期的 JSON 对象");
    }
    return data;
  }

  function getStoredApiToken() {
    try {
      const token = localStorage.getItem(API_TOKEN_STORAGE_KEY);
      return token ? token.trim() : "";
    } catch (err) {
      return "";
    }
  }

  function setStoredApiToken(token) {
    try {
      if (token) localStorage.setItem(API_TOKEN_STORAGE_KEY, token);
      else localStorage.removeItem(API_TOKEN_STORAGE_KEY);
    } catch (err) {
      console.warn("保存本地 API 令牌失败：", err);
    }
  }

  async function getApiToken() {
    const bridge = window.mtsDesktop;
    if (bridge && typeof bridge.getApiToken === "function") {
      try {
        const token = await bridge.getApiToken();
        if (typeof token === "string" && token.trim()) return token.trim();
      } catch (err) {
        console.warn("读取桌面端 API 令牌失败：", err);
      }
    }
    return getStoredApiToken();
  }

  async function apiFetch(url, options = {}) {
    const token = await getApiToken();
    const headers = { ...(options.headers || {}) };
    if (token) headers.Authorization = `Bearer ${token}`;
    const resp = await fetch(url, { ...options, headers, cache: "no-store" });
    if (resp.status === 401) {
      const err = new Error(
        token
          ? "后端拒绝了本地 API 令牌（HTTP 401），请检查设置中的令牌是否与后端一致"
          : "缺少本地 API 令牌（HTTP 401），请在设置中填写后端启动日志显示的令牌"
      );
      err.status = 401;
      throw err;
    }
    return resp;
  }

  async function fetchStatus() {
    const resp = await apiFetch("/api/status", { cache: "no-store" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    return validateStatusPayload(await resp.json());
  }

  async function postRefresh(sources) {
    const resp = await apiFetch("/api/refresh", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sources }),
    });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    return validateStatusPayload(await resp.json());
  }

  // 当前勾选显示的数据源 key 列表（按固定显示顺序）。
  function getVisibleSources() {
    return SOURCE_ORDER.filter((def) => state.visibility[def.key] !== false).map((def) => def.key);
  }

  function retryHint() {
    const s = state.refreshSettings;
    if (s.autoRefresh && s.autoRefreshIntervalSec > 0) {
      return `${s.autoRefreshIntervalSec} 秒后自动重试，也可点击“手动刷新”立即重试。`;
    }
    return "自动刷新已关闭，可点击“手动刷新”重试。";
  }

  function markSuccess(data, { clockText, titleText }) {
    render(data);
    const now = new Date();
    state.lastFetchAt = now.getTime();
    globalUpdatedEl.textContent = `上次刷新：${formatClock(now)}`;
    globalUpdatedEl.title = `${titleText}（${now.toLocaleString()}）`;
    fetchErrorEl.hidden = true;
    fetchErrorEl.textContent = "";
    pollIndicator.classList.remove("has-error");
    updateRefreshLabels();
  }

  function markFailure(err, actionText) {
    const msg = err && err.message ? err.message : String(err);
    console.error(`${actionText}失败：`, err);
    pollIndicator.classList.add("has-error");
    pollIndicator.title = `${actionText}失败，保留上次成功的数据`;
    fetchErrorEl.hidden = false;
    fetchErrorEl.textContent = `${actionText}失败（${msg}），已保留上次成功的数据；${retryHint()}`;
  }

  function maybeOpenTokenSettings(err) {
    if (!err || err.status !== 401 || state.isDesktop) return;
    openStandaloneSettingsModal();
    setStandaloneStatus(
      "读取后端数据需要本地 API 令牌：请填写后端启动日志中显示的令牌（或 .env 中的 API_LOCAL_TOKEN）。",
      "error"
    );
  }

  // 页面加载时只读取一次后端缓存快照（不触发任何采集）。
  function loadCachedStatus() {
    if (state.inFlight) return state.inFlight;
    state.inFlight = (async () => {
      setBusy(true);
      try {
        const data = await fetchStatus();
        markSuccess(data, {
          titleText: "页面加载时读取后端缓存 /api/status（不触发第三方采集）",
        });
        return true;
      } catch (err) {
        maybeOpenTokenSettings(err);
        markFailure(err, "读取 /api/status");
        return false;
      } finally {
        setBusy(false);
        state.inFlight = null;
      }
    })();
    return state.inFlight;
  }

  // 手动刷新与自动刷新都走这里：只把“当前显示的数据源”发给 POST /api/refresh。
  function refreshVisibleSources() {
    if (state.inFlight) return state.inFlight;
    const sources = getVisibleSources();
    state.inFlight = (async () => {
      setBusy(true);
      try {
        const data = await postRefresh(sources);
        const sourceText = sources.length ? `采集：${sources.join("、")}` : "当前没有显示的数据源";
        markSuccess(data, {
          titleText: `已触发 POST /api/refresh（${sourceText}）`,
        });
        return true;
      } catch (err) {
        maybeOpenTokenSettings(err);
        markFailure(err, "刷新");
        return false;
      } finally {
        setBusy(false);
        state.inFlight = null;
      }
    })();
    return state.inFlight;
  }

  // --- 刷新设置（Electron IPC / 浏览器 localStorage）与自动刷新定时器 ------

  function sanitizeRefreshSettings(raw) {
    const out = { ...DEFAULT_REFRESH_SETTINGS };
    if (raw && typeof raw === "object") {
      if (typeof raw.autoRefresh === "boolean") out.autoRefresh = raw.autoRefresh;
      const n = Number(raw.autoRefreshIntervalSec);
      if (Number.isFinite(n)) {
        const rounded = Math.round(n);
        out.autoRefreshIntervalSec = Math.min(
          MAX_INTERVAL_SEC,
          Math.max(MIN_INTERVAL_SEC, rounded)
        );
      }
    }
    return out;
  }

  function loadRefreshSettingsLocal() {
    try {
      const raw = localStorage.getItem(REFRESH_SETTINGS_STORAGE_KEY);
      if (!raw) return { ...DEFAULT_REFRESH_SETTINGS };
      return sanitizeRefreshSettings(JSON.parse(raw));
    } catch (err) {
      console.warn("读取自动刷新设置失败，使用默认设置（自动刷新关闭）：", err);
      return { ...DEFAULT_REFRESH_SETTINGS };
    }
  }

  function saveRefreshSettingsLocal() {
    try {
      localStorage.setItem(REFRESH_SETTINGS_STORAGE_KEY, JSON.stringify(state.refreshSettings));
    } catch (err) {
      console.warn("保存自动刷新设置失败（本次会话内仍生效）：", err);
    }
  }

  function updateRefreshLabels() {
    const s = state.refreshSettings;
    const enabled = s.autoRefresh === true && s.autoRefreshIntervalSec > 0;
    if (refreshPolicyLabel) {
      refreshPolicyLabel.textContent = enabled
        ? `自动刷新开启：每 ${s.autoRefreshIntervalSec} 秒刷新当前显示的数据源`
        : "自动刷新已关闭（仅点击“手动刷新”时更新当前显示的数据源）";
    }
    if (pollIndicator) {
      pollIndicator.classList.toggle("is-idle", !enabled);
      pollIndicator.title = enabled
        ? `每 ${s.autoRefreshIntervalSec} 秒对当前显示的数据源触发一次采集`
        : "自动刷新已关闭（仅在点击“手动刷新”时更新）";
    }
  }

  function clearAutoRefreshTimer() {
    if (refreshTimer !== null) {
      clearInterval(refreshTimer);
      refreshTimer = null;
    }
  }

  // 自动刷新关闭或间隔 <= 0 时完全不创建定时器（无任何轮询）。
  function scheduleAutoRefresh() {
    clearAutoRefreshTimer();
    const s = state.refreshSettings;
    if (s.autoRefresh !== true) return;
    const sec = Number(s.autoRefreshIntervalSec);
    if (!Number.isFinite(sec) || sec <= 0) return;
    refreshTimer = setInterval(() => {
      // 每次触发时都重新读取当前显隐状态，只刷新显示中的数据源。
      refreshVisibleSources();
    }, Math.round(sec) * 1000);
  }

  // 应用刷新设置；persistLocal=true 时写入 localStorage（浏览器独立模式）。
  function applyRefreshSettings(raw, { persistLocal = false } = {}) {
    const next = sanitizeRefreshSettings(raw);
    state.refreshSettings = next;
    state.refreshSettingsKey = `${next.autoRefresh}|${next.autoRefreshIntervalSec}`;
    if (persistLocal) saveRefreshSettingsLocal();
    updateRefreshLabels();
    scheduleAutoRefresh();
  }

  // --- 浏览器独立模式的设置弹层（无 Electron 时用 localStorage 持久化） ----

  const standaloneModal = document.getElementById("settings-modal");
  const standaloneAutoRefreshEl = document.getElementById("standalone-auto-refresh");
  const standaloneIntervalEl = document.getElementById("standalone-interval-sec");
  const standaloneTokenEl = document.getElementById("standalone-api-token");
  const standaloneStatusEl = document.getElementById("standalone-settings-status");
  const standaloneSaveBtn = document.getElementById("standalone-settings-save");
  const standaloneCancelBtn = document.getElementById("standalone-settings-cancel");

  function setStandaloneStatus(text, kind) {
    if (!standaloneStatusEl) return;
    standaloneStatusEl.textContent = text || "";
    standaloneStatusEl.className = `settings-status${kind ? ` is-${kind}` : ""}`;
  }

  function syncStandaloneIntervalEnabled() {
    if (standaloneAutoRefreshEl && standaloneIntervalEl) {
      standaloneIntervalEl.disabled = !standaloneAutoRefreshEl.checked;
    }
  }

  function closeStandaloneSettingsModal() {
    if (standaloneModal) standaloneModal.hidden = true;
  }

  function openStandaloneSettingsModal() {
    if (!standaloneModal) return;
    standaloneAutoRefreshEl.checked = state.refreshSettings.autoRefresh === true;
    standaloneIntervalEl.value = String(
      state.refreshSettings.autoRefreshIntervalSec || DEFAULT_REFRESH_SETTINGS.autoRefreshIntervalSec
    );
    if (standaloneTokenEl) standaloneTokenEl.value = getStoredApiToken();
    syncStandaloneIntervalEnabled();
    setStandaloneStatus("");
    standaloneModal.hidden = false;
    standaloneAutoRefreshEl.focus();
  }

  function saveStandaloneSettings() {
    const raw = standaloneIntervalEl.value.trim();
    const interval = Number(raw);
    if (
      !raw ||
      !Number.isFinite(interval) ||
      !Number.isInteger(interval) ||
      interval < MIN_INTERVAL_SEC ||
      interval > MAX_INTERVAL_SEC
    ) {
      setStandaloneStatus(
        `刷新间隔需为 ${MIN_INTERVAL_SEC}–${MAX_INTERVAL_SEC} 之间的整数（秒）；下限 ${MIN_INTERVAL_SEC} 秒用于避免过于频繁地触发采集（如 TuziAPI 滑块验证码可能触发 429/账号风控）。`,
        "error"
      );
      standaloneIntervalEl.focus();
      return;
    }
    const token = standaloneTokenEl ? standaloneTokenEl.value.trim() : getStoredApiToken();
    if (!token) {
      setStandaloneStatus(
        "请填写本地 API 令牌（后端启动日志中显示，或 .env 中的 API_LOCAL_TOKEN）。",
        "error"
      );
      if (standaloneTokenEl) standaloneTokenEl.focus();
      return;
    }
    setStoredApiToken(token);
    applyRefreshSettings(
      { autoRefresh: standaloneAutoRefreshEl.checked, autoRefreshIntervalSec: interval },
      { persistLocal: true }
    );
    closeStandaloneSettingsModal();
    if (!state.isDesktop) loadCachedStatus();
  }

  function bindStandaloneSettingsModal() {
    if (!standaloneModal) return;
    standaloneAutoRefreshEl.addEventListener("change", () => {
      syncStandaloneIntervalEnabled();
      setStandaloneStatus("");
    });
    standaloneIntervalEl.addEventListener("input", () => setStandaloneStatus(""));
    standaloneSaveBtn.addEventListener("click", saveStandaloneSettings);
    standaloneCancelBtn.addEventListener("click", closeStandaloneSettingsModal);
    standaloneModal.addEventListener("click", (event) => {
      if (event.target === standaloneModal) closeStandaloneSettingsModal();
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !standaloneModal.hidden) {
        event.preventDefault();
        closeStandaloneSettingsModal();
      }
    });
  }

  // --- Electron 桌面端设置桥接（autoRefresh + interval + sourceVisibility） --

  function applyDesktopSettings(settings) {
    if (!settings || typeof settings !== "object") return;
    applyVisibilityFromSettings(settings.sourceVisibility);
    const next = sanitizeRefreshSettings(settings);
    const key = `${next.autoRefresh}|${next.autoRefreshIntervalSec}`;
    // 仅显隐状态变化时不要重建定时器（避免已开启的自动刷新倒计时被重置）。
    if (key === state.refreshSettingsKey) return;
    state.refreshSettings = next;
    state.refreshSettingsKey = key;
    updateRefreshLabels();
    scheduleAutoRefresh();
  }

  function openSettings() {
    const bridge = window.mtsDesktop;
    if (state.isDesktop && bridge && typeof bridge.openSettings === "function") {
      bridge.openSettings();
      return;
    }
    openStandaloneSettingsModal();
  }

  function initDesktopBridge() {
    const bridge = window.mtsDesktop;
    if (!bridge || typeof bridge !== "object") return;

    if (typeof bridge.onSettingsChanged === "function") {
      bridge.onSettingsChanged((settings) => applyDesktopSettings(settings));
    }
    if (typeof bridge.getSettings === "function") {
      Promise.resolve(bridge.getSettings())
        .then((settings) => {
          const hadVisibility = applyVisibilityFromSettings(settings && settings.sourceVisibility);
          applyDesktopSettings(settings);
          // 从旧版本升级（settings.json 里还没有显隐状态）时，把 localStorage
          // 里已有的显隐偏好迁移保存进 settings.json。
          if (!hadVisibility && typeof bridge.saveSettings === "function") {
            Promise.resolve(
              bridge.saveSettings({ sourceVisibility: { ...state.visibility } })
            ).catch((err) => console.warn("迁移数据源显隐设置到 settings.json 失败：", err));
          }
        })
        .catch((err) => console.warn("读取桌面端设置失败，使用默认刷新设置（自动刷新关闭）：", err));
    }
  }

  function init() {
    // 浏览器独立模式支持首次用 ?token=<token> 打开页面，保存到 localStorage
    // 后立即从地址栏移除，方便把启动日志中的令牌粘贴一次即可。
    try {
      const params = new URLSearchParams(window.location.search);
      const urlToken = params.get("token");
      if (urlToken && urlToken.trim()) {
        setStoredApiToken(urlToken.trim());
        params.delete("token");
        const qs = params.toString();
        const cleanUrl = `${window.location.pathname}${qs ? `?${qs}` : ""}${window.location.hash}`;
        window.history.replaceState(null, "", cleanUrl);
      }
    } catch (err) {
      /* 忽略地址栏解析/替换失败 */
    }

    state.isDesktop = !!(window.mtsDesktop && typeof window.mtsDesktop === "object");
    state.visibility = loadVisibility();
    // Electron 中的自动刷新设置以 settings.json 为准（等待 IPC 读取）；
    // 浏览器独立模式从 localStorage 读取。
    state.refreshSettings = state.isDesktop ? { ...DEFAULT_REFRESH_SETTINGS } : loadRefreshSettingsLocal();
    state.refreshSettingsKey = "";

    buildToggles();
    buildCards();
    applyVisibility();
    render(null); // 初始占位：全部卡片“等待中”

    // 设置按钮在桌面端打开独立设置窗口，在浏览器中打开本地设置弹层。
    settingsBtn.hidden = false;
    settingsBtn.addEventListener("click", openSettings);
    bindStandaloneSettingsModal();

    refreshBtn.addEventListener("click", () => {
      refreshVisibleSources();
    });

    // 首次只读取后端缓存快照（不采集）；真正的采集由自动刷新/手动刷新触发。
    loadCachedStatus();

    updateRefreshLabels();
    if (!state.isDesktop) {
      scheduleAutoRefresh();
    }
    initDesktopBridge();
  }

  init();
})();
