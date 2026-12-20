import { apiGet, apiPost, showToast } from "./api.js";

let ftvState = null;
let tvState = null;

function updateBadges() {
  const tile = document.getElementById("tile-firetv-status");
  const badge = document.getElementById("firetv-summary-badge");

  let text = "Loading…";
  let isOn = false;
  if (tvState || ftvState) {
    if (tvState?.online) {
      if (tvState.is_on) {
        isOn = true;
        const app = ftvState?.online && ftvState?.awake ? (ftvState.app || "Firestick") : "TV On";
        text = `On · ${app}`;
      } else {
        text = "Off";
      }
    } else if (ftvState?.online) {
      isOn = !!ftvState.awake;
      text = ftvState.awake ? `On · ${ftvState.app || "Home"}` : "Asleep";
    } else {
      text = "Offline";
    }
  }

  if (tile) {
    tile.textContent = text;
    tile.className = `ha-pill ${isOn ? "ha-pill-on" : "ha-pill-muted"}`;
  }
  if (badge) {
    badge.textContent = text;
    badge.className = `ha-pill ${isOn ? "ha-pill-on" : "ha-pill-muted"}`;
  }
}

async function fetchStatus() {
  try {
    const [tvRes, fsRes] = await Promise.allSettled([
      apiGet("/api/bartv/status"),
      apiGet("/api/firetv/status"),
    ]);
    if (tvRes.status === "fulfilled" && tvRes.value?.ok) tvState = tvRes.value.bartv;
    if (fsRes.status === "fulfilled" && fsRes.value?.ok) ftvState = fsRes.value.firetv;
    updateBadges();
  } catch (err) {
    console.warn("Bar TV/FireTV status failed:", err);
  }
}

async function sendAction(path, payload = {}, toastMsg = null) {
  try {
    const res = await apiPost(path, payload);
    if (res?.bartv) tvState = res.bartv;
    if (res?.firetv) ftvState = res.firetv;
    updateBadges();
    if (toastMsg) showToast(toastMsg, "ok");
  } catch (err) {
    showToast(err?.message || "Bar TV / Firestick command failed", "error");
  }
}

export function mountFireTV() {
  const body = document.getElementById("firetv-body");
  if (!body) return;

  body.innerHTML = `
    <div style="display:flex; flex-direction:column; gap:14px;">
      <section style="border:1px solid var(--border, rgba(255,255,255,0.12)); border-radius:12px; padding:12px; display:flex; flex-direction:column; gap:10px;">
        <div style="font-size:0.78rem; opacity:0.75; text-transform:uppercase; letter-spacing:0.04em;">Kogan Bar TV</div>
        <div style="display:flex; gap:8px; flex-wrap:wrap;">
          <button type="button" class="ha-btn ha-btn-primary" data-tv-power="true">⏻ TV On + Firestick</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-tv-power="false">⏾ TV Off</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-tv-mute="1">🔇 Mute</button>
        </div>
      </section>

      <section style="border:1px solid var(--border, rgba(255,255,255,0.12)); border-radius:12px; padding:12px; display:flex; flex-direction:column; gap:10px;">
        <div style="font-size:0.78rem; opacity:0.75; text-transform:uppercase; letter-spacing:0.04em;">Firestick 4K Max — Quick Apps</div>
        <div style="display:flex; gap:8px; flex-wrap:wrap;">
          <button type="button" class="ha-btn ha-btn-primary" data-ftv-app="kayo">🎯 Kayo Sports</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-ftv-app="smarttube">▶ SmartTube</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-ftv-ambient="1">✨ Ambient Visuals</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-ftv-key="home">📺 Switch to Firestick</button>
        </div>
      </section>

      <section style="border:1px solid var(--border, rgba(255,255,255,0.12)); border-radius:12px; padding:12px; display:flex; flex-direction:column; gap:10px; align-items:center;">
        <div style="width:100%; font-size:0.78rem; opacity:0.75; text-transform:uppercase; letter-spacing:0.04em;">Firestick Remote</div>
        <div style="display:grid; grid-template-columns:repeat(3, 72px); gap:8px; justify-content:center;">
          <div></div>
          <button type="button" class="ha-btn ha-btn-ghost" data-ftv-key="up" aria-label="Up">▲</button>
          <div></div>
          <button type="button" class="ha-btn ha-btn-ghost" data-ftv-key="left" aria-label="Left">◀</button>
          <button type="button" class="ha-btn ha-btn-primary" data-ftv-key="select">OK</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-ftv-key="right" aria-label="Right">▶</button>
          <div></div>
          <button type="button" class="ha-btn ha-btn-ghost" data-ftv-key="down" aria-label="Down">▼</button>
          <div></div>
        </div>
        <div style="display:flex; gap:8px; flex-wrap:wrap; justify-content:center; margin-top:4px;">
          <button type="button" class="ha-btn ha-btn-ghost" data-ftv-key="back">↩ Back</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-ftv-key="home">⌂ Home</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-ftv-key="play_pause">⏯ Play/Pause</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-ftv-key="menu">☰ Menu</button>
        </div>
      </section>
    </div>
  `;

  const refreshBtn = document.getElementById("btn-refresh-firetv");
  if (refreshBtn) refreshBtn.addEventListener("click", () => fetchStatus());

  document.addEventListener("click", (e) => {
    if (e.target.closest('[data-modal-open="modal-firetv"]')) fetchStatus();
  });

  body.addEventListener("click", async (e) => {
    const tvPwr = e.target.closest("[data-tv-power]");
    if (tvPwr) {
      const on = tvPwr.getAttribute("data-tv-power") === "true";
      await sendAction("/api/bartv/power", { on, switch_firestick: on }, on ? "Turning Bar TV On & switching to Firestick…" : "Turning Bar TV Off…");
      return;
    }
    if (e.target.closest("[data-tv-mute]")) {
      await sendAction("/api/bartv/mute", {}, "Toggled Bar TV Mute");
      return;
    }
    const appBtn = e.target.closest("[data-ftv-app]");
    if (appBtn) {
      const app = appBtn.getAttribute("data-ftv-app");
      await sendAction("/api/firetv/launch", { app }, `Launching ${app === "kayo" ? "Kayo Sports" : "SmartTube"}…`);
      return;
    }
    if (e.target.closest("[data-ftv-ambient]")) {
      await sendAction("/api/firetv/ambient", {}, "Launching 4K Ambient Visuals…");
      return;
    }
    const keyBtn = e.target.closest("[data-ftv-key]");
    if (keyBtn) {
      const key = keyBtn.getAttribute("data-ftv-key");
      await sendAction("/api/firetv/key", { key });
    }
  });

  fetchStatus();
}
