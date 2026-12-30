import { mountStatusBanner } from "./status_banner.js?v=1798567419";
// Dashboard state store, live /ws stream manager, and card module host.

import {
  apiGet,
  apiPost,
  createEl,
  formatBrisbaneTime,
  redirectToLogin,
  setButtonBusy,
  showToast,
} from "./api.js?v=1";
import { mountScenesAndLightning } from "./scenes_lightning.js?v=1798064776";
import { mountBarLights } from "./bar_lights.js?v=1";
import { mountAircon } from "./aircon.js?v=1";
import { mountPlugs } from "./plugs.js?v=1798662931";
import { mountPoolTableLights } from "./pool_table_lights.js?v=3";
import { mountYamaha } from "./yamaha.js?v=1798576397";
import { mountSpotify } from "./spotify.js?v=1798656341";
import { mountFireTV } from "./firetv.js?v=1798104314";
import { mountSceneBuilder } from "./scene_builder.js?v=1798085186";
import { mountBroadlink } from "./broadlink.js?v=1798087696";
/* === CARD-IMPORTS === */

const DOMAINS = ["bar_lights", "pool_table_lights", "plugs", "aircon", "yamaha", "lightning", "scenes"];

const BACKOFF_BASE_MS = 1000;
const BACKOFF_MAX_MS = 15000;
const CAP_BACKOFF_MIN_MS = 5000;
const HEARTBEAT_CHECK_MS = 15000;
const HEARTBEAT_PING_AFTER_MS = 45000;
const HEARTBEAT_TIMEOUT_MS = 65000;
const SYNC_THROTTLE_MS = 3000;
const INITIAL_FALLBACK_MS = 2500;

const root = document.querySelector(".dash-root");

const state = {
  meta: {
    scope: root?.dataset.scope || "",
    username: root?.dataset.username || "",
    user: null,
    ts_utc: null,
    started: false,
    started_at: null,
    mock: false,
    startup_errors: {},
  },
  bar_lights: null,
  pool_table_lights: null,
  plugs: null,
  aircon: null,
  yamaha: null,
  lightning: null,
  scenes: null,
  wsStatus: "connecting",
};

const renderers = new Map(DOMAINS.map((domain) => [domain, new Set()]));

let ws = null;
let shouldReconnect = true;
let unloading = false;
let hasSnapshot = false;
let hasConnectedOnce = false;
let reconnectAttempt = 0;
let reconnectTimer = null;
let fallbackTimer = null;
let heartbeatTimer = null;
let lastMessageAt = 0;
let pingInFlight = false;
let lastSyncSentAt = 0;
let capToastShown = false;

function setPill(id, text, variantClass) {
  const el = document.getElementById(id);
  if (!el) {
    return;
  }
  el.textContent = text;
  el.className = `ha-pill ${variantClass}`;
}

function setWsStatus(status, labelOverride = null) {
  state.wsStatus = status;
  const pill = document.getElementById("ws-status-pill");
  const textEl = document.getElementById("ws-status-text");
  if (!pill || !textEl) {
    return;
  }

  const labels = {
    connecting: "Connecting\u2026",
    live: "Live",
    reconnecting: "Reconnecting\u2026",
    offline: "Offline",
  };
  const classes = {
    connecting: "ha-pill-connecting",
    live: "ha-pill-live",
    reconnecting: "ha-pill-reconnecting",
    offline: "ha-pill-offline",
  };

  pill.className = `ha-pill ${classes[status] || "ha-pill-muted"}`;
  textEl.textContent = labelOverride || labels[status] || status;
}

function updateTimestamp(tsUtc) {
  if (!tsUtc) {
    return;
  }
  state.meta.ts_utc = tsUtc;
  const el = document.getElementById("last-updated");
  if (!el) {
    return;
  }
  el.textContent = `Updated ${formatBrisbaneTime(tsUtc)}`;
  el.title = tsUtc;
}

