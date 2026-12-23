import { apiGet, apiPost, showToast } from "./api.js";

let ftvState = null;
let tvState = null;

function updateBadges() {
  const tile = document.getElementById("tile-firetv-status");
  const badge = document.getElementById("firetv-summary-badge");
  const fsBadge = document.getElementById("firestick-summary-badge");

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

  for (const el of [tile, badge]) {
    if (el) {
      el.textContent = text;
      el.className = `ha-pill ${isOn ? "ha-pill-on" : "ha-pill-muted"}`;
    }
  }

  if (fsBadge) {
    let fsText = "Offline";
    let fsOn = false;
    if (ftvState?.online) {
      fsOn = !!ftvState.awake;
      fsText = ftvState.awake ? `Awake · ${ftvState.app || "Home"}` : "Asleep";
    }
    fsBadge.textContent = fsText;
    fsBadge.className = `ha-pill ${fsOn ? "ha-pill-on" : "ha-pill-muted"}`;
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

function switchModal(fromId, toId) {
  const cur = document.getElementById(fromId);
  const nxt = document.getElementById(toId);
  if (cur) cur.hidden = true;
  if (nxt) nxt.hidden = false;
}

export function mountFireTV() {
  const body = document.getElementById("firetv-body");
  const fsBody = document.getElementById("firestick-body");
  if (!body) return;

  body.innerHTML = `
    <div style="display:flex; flex-direction:column; gap:14px;">
      <section style="border:1px solid var(--border, rgba(255,255,255,0.12)); border-radius:12px; padding:12px; display:flex; flex-direction:column; gap:10px;">
        <div style="font-size:0.78rem; opacity:0.75; text-transform:uppercase; letter-spacing:0.04em;">Kogan Bar TV</div>
        <div style="display:flex; gap:8px; flex-wrap:wrap;">
          <button type="button" class="ha-btn ha-btn-primary" data-tv-input="home">⏻ On</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-tv-input="firestick">📺 Firestick</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-tv-input="dtv">📡 DTV</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-tv-power="false">⏾ Off</button>
        </div>
      </section>

      <section style="border:1px solid var(--border, rgba(255,255,255,0.12)); border-radius:12px; padding:12px; display:flex; flex-direction:column; gap:10px; align-items:center;">
        <div style="width:100%; font-size:0.78rem; opacity:0.75; text-transform:uppercase; letter-spacing:0.04em;">Kogan Remote</div>
        <div style="display:grid; grid-template-columns:repeat(3, 72px); gap:8px; justify-content:center;">
          <div></div>
          <button type="button" class="ha-btn ha-btn-ghost" data-tv-key="DPAD_UP" aria-label="Up">▲</button>
          <div></div>
          <button type="button" class="ha-btn ha-btn-ghost" data-tv-key="DPAD_LEFT" aria-label="Left">◀</button>
          <button type="button" class="ha-btn ha-btn-primary" data-tv-key="DPAD_CENTER">OK</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-tv-key="DPAD_RIGHT" aria-label="Right">▶</button>
          <div></div>
          <button type="button" class="ha-btn ha-btn-ghost" data-tv-key="DPAD_DOWN" aria-label="Down">▼</button>
          <div></div>
        </div>
        <div style="display:flex; gap:8px; flex-wrap:wrap; justify-content:center; margin-top:4px;">
          <button type="button" class="ha-btn ha-btn-ghost" data-tv-key="BACK">↩ Back</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-tv-key="HOME">⌂ Home</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-tv-key="VOLUME_DOWN">🔉 Vol −</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-tv-mute="1">🔇 Mute</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-tv-key="VOLUME_UP">🔊 Vol +</button>
        </div>
      </section>
    </div>
  `;

  if (fsBody) {
    fsBody.innerHTML = `
      <div style="display:flex; flex-direction:column; gap:14px;">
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

    fsBody.addEventListener("click", async (e) => {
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
  }

  document.getElementById("btn-refresh-firetv")?.addEventListener("click", () => fetchStatus());
  document.getElementById("btn-refresh-firestick")?.addEventListener("click", () => fetchStatus());

  document.addEventListener("click", (e) => {
    if (e.target.closest('[data-modal-open="modal-firetv"], [data-modal-switch="modal-firetv"], [data-modal-switch="modal-firestick"]')) {
      fetchStatus();
    }
  });

  body.addEventListener("click", async (e) => {
    const tvIn = e.target.closest("[data-tv-input]");
    if (tvIn) {
      const mode = tvIn.getAttribute("data-tv-input");
      const labels = {
        home: "Turning Bar TV On (Home Screen)…",
        firestick: "Switching Bar TV to Firestick…",
        dtv: "Switching Bar TV to DTV…",
      };
      await sendAction("/api/bartv/input", { mode }, labels[mode] || "Switching Bar TV…");
      if (mode === "dtv") {
        switchModal("modal-firetv", "modal-bartv-dtv");
        window.dispatchEvent(new CustomEvent("ha:open-dtv"));
      } else if (mode === "firestick") {
        switchModal("modal-firetv", "modal-firestick");
      }
      return;
    }
    const tvPwr = e.target.closest("[data-tv-power]");
    if (tvPwr) {
      const on = tvPwr.getAttribute("data-tv-power") === "true";
      await sendAction("/api/bartv/power", { on, switch_firestick: on }, on ? "Turning Bar TV On…" : "Turning Bar TV Off…");
      return;
    }
    if (e.target.closest("[data-tv-mute]")) {
      await sendAction("/api/bartv/mute", {}, "Toggled Bar TV Mute");
      return;
    }
    const tvKey = e.target.closest("[data-tv-key]");
    if (tvKey) {
      const key = tvKey.getAttribute("data-tv-key");
      await sendAction("/api/bartv/dtv/key", { key });
    }
  });

  fetchStatus();
}
