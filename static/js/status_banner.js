import { apiGet } from "./api.js";

// Live scrolling status banner — mirrors existing dashboard/modal pills and Yamaha WS state with zero extra polling.

const TICKER_ITEMS = [
  { label: "Scenes",      ids: ["tile-scenes-status"],                    modal: "modal-scenes", icon: "✨" },
  { label: "Bar Lights",  ids: ["tile-bar-status"],                       modal: "modal-lights", icon: "💡" },
  { label: "Pool Table",  ids: ["tile-pool-table-status"],                modal: "modal-lights", icon: "🎱" },
  { label: "Servery Light", ids: ["tile-servery-light-status"],           modal: "modal-servery-light", icon: "✨" },
  { label: "Front Door Light", ids: ["tile-front-door-light-status"],     modal: "modal-front-door-light", icon: "🚪" },
  { label: "Plugs",       ids: ["tile-plugs-status", "tile-plugs-power"], modal: "modal-plugs",  icon: "🔌" },
  { label: "A/C",         ids: ["tile-aircon-status"],                    modal: "modal-aircon", icon: "❄️" },
  { label: "TV",          ids: ["tile-firetv-status"],                    modal: "modal-firetv", icon: "📺" },
];

let latestYamaha = null;
let latestMc20 = null;
let latestSpotifyTrack = null;
let latestNetworkDevices = [];
let latestBroadlink = {};
let latestNavidrome = null;

function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function readItem(item) {
  const parts = [];
  let active = false;
  for (const id of item.ids) {
    const el = document.getElementById(id);
    if (!el) continue;
    const txt = (el.textContent || "").trim();
    if (!txt) continue;
    parts.push(txt);
    const cls = el.className || "";
    if (
      /ha-pill-(ok|on|accent|warn|success|active)/.test(cls) ||
      (!cls.includes("ha-pill-muted") && !/^(off|loading|0\/|0\.0\s*w|offline)/i.test(txt))
    ) {
      active = true;
    }
  }
  return { text: parts.join(" · ") || "—", active };
}

function formatMc20Pill(mc) {
  if (!mc) return { label: "MusicCast 20", text: "Off", active: false, modal: "modal-amps", icon: "🔈" };
  if (mc.online === false) return { label: "MusicCast 20", text: "Offline", active: false, modal: "modal-amps", icon: "🔈" };
  if (!mc.power) return { label: "MusicCast 20", text: "Off", active: false, modal: "modal-amps", icon: "🔈" };
  if (mc.linked) {
    const text = mc.mute ? "Linked (Muted)" : "Linked";
    return { label: "MusicCast 20", text, active: true, modal: "modal-amps", icon: "🔗" };
  }
  const np = mc.now_playing || {};
  let rawSrc = (mc.input_text || mc.input || "On").trim();
  if (mc.input === "net_radio" && np.playback === "play" && np.artist) {
    rawSrc = String(np.artist).replace(/\s*\([^)]*\)/g, "").trim() || rawSrc;
  }
  const text = mc.mute ? `${rawSrc} (Muted)` : rawSrc;
  return { label: "MusicCast 20", text, active: true, modal: "modal-amps", icon: "🔈" };
}

function formatZonePill(label, z, subwavePlaying) {
  if (!z) return { label, text: "Off", active: false, modal: "modal-amps", icon: "📻" };
  const p = z.power;
  const isOn = p === true || String(p ?? "").trim().toLowerCase() === "on";
  if (!isOn) return { label, text: "Off", active: false, modal: "modal-amps", icon: "📻" };
  const rawSrc = (z.input === "server" && subwavePlaying)
    ? "SUB/WAVE"
    : (z.input_text || z.input || "On").trim();
  const text = z.mute ? `${rawSrc} (Muted)` : rawSrc;
  return { label, text, active: true, modal: "modal-amps", icon: "📻" };
}

function readNowPlaying() {
  if (latestSpotifyTrack) {
    if (!latestSpotifyTrack.linked || !latestSpotifyTrack.has_track) return null;
    if (latestSpotifyTrack.is_playing) {
      return { label: "Now Playing", text: latestSpotifyTrack.label, active: true, modal: "modal-music", icon: "🎶" };
    }
    return { label: "Now Playing", text: latestSpotifyTrack.label, active: false, modal: "modal-music", icon: "⏸" };
  }
  const meta = document.getElementById("spotify-tile-meta");
  if (meta) {
    const txt = (meta.textContent || "").trim();
    if (!txt || /^(loading|idle|not linked|offline)/i.test(txt)) return null;
    const isPaused = /^paused:/i.test(txt);
    return { label: "Now Playing", text: txt, active: !isPaused, modal: "modal-music", icon: isPaused ? "⏸" : "🎶" };
  }
  return null;
}