function renderStartupErrors() {
  const box = document.getElementById("startup-errors");
  if (!box) {
    return;
  }
  const errors = state.meta.startup_errors;
  const entries = errors && typeof errors === "object" ? Object.entries(errors) : [];
  if (entries.length === 0) {
    box.hidden = true;
    box.replaceChildren();
    return;
  }

  const list = createEl(
    "ul",
    { style: { margin: "6px 0 0", paddingLeft: "18px" } },
    entries.map(([key, msg]) =>
      createEl("li", {}, createEl("strong", { text: `${key}: ` }), String(msg))
    )
  );
  box.replaceChildren(
    createEl("strong", { text: "Driver startup warnings:" }),
    list
  );
  box.hidden = false;
}

function renderChrome() {
  const mockBadge = document.getElementById("mock-badge");
  if (mockBadge) {
    mockBadge.hidden = !state.meta.mock;
  }

  const dartsBadge = document.getElementById("darts-mute-badge");
  if (dartsBadge) {
    const dartsActive = Boolean(state.lightning?.darts_mode || state.scenes?.darts_mode);
    const effect = state.scenes?.effect;
    const loopActive = effect?.mode === "loop" && Boolean(effect?.active_effect);
    dartsBadge.hidden = !(dartsActive || loopActive);
    if (loopActive) {
      const match = (state.scenes?.scenes || []).find((item) => item.slug === effect.active_effect);
      const label = match ? match.label : effect.active_effect;
      dartsBadge.textContent = `${label} \u00b7 Lightning muted`;
    } else if (dartsActive) {
      dartsBadge.textContent =
        state.lightning?.mute_in_darts === false
          ? "Darts mode"
          : "Darts \u00b7 Lightning muted";
    }
  }

  updateTimestamp(state.meta.ts_utc);
  renderStartupErrors();
  renderHeaderBadges();
}

function renderHeaderBadges() {
  const scenes = state.scenes;
  if (scenes) {
    const effect = scenes.effect;
    if (effect?.burst_active) {
      setPill("scenes-summary-badge", "Celebrate", "ha-pill-accent");
    } else if (effect?.mode === "loop" && effect?.active_effect) {
      const match = (scenes.scenes || []).find((item) => item.slug === effect.active_effect);
      const label = match ? match.label : effect.active_effect;
      const spd = effect.speed_label || effect.speed || "";
      setPill("scenes-summary-badge", spd ? `${label} \u00b7 ${spd}` : label, "ha-pill-accent");
    } else if (scenes.active_scene) {
      const match = (scenes.scenes || []).find((item) => item.slug === scenes.active_scene);
      setPill("scenes-summary-badge", match ? match.label : scenes.active_scene, "ha-pill-accent");
    } else if (state.bar_lights?.any_on) {
      setPill("scenes-summary-badge", "Custom", "ha-pill-muted");
    } else {
      setPill("scenes-summary-badge", "Idle", "ha-pill-muted");
    }
  }

  const bar = state.bar_lights;
  if (bar) {
    const total = Number(bar.total_count ?? (bar.bulbs || []).length);
    const online = Number(bar.online_count ?? 0);
    const onCount = (bar.bulbs || []).filter((b) => b.on).length;
    if (bar.enabled === false) {
      setPill("bar-summary-badge", "Disabled", "ha-pill-muted");
    } else if (bar.effect_active) {
      setPill("bar-summary-badge", "Sweep active", "ha-pill-accent");
    } else if (total > 0 && online === 0) {
      setPill("bar-summary-badge", "Offline", "ha-pill-offline");
    } else if (online < total) {
      setPill("bar-summary-badge", `${onCount}/${total} on \u00b7 ${total - online} offline`, "ha-pill-warn");
    } else if (bar.any_on) {
      setPill("bar-summary-badge", `${onCount} / ${total} on`, "ha-pill-ok");
    } else {
      setPill("bar-summary-badge", `All off (${total})`, "ha-pill-muted");
    }
  }

  const ac = state.aircon;
  if (ac) {
    const heading = document.getElementById("heading-aircon");
    if (heading && ac.name) {
      heading.textContent = ac.name;
    }
    if (ac.enabled === false) {
      setPill("aircon-summary-badge", "Disabled", "ha-pill-muted");
    } else if (!ac.online) {
      setPill("aircon-summary-badge", "Offline", "ha-pill-offline");
    } else if (ac.fault) {
      setPill("aircon-summary-badge", "Fault", "ha-pill-danger");
    } else if (ac.on) {
      const modeOpt = (ac.options?.modes || []).find((m) => m.value === ac.mode);
      const modeLabel = modeOpt ? modeOpt.label : ac.mode || "On";
      const detail =
        ac.mode !== "fan_only" && ac.setpoint !== null && ac.setpoint !== undefined
          ? `${modeLabel} \u00b7 ${ac.setpoint} \u00b0C`
          : modeLabel;
      setPill("aircon-summary-badge", detail, "ha-pill-ok");
    } else {
      const indoor =
        ac.indoor_temp !== null && ac.indoor_temp !== undefined
          ? `Off \u00b7 ${ac.indoor_temp} \u00b0C`
          : "Off";
      setPill("aircon-summary-badge", indoor, "ha-pill-muted");
    }
  }

  const plugs = state.plugs;
  if (plugs) {
    const watts = Number(plugs.total_power_w || 0);
    setPill("plugs-power-badge", `${watts.toFixed(1)} W`, watts > 0 ? "ha-pill-accent" : "ha-pill-muted");

    const total = Number(plugs.total_count ?? (plugs.plugs || []).length);
    const online = Number(plugs.online_count ?? 0);
    const offlineAlerts = Number(plugs.offline_alert_count ?? (total - online));
    const onCount = (plugs.plugs || []).filter((p) => p.on).length;
    if (plugs.enabled === false) {
      setPill("plugs-summary-badge", "Disabled", "ha-pill-muted");
    } else if (total === 0) {
      setPill("plugs-summary-badge", "No active plugs", "ha-pill-muted");
    } else if (online === 0 && offlineAlerts > 0) {
      setPill("plugs-summary-badge", "Offline", "ha-pill-offline");
    } else if (offlineAlerts > 0) {
      setPill("plugs-summary-badge", `${onCount}/${total} on \u00b7 ${offlineAlerts} offline`, "ha-pill-warn");
    } else if (plugs.any_on) {
      setPill("plugs-summary-badge", `${onCount} / ${total} on`, "ha-pill-ok");
    } else {
      setPill("plugs-summary-badge", `All off (${total})`, "ha-pill-muted");
    }
  }
}

