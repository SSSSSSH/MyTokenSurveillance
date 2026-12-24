/**
 * MyTokenSurveillance frontend.
 *
 * Polls GET /api/status on an interval and renders one card per source.
 * A card is highlighted:
 *   - "status-error" when the backend reports status !== "ok" for that
 *     source (collector failed / no data yet from a bad source).
 *   - "status-low"   when status === "ok" but value is below the
 *     configured LOW_BALANCE_THRESHOLDS entry for that source.
 *   - "status-pending" when the source hasn't appeared in /api/status
 *     at all yet (e.g. the very first moment after a cold start, before
 *     the initial poll completes).
 *
 * No build step: this is plain vanilla JS/CSS, served as a static file.
 */

(() => {
  "use strict";

  // Display order + friendly labels for the 6 sources. Must match the
  // `source` field each collector returns (backend/collectors/*.py).
  const SOURCE_ORDER = [
    { key: "codex", label: "Codex" },
    { key: "deepseek", label: "DeepSeek" },
    { key: "tuziapi", label: "TuziAPI" },
    { key: "antigravity", label: "Antigravity" },
    { key: "github_copilot", label: "GitHub Copilot" },
    { key: "vpn_traffic", label: "VPN Traffic (jxdy.top)" },
  ];

  // --- Configurable low-balance thresholds ---------------------------
  // Edit these per source to control when a card is flagged as "low".
  // A source with no entry here is never flagged for being low (only
  // for an error status). Units must match what each collector reports.
  const LOW_BALANCE_THRESHOLDS = {
    codex: 5, // % remaining (from `codex` /status panel via PTY)
    deepseek: 5, // USD
    tuziapi: 10, // USD
    antigravity: 20, // % remaining (from `agy` /usage panel)
    github_copilot: 25, // requests remaining
    vpn_traffic: 10, // GB remaining
  };

  // How often to poll /api/status, in milliseconds.
  const POLL_INTERVAL_MS = 10_000;

  const grid = document.getElementById("card-grid");
  const globalUpdatedEl = document.getElementById("global-updated");
  const refreshLabelEl = document.getElementById("refresh-interval-label");

  refreshLabelEl.textContent = `${Math.round(POLL_INTERVAL_MS / 1000)}s`;

  function formatValue(value, unit) {
    if (value === null || value === undefined) return "--";
    const rounded = Number.isInteger(value) ? value : Math.round(value * 100) / 100;
    return `${rounded}<span class="unit">${unit || ""}</span>`;
  }

  function formatTimestamp(iso) {
    if (!iso) return "never";
    try {
      const d = new Date(iso);
      return d.toLocaleString();
    } catch (_) {
      return iso;
    }
  }

  function cardStateClass(snapshot) {
    if (!snapshot) return "status-pending";
    if (snapshot.status !== "ok") return "status-error";
    const threshold = LOW_BALANCE_THRESHOLDS[snapshot.source];
    if (typeof threshold === "number" && typeof snapshot.value === "number" && snapshot.value < threshold) {
      return "status-low";
    }
    return "status-ok";
  }

  function renderCard(sourceDef, snapshot) {
    const stateClass = cardStateClass(snapshot);
    const card = document.createElement("div");
    card.className = `card ${stateClass}`;
    card.id = `card-${sourceDef.key}`;

    const value = snapshot ? snapshot.value : null;
    const unit = snapshot ? snapshot.unit : "";
    const updatedAt = snapshot ? snapshot.updated_at : null;
    const errorMsg = snapshot && snapshot.status !== "ok" ? snapshot.error : null;

    card.innerHTML = `
      <div class="card-top">
        <span class="card-source">${sourceDef.label}</span>
        <span class="status-dot" title="${stateClass.replace("status-", "")}"></span>
      </div>
      <div class="card-value">${formatValue(value, unit)}</div>
      <div class="card-updated">Updated: ${formatTimestamp(updatedAt)}</div>
      ${errorMsg ? `<div class="card-error-message">${escapeHtml(errorMsg)}</div>` : ""}
    `;
    return card;
  }

  function escapeHtml(str) {
    const div = document.createElement("div");
    div.textContent = str;
    return div.innerHTML;
  }

  function render(statusMap) {
    grid.innerHTML = "";
    let latestTimestamp = null;

    for (const sourceDef of SOURCE_ORDER) {
      const snapshot = statusMap ? statusMap[sourceDef.key] : null;
      grid.appendChild(renderCard(sourceDef, snapshot));
      if (snapshot && snapshot.updated_at) {
        if (!latestTimestamp || snapshot.updated_at > latestTimestamp) {
          latestTimestamp = snapshot.updated_at;
        }
      }
    }

    globalUpdatedEl.textContent = `Last refreshed: ${formatTimestamp(latestTimestamp) || "--"}`;
  }

  async function poll() {
    try {
      const resp = await fetch("/api/status", { cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      render(data);
    } catch (err) {
      console.error("Failed to fetch /api/status:", err);
      // Keep showing the last good render rather than wiping the grid.
    }
  }

  render(null); // initial placeholder render (all cards "pending")
  poll();
  setInterval(poll, POLL_INTERVAL_MS);
})();