function formatNavidromePill(nd, mc) {
  const pb = String(nd?.playback || "").toLowerCase();
  if (!nd || (pb !== "playing" && pb !== "paused")) {
    return { label: "Navidrome", text: "Stopped", active: false, modal: "modal-navidrome", icon: "🎵" };
  }
  const fmt = nd.format || "FLAC";
  const tgt = String(nd.target || "").toLowerCase();
  let targetLabel = "Zone2";
  if (tgt === "mc20") {
    targetLabel = mc && mc.linked ? "MC20|Zone2" : "MC20";
  } else if (tgt === "zone2") {
    targetLabel = mc && mc.linked ? "MC20|Zone2" : "Zone2";
  } else if (tgt === "main") {
    targetLabel = "Main";
  } else if (tgt) {
    targetLabel = tgt.toUpperCase();
  }
  const active = pb === "playing";
  const icon = active ? "🎵" : "⏸";
  const prefix = active ? "" : "Paused · ";
  return {
    label: "Navidrome",
    text: `${prefix}${fmt} - ${targetLabel}`,
    active,
    modal: "modal-navidrome",
    icon,
  };
}

const FAN_TICKER_DEFS = [
  { key: "bar_fan_left",    label: "Bar Fan Left",      hasSpeed: true },
  { key: "bar_fan_right",   label: "Bar Fan Right",     hasSpeed: true },
  { key: "bar_floor_fans",  label: "Bar Pedestal Fans", hasSpeed: false },
  { key: "media_fan_left",  label: "Media Fan Left",    hasSpeed: true },
  { key: "media_fan_right", label: "Media Fan Right",   hasSpeed: true },
];

function isZoneOn(z) {
  if (!z) return false;
  const p = z.power;
  return p === true || String(p ?? "").trim().toLowerCase() === "on";
}

function formatFanPill(def, stateMap) {
  const st = stateMap?.[def.key] || {};
  const isOn = Boolean(st.power);
  if (!isOn) {
    return { label: def.label, text: "Off", active: false, modal: "modal-fans", icon: "🌀" };
  }
  const text = (def.hasSpeed && st.speed) ? `On · Speed ${st.speed}` : "On";
  return { label: def.label, text, active: true, modal: "modal-fans", icon: "🌀" };
}