function renderPlaceholder(domain, slice) {
  const targets = {
    scenes: [
      "scenes-body",
      `Synced (${(slice?.scenes || []).length} scenes ready) \u2014 controls arrive in Step 4-4.`,
    ],
    lightning: [
      "lightning-body",
      `Lightning Chaser synced (${slice?.enabled ? "armed" : "disabled"}) \u2014 panel arrives in Step 4-4.`,
    ],
    bar_lights: [
      "bar-lights-body",
      `Synced (${slice?.online_count ?? 0}/${slice?.total_count ?? 0} bulbs online) \u2014 controls arrive in Step 4-5.`,
    ],
    aircon: [
      "aircon-body",
      `Synced (indoor ${slice?.indoor_temp ?? "\u2014"} \u00b0C, outdoor ${slice?.outdoor_temp ?? "\u2014"} \u00b0C) \u2014 controls arrive in Step 4-6.`,
    ],
    plugs: [
      "plugs-body",
      `Synced (${slice?.online_count ?? 0}/${slice?.total_count ?? 0} active plugs, ${slice?.spare_count ?? 0} spares) \u2014 controls arrive in Step 4-7.`,
    ],
  };

  const entry = targets[domain];
  if (!entry) {
    return;
  }
  const container = document.getElementById(entry[0]);
  if (!container) {
    return;
  }
  container.replaceChildren(
    createEl("p", { className: "muted small dash-loading-note", text: entry[1] })
  );
}

function notifyDomain(domain) {
  const slice = state[domain];
  if (!slice) {
    return;
  }
  const handlers = renderers.get(domain);
  if (!handlers || handlers.size === 0) {
    renderPlaceholder(domain, slice);
    return;
  }
  for (const fn of handlers) {
    try {
      fn(slice, state);
    } catch (err) {
      console.error(`Error rendering domain "${domain}":`, err);
    }
  }
}