export function mountStatusBanner(dashboard) {
  const track = document.getElementById("ha-ticker-track");
  if (!track) return;

  let rafId = null;

  function render() {
    rafId = null;
    const entries = [];

    // Standard tile pills
    for (const item of TICKER_ITEMS) {
      const { text, active } = readItem(item);
      entries.push({ label: item.label, text, active, modal: item.modal, icon: item.icon });
    }

    // Individual Fan pills (ceiling fans with speed, pedestal fans On/Off)
    for (const def of FAN_TICKER_DEFS) {
      entries.push(formatFanPill(def, latestBroadlink));
    }

    // Individual Amp pills (Yamaha AVR & Fosi Amp)
    const zones = latestYamaha?.zones || {};
    const yamahaOn = isZoneOn(zones.main) || isZoneOn(zones.zone2);
    entries.push({ label: "Yamaha AVR", text: yamahaOn ? "On" : "Off", active: yamahaOn, modal: "modal-amps", icon: "🔊" });
    const fosiOn = Boolean(latestBroadlink?.fosi_amp?.power);
    const fosiIn = String(latestBroadlink?.fosi_amp?.input || "").toLowerCase();
    const fosiInLabel = fosiIn === "optical" ? "Optical" : (fosiIn === "line" ? "Line" : "");
    const fosiText = fosiOn ? (fosiInLabel ? `On (${fosiInLabel})` : "On") : "Off";
    entries.push({ label: "Fosi Amp", text: fosiText, active: fosiOn, modal: "modal-amps", icon: "🔊" });

    // Always show Main Zone and Zone 2 (even when Off)
    const subwavePlaying = Boolean(latestYamaha?.subwave?.playing);
    entries.push(formatZonePill("Main Zone", zones.main, subwavePlaying));
    entries.push(formatZonePill("Zone 2", zones.zone2, subwavePlaying));
    entries.push(formatMc20Pill(latestMc20));

    // Show Now Playing when a track is active
    const np = readNowPlaying();
    if (np) entries.push(np);

    // Always show Navidrome (Stopped when idle)
    entries.push(formatNavidromePill(latestNavidrome, latestMc20));

    // Always show monitored cameras & Ring devices
    for (const dev of latestNetworkDevices) {
      const icon = dev.kind === "ring" ? "🔔" : "📷";
      const valText = dev.alert ? `⚠️ ${dev.status_text}` : (dev.status_text || "Online");
      entries.push({
        label: dev.name,
        text: valText,
        active: Boolean(dev.online && !dev.alert),
        modal: "",
        icon,
      });
    }

    const chips = entries.map((e) =>
      `<button type="button" class="ha-ticker-item${e.active ? " is-active" : ""}" data-ticker-modal="${e.modal}">
        <span class="ha-ticker-icon" aria-hidden="true">${e.icon}</span>
        <span class="ha-ticker-label">${esc(e.label)}:</span>
        <span class="ha-ticker-val">${esc(e.text)}</span>
      </button>`
    ).join('<span class="ha-ticker-sep" aria-hidden="true">•</span>');

    track.innerHTML = `<div class="ha-ticker-group">${chips}</div><div class="ha-ticker-group" aria-hidden="true">${chips}</div>`;
  }

  function scheduleRender() {
    if (!rafId) rafId = window.requestAnimationFrame(render);
  }

  async function refreshNavidrome() {
    try {
      const res = await apiGet("/api/navidrome/state");
      latestNavidrome = res?.navidrome || res?.state || res?.data || res;
      scheduleRender();
    } catch (err) {
      console.warn("[status_banner] navidrome poll failed:", err);
    }
  }
  refreshNavidrome();
  setInterval(refreshNavidrome, 5000);

  // Click any ticker item to open its corresponding modal
  track.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-ticker-modal]");
    if (!btn) return;
    const modalId = btn.getAttribute("data-ticker-modal");
    if (!modalId) return;
    const trigger = document.querySelector(`[data-modal-open="${modalId}"]`);
    if (trigger) trigger.click();
  });

  // Listen for live Spotify track updates from spotify.js (zero extra polling)
  window.addEventListener("ha:spotify-track", (e) => {
    latestSpotifyTrack = e.detail || null;
    scheduleRender();
  });

  // Subscribe to live Yamaha state via dashboard WebSocket renderer
  if (dashboard?.onRender) {
    dashboard.onRender("yamaha", (data) => {
      latestYamaha = data;
      scheduleRender();
    });
  }

  // Watch all source pills + spotify-summary-badge for live updates
  const observer = new MutationObserver(scheduleRender);
  const watchIds = [
    ...TICKER_ITEMS.flatMap((i) => i.ids),
    "spotify-summary-badge",
  ];
  for (const id of watchIds) {
    const el = document.getElementById(id);
    if (el) {
      observer.observe(el, {
        childList: true,
        characterData: true,
        subtree: true,
        attributes: true,
        attributeFilter: ["class"],
      });
    }
  }

  async function pollNetworkMonitor() {
    try {
      const resp = await fetch("/api/network-monitor/status", { credentials: "same-origin", cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const res = await resp.json();
      if (res && Array.isArray(res.devices)) {
        latestNetworkDevices = res.devices;
        scheduleRender();
      }
    } catch (err) {
      console.warn("[status_banner] network-monitor poll failed:", err);
    }
  }

  render();
  async function pollBroadlinkState() {
    try {
      const resp = await fetch("/api/broadlink/state", { credentials: "same-origin", cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const res = await resp.json();
      if (res && res.assumed_state) {
        latestBroadlink = res.assumed_state;
        scheduleRender();
      }
    } catch (err) {
      console.warn("[status_banner] broadlink poll failed:", err);
    }
  }

  async function pollMc20State() {
    try {
      const resp = await fetch("/api/mc20", { credentials: "same-origin", cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const res = await resp.json();
      if (res && res.mc20) {
        latestMc20 = res.mc20;
        scheduleRender();
      }
    } catch (err) {
      console.warn("[status_banner] mc20 poll failed:", err);
    }
  }

  pollNetworkMonitor();
  pollBroadlinkState();
  pollMc20State();
  window.setInterval(pollNetworkMonitor, 60000);
  window.setInterval(pollBroadlinkState, 15000);
  window.setInterval(pollMc20State, 15000);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      pollMc20State();
      pollBroadlinkState();
    }
  });
  window.addEventListener("online", () => {
    pollMc20State();
    pollBroadlinkState();
  });
  window.setTimeout(scheduleRender, 1500);
}