function applyFullState(payload) {
  if (!payload || typeof payload !== "object") {
    return;
  }
  hasSnapshot = true;
  if (fallbackTimer !== null) {
    window.clearTimeout(fallbackTimer);
    fallbackTimer = null;
  }

  state.meta = {
    scope: payload.scope ?? state.meta.scope,
    username: payload.user?.username ?? state.meta.username,
    user: payload.user ?? state.meta.user,
    ts_utc: payload.ts_utc ?? state.meta.ts_utc,
    started: Boolean(payload.started ?? state.meta.started),
    started_at: payload.started_at ?? state.meta.started_at,
    mock: Boolean(payload.mock ?? state.meta.mock),
    startup_errors: payload.startup_errors ?? {},
  };

  for (const domain of DOMAINS) {
    if (payload[domain] && typeof payload[domain] === "object") {
      state[domain] = payload[domain];
    }
  }

  renderChrome();
  for (const domain of DOMAINS) {
    notifyDomain(domain);
  }
}

function applyDomainSlice(domain, slice, tsUtc = null) {
  if (!DOMAINS.includes(domain) || !slice || typeof slice !== "object") {
    return;
  }
  state[domain] = slice;
  if (tsUtc) {
    state.meta.ts_utc = tsUtc;
  }
  renderChrome();
  notifyDomain(domain);
}

function applyPartialFromResponse(payload, hintDomain = null) {
  if (!payload || typeof payload !== "object") {
    return false;
  }

  if (payload.state && typeof payload.state === "object") {
    const nestedMatches = DOMAINS.filter(
      (d) => payload.state[d] && typeof payload.state[d] === "object"
    );
    if (nestedMatches.length >= 2) {
      applyFullState(payload.state);
      return true;
    }
    if (hintDomain && DOMAINS.includes(hintDomain)) {
      applyDomainSlice(hintDomain, payload.state, payload.ts_utc || null);
      return true;
    }
  }

  const directMatches = DOMAINS.filter((d) => payload[d] && typeof payload[d] === "object");
  if (directMatches.length === DOMAINS.length && typeof payload.scope === "string") {
    applyFullState(payload);
    return true;
  }
  if (directMatches.length > 0) {
    for (const domain of directMatches) {
      applyDomainSlice(domain, payload[domain], payload.ts_utc || null);
    }
    return true;
  }
  return false;
}

function buildWsUrl() {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${window.location.host}/ws`;
}

function sendWsFrame(frame) {
  if (!ws || ws.readyState !== WebSocket.OPEN) {
    return false;
  }
  try {
    ws.send(JSON.stringify(frame));
    return true;
  } catch {
    return false;
  }
}

function requestSync(force = false) {
  const now = Date.now();
  if (!force && now - lastSyncSentAt < SYNC_THROTTLE_MS) {
    return false;
  }
  if (sendWsFrame({ type: "sync" })) {
    lastSyncSentAt = now;
    return true;
  }
  return false;
}

function stopHeartbeat() {
  if (heartbeatTimer !== null) {
    window.clearInterval(heartbeatTimer);
    heartbeatTimer = null;
  }
  pingInFlight = false;
}

function startHeartbeat(socket) {
  stopHeartbeat();
  lastMessageAt = Date.now();
  heartbeatTimer = window.setInterval(() => {
    if (socket !== ws || socket.readyState !== WebSocket.OPEN) {
      return;
    }
    const idleMs = Date.now() - lastMessageAt;
    if (idleMs >= HEARTBEAT_TIMEOUT_MS) {
      socket.close(4000, "heartbeat timeout");
    } else if (idleMs >= HEARTBEAT_PING_AFTER_MS && !pingInFlight) {
      pingInFlight = sendWsFrame({ type: "ping" });
    }
  }, HEARTBEAT_CHECK_MS);
}

function clearReconnectTimer() {
  if (reconnectTimer !== null) {
    window.clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
}

function scheduleReconnect({ immediate = false, minDelayMs = 0, resetBackoff = false } = {}) {
  if (!shouldReconnect || unloading) {
    return;
  }
  if (navigator.onLine === false) {
    setWsStatus("offline");
    return;
  }
  clearReconnectTimer();
  if (resetBackoff) {
    reconnectAttempt = 0;
  }

  let delay = 0;
  if (!immediate) {
    const exp = Math.min(BACKOFF_MAX_MS, BACKOFF_BASE_MS * 2 ** reconnectAttempt);
    reconnectAttempt = Math.min(reconnectAttempt + 1, 6);
    const jitter = exp * (0.8 + Math.random() * 0.4);
    delay = Math.max(minDelayMs, Math.round(jitter));
  }

  setWsStatus(hasConnectedOnce ? "reconnecting" : "connecting");
  reconnectTimer = window.setTimeout(() => {
    reconnectTimer = null;
    connectWs();
  }, delay);
}

function handleWsMessage(raw) {
  lastMessageAt = Date.now();
  pingInFlight = false;

  let frame;
  try {
    frame = JSON.parse(raw);
  } catch {
    return;
  }
  if (!frame || typeof frame !== "object") {
    return;
  }

  if (frame.type === "snapshot" && frame.data) {
    applyFullState({ ...frame.data, scope: frame.scope ?? frame.data.scope, ts_utc: frame.ts_utc ?? frame.data.ts_utc });
  } else if (frame.type === "update" && frame.domain && frame.data) {
    applyDomainSlice(frame.domain, frame.data, frame.ts_utc || null);
  } else if (frame.type === "ping" || frame.type === "pong") {
    // Heartbeat received; lastMessageAt is already refreshed above.
  } else if (frame.type === "error" && frame.error) {
    showToast(frame.error, "warn");
  }
}

function connectWs() {
  if (!shouldReconnect || unloading) {
    return;
  }
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
    return;
  }
  if (navigator.onLine === false) {
    setWsStatus("offline");
    return;
  }

  clearReconnectTimer();
  setWsStatus(hasConnectedOnce ? "reconnecting" : "connecting");

  const socket = new WebSocket(buildWsUrl());
  ws = socket;

  socket.addEventListener("open", () => {
    if (socket !== ws) {
      return;
    }
    hasConnectedOnce = true;
    reconnectAttempt = 0;
    capToastShown = false;
    setWsStatus("live");
    startHeartbeat(socket);
  });

  socket.addEventListener("message", (event) => {
    if (socket !== ws || typeof event.data !== "string") {
      return;
    }
    handleWsMessage(event.data);
  });

  socket.addEventListener("error", () => {
    // Browser always fires a matching close event; handle retries there.
  });

  socket.addEventListener("close", (event) => {
    if (socket !== ws) {
      return;
    }
    ws = null;
    stopHeartbeat();

    if (unloading) {
      return;
    }
    if (event.code === 4401) {
      shouldReconnect = false;
      setWsStatus("offline", "Signed out");
      redirectToLogin();
      return;
    }
    if (event.code === 4403) {
      shouldReconnect = false;
      setWsStatus("offline", "Blocked");
      showToast("Live stream rejected (origin mismatch). Reload the page.", "error");
      return;
    }
    if (event.code === 1001) {
      scheduleReconnect({ resetBackoff: true, minDelayMs: 900 });
      return;
    }
    if (event.code === 1013) {
      if (!capToastShown) {
        capToastShown = true;
        showToast("Live stream client limit reached. Retrying shortly\u2026", "warn");
      }
      scheduleReconnect({ minDelayMs: CAP_BACKOFF_MIN_MS });
      return;
    }
    scheduleReconnect();
  });
}

async function fetchStateHttp() {
  try {
    const data = await apiGet("/api/state");
    applyFullState(data);
    return data;
  } catch (err) {
    if (err.status !== 401 && !hasSnapshot) {
      showToast(err.message, "warn");
    }
    return null;
  }
}

async function sendCommand(
  path,
  body = undefined,
  {
    domain = null,
    button = null,
    successMessage = null,
    silentError = false,
    allowStatuses = null,
    rethrow = false,
  } = {}
) {
  setButtonBusy(button, true);
  try {
    const result = await apiPost(path, body, { allowStatuses });
    const payload = allowStatuses ? result.data : result;
    const applied = applyPartialFromResponse(payload, domain);

    if (payload && Array.isArray(payload.skipped_locked) && payload.skipped_locked.length > 0) {
      const names = payload.skipped_locked.join(", ");
      showToast(`Skipped locked plug(s): ${names}.`, "warn");
    }
    if (successMessage && (!allowStatuses || result.ok)) {
      showToast(successMessage, "ok");
    }
    if (!applied && (!ws || ws.readyState !== WebSocket.OPEN)) {
      await fetchStateHttp();
    }
    return result;
  } catch (err) {
    if (err.status === 401) {
      if (rethrow) {
        throw err;
      }
      return null;
    }
    if (err.data) {
      applyPartialFromResponse(err.data, domain);
    }
    if (!silentError) {
      const level = err.status === 409 ? "warn" : "error";
      showToast(err.message, level);
    }
    if (rethrow) {
      throw err;
    }
    return null;
  } finally {
    setButtonBusy(button, false);
  }
}

function bindRefreshButton(id, path, domain, successMessage) {
  const btn = document.getElementById(id);
  if (!btn) {
    return;
  }
  btn.addEventListener("click", () => {
    sendCommand(path, {}, { domain, button: btn, successMessage });
  });
}

export const dashboard = {
  getState: () => state,
  onRender(domain, fn) {
    const set = renderers.get(domain);
    if (!set) {
      throw new Error(`Unknown dashboard domain: ${domain}`);
    }
    set.add(fn);
    if (state[domain]) {
      fn(state[domain], state);
    }
  },
  sendCommand,
  applyPartialFromResponse,
  requestSync,
  refreshAll: () => sendCommand("/api/refresh", {}, { successMessage: "All devices refreshed." }),
};

function registerServiceWorker() {
  if (!("serviceWorker" in navigator) || !window.isSecureContext) {
    return;
  }
  const doRegister = () => {
    navigator.serviceWorker
      .register("/sw.js", { scope: "/", updateViaCache: "none" })
      .catch((err) => {
        console.warn("Service worker registration failed:", err);
      });
  };
  if (document.readyState === "complete") {
    doRegister();
  } else {
    window.addEventListener("load", doRegister, { once: true });
  }
}

function init() {
  if (!root) {
    return;
  }

  mountScenesAndLightning(dashboard);
  mountBarLights(dashboard);
  mountAircon(dashboard);
  mountPlugs(dashboard);
  mountPoolTableLights(dashboard);
  mountYamaha(dashboard);
  mountSpotify();
  mountFireTV();
  mountSceneBuilder(dashboard);
  mountBroadlink();
  /* === CARD-MOUNTS === */

  bindRefreshButton("btn-refresh-all", "/api/refresh", null, "All devices refreshed.");
  bindRefreshButton("btn-refresh-bar", "/api/bar-lights/refresh", "bar_lights", "Bar downlights refreshed.");
  bindRefreshButton("btn-refresh-pool-table", "/api/pool-table-lights/refresh", "pool_table_lights", "Pool table lights refreshed.");
  bindRefreshButton("btn-refresh-aircon", "/api/aircon/refresh", "aircon", "Living/Media Room A/C refreshed.");

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && shouldReconnect) {
      fetchStateHttp();
      fetchStateHttp();
      if (ws && ws.readyState === WebSocket.OPEN) {
        requestSync(true);
      } else {
        scheduleReconnect({ immediate: true, resetBackoff: true });
      }
    }
  });

  window.addEventListener("online", () => {
    if (shouldReconnect) {
      fetchStateHttp();
      scheduleReconnect({ immediate: true, resetBackoff: true });
    }
  });

  window.addEventListener("offline", () => {
    clearReconnectTimer();
    setWsStatus("offline");
  });

  window.addEventListener("pageshow", (event) => {
    if (event.persisted && shouldReconnect) {
      unloading = false;
      if (ws && ws.readyState === WebSocket.OPEN) {
        requestSync(true);
      } else {
        scheduleReconnect({ immediate: true, resetBackoff: true });
      }
    }
  });

  window.addEventListener("pagehide", () => {
    clearReconnectTimer();
    stopHeartbeat();
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.close(1000, "pagehide");
    }
  });

  window.addEventListener("beforeunload", () => {
    unloading = true;
    clearReconnectTimer();
    stopHeartbeat();
  });

  fallbackTimer = window.setTimeout(() => {
    fallbackTimer = null;
    if (!hasSnapshot) {
      fetchStateHttp();
    }
  }, INITIAL_FALLBACK_MS);

  connectWs();
  registerServiceWorker();
}

init();

mountStatusBanner(dashboard);
