import { apiGet, apiPost, showToast } from "./api.js";

let ftvState = null;
let tvState = null;

function formatFirestickApp(raw) {
  if (!raw) return "";
  const low = String(raw).toLowerCase();
  if (low.includes("launcher") || low === "home") return "";
  if (low.includes("ftvambient") || low.includes("ambient")) return "Ambient";
  if (low.includes("kayo")) return "Kayo";
  if (low.includes("youtube")) return "YouTube";
  if (low.includes("netflix")) return "Netflix";
  if (low.includes("disney")) return "Disney+";
  if (low.includes("prime") || low.includes("avod")) return "Prime Video";
  if (low.includes("spotify")) return "Spotify";
  return raw.split(".").pop();
}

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
        const mode = tvState.mode;
        if (mode === "dtv") {
          text = tvState.channel ? `On · DTV Ch ${tvState.channel}` : "On · DTV";
        } else if (mode === "home") {
          text = "On · Home";
        } else if (mode === "firestick") {
          const app = ftvState?.online && ftvState?.awake ? formatFirestickApp(ftvState.app) : "";
          text = app ? `On · Firestick - ${app}` : "On · Firestick";
        } else {
          const app = ftvState?.online && ftvState?.awake ? formatFirestickApp(ftvState.app) : "";
          text = app ? `On · Firestick - ${app}` : "On";
        }
      } else {
        text = "Off";
      }
    } else if (ftvState?.online) {
      isOn = !!ftvState.awake;
      const app = formatFirestickApp(ftvState.app);
      text = ftvState.awake ? (app ? `Firestick - ${app}` : "Firestick") : "Asleep";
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
      const app = formatFirestickApp(ftvState.app);
      fsText = ftvState.awake ? (app ? `Awake · ${app}` : "Awake · Home") : "Asleep";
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
          <button type="button" class="ha-btn ha-btn-ghost" data-tv-source="1">📥 Source</button>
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
          <div style="font-size:0.78rem; opacity:0.75; text-transform:uppercase; letter-spacing:0.04em;">Kayo Sports</div>
          <div style="display:flex; gap:8px; flex-wrap:wrap;">
            <button type="button" class="ha-btn ha-btn-primary" data-ftv-app="kayo">🎯 Launch Kayo Sports</button>
          </div>
        </section>

        <section style="border:1px solid var(--border, rgba(255,255,255,0.12)); border-radius:12px; padding:12px; display:flex; flex-direction:column; gap:10px;">
          <div style="display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap;">
            <div style="font-size:0.78rem; opacity:0.75; text-transform:uppercase; letter-spacing:0.04em;">Ambient Visuals</div>
            <div id="ambient-current-label" style="font-size:0.78rem; opacity:0.75;">Ambient: Default</div>
          </div>
          <div style="display:flex; gap:8px; flex-wrap:wrap;">
            <button type="button" class="ha-btn ha-btn-primary" data-ftv-ambient="1">✨ Launch Ambient</button>
            <button type="button" class="ha-btn ha-btn-ghost" id="ambient-picker-toggle">🔍 Search / Change</button>
          </div>
          <div id="ambient-picker-panel" style="display:none; flex-direction:column; gap:10px; padding-top:8px; border-top:1px solid var(--border, rgba(255,255,255,0.1));">
            <div style="display:flex; gap:6px; flex-wrap:wrap;">
              <input id="ambient-search-input" type="text" placeholder="Search YouTube or paste URL…" style="flex:1; min-width:160px; padding:7px 10px; border-radius:8px; border:1px solid var(--border, rgba(255,255,255,0.18)); background:rgba(0,0,0,0.25); color:inherit; font-size:0.85rem;" />
              <button type="button" class="ha-btn ha-btn-primary" id="ambient-search-btn">Search</button>
              <button type="button" class="ha-btn ha-btn-ghost" id="ambient-search-clear" title="Clear search">Clear</button>
            </div>
            <div id="ambient-quick-chips" style="display:flex; gap:6px; flex-wrap:wrap;">
              <button type="button" class="ha-btn ha-btn-ghost" style="padding:4px 9px; font-size:0.75rem;" data-ambient-chip="4k kaleidoscope visuals">🌀 Kaleidoscope 4K</button>
              <button type="button" class="ha-btn ha-btn-ghost" style="padding:4px 9px; font-size:0.75rem;" data-ambient-chip="4k crackling fireplace ambient">🔥 Fireplace 4K</button>
              <button type="button" class="ha-btn ha-btn-ghost" style="padding:4px 9px; font-size:0.75rem;" data-ambient-chip="4k coral reef aquarium ambient">🌊 Ocean Reef 4K</button>
              <button type="button" class="ha-btn ha-btn-ghost" style="padding:4px 9px; font-size:0.75rem;" data-ambient-chip="4k space nebula ambient visuals">🌌 Space 4K</button>
              <button type="button" class="ha-btn ha-btn-ghost" style="padding:4px 9px; font-size:0.75rem;" data-ambient-chip="4k cyberpunk rain neon city ambient">🌧️ Rain &amp; Neon</button>
              <button type="button" class="ha-btn ha-btn-ghost" style="padding:4px 9px; font-size:0.75rem;" data-ambient-chip="4k abstract liquid visuals ambient">🎨 Liquid Visuals</button>
            </div>
            <div id="ambient-presets-list" style="display:flex; gap:6px; flex-wrap:wrap;"></div>
            <div id="ambient-search-results" style="display:flex; flex-direction:column; gap:8px; max-height:340px; overflow-y:auto;"></div>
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
        <section style="border:1px solid var(--border, rgba(255,255,255,0.12)); border-radius:12px; padding:12px; display:flex; flex-direction:column; gap:10px; align-items:center;">
          <div style="width:100%; font-size:0.78rem; opacity:0.75; text-transform:uppercase; letter-spacing:0.04em;">Kogan TV Volume</div>
          <div style="display:flex; gap:8px; flex-wrap:wrap; justify-content:center;">
            <button type="button" class="ha-btn ha-btn-ghost" data-tv-key="VOLUME_DOWN">🔉 Vol −</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-tv-mute="1">🔇 Mute</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-tv-key="VOLUME_UP">🔊 Vol +</button>
          </div>
        </section>
      </div>
    `;

    const escHtml = (s) => String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

    function renderAmbientConfig(cfg) {
      const lbl = fsBody.querySelector("#ambient-current-label");
      if (lbl) lbl.textContent = cfg?.title ? `Ambient: ${cfg.title}` : "Ambient: Default";
      const box = fsBody.querySelector("#ambient-presets-list");
      if (!box) return;
      const presets = cfg?.presets || [];
      box.innerHTML = presets.map((p) => `
        <span style="display:inline-flex; align-items:center; gap:4px; background:rgba(255,255,255,0.08); border-radius:999px; padding:3px 8px; font-size:0.75rem;">
          <button type="button" data-ambient-play="${escHtml(p.url)}" data-ambient-title="${escHtml(p.title)}" style="background:none; border:none; color:inherit; cursor:pointer; padding:0; max-width:170px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">▶ ${escHtml(p.title)}</button>
          <button type="button" data-ambient-del="${escHtml(p.url)}" style="background:none; border:none; color:inherit; opacity:0.65; cursor:pointer; padding:0 2px;">×</button>
        </span>
      `).join("");
    }

    async function loadAmbientConfig() {
      try {
        const res = await apiGet("/api/firetv/ambient/config");
        if (res?.ok) renderAmbientConfig(res);
      } catch (_) {}
    }

    async function saveAmbient(url, title, savePreset, launchNow) {
      const res = await apiPost("/api/firetv/ambient/config", { url, title, save_preset: savePreset });
      if (res?.ok) {
        renderAmbientConfig(res);
        showToast(launchNow ? `Launching: ${title}` : `Saved ambient: ${title}`);
        if (launchNow) await sendAction("/api/firetv/ambient", { url }, `Launching ${title}…`);
      }
    }

    async function runAmbientSearch() {
      const inp = fsBody.querySelector("#ambient-search-input");
      const out = fsBody.querySelector("#ambient-search-results");
      const btn = fsBody.querySelector("#ambient-search-btn");
      if (!inp || !out) return;
      const q = inp.value.trim();
      if (!q) return;
      if (/^https?:\/\//i.test(q)) {
        await saveAmbient(q, q, true, true);
        inp.value = "";
        return;
      }
      if (btn) {
        btn.disabled = true;
        btn.textContent = "Searching…";
      }
      out.innerHTML = `<div style="font-size:0.8rem; opacity:0.75; padding:4px 2px;">Searching YouTube for “${escHtml(q)}”…</div>`;
      try {
        const res = await apiGet(`/api/firetv/ambient/search?q=${encodeURIComponent(q)}`);
        const items = res?.results || [];
        if (!items.length) {
          out.innerHTML = `<div style="font-size:0.8rem; opacity:0.75; padding:4px 2px;">No YouTube results found for “${escHtml(q)}”.</div>`;
          return;
        }
        out.innerHTML = items.map((it) => `
          <div style="display:flex; align-items:center; gap:10px; padding:7px; border-radius:10px; background:rgba(255,255,255,0.04); border:1px solid rgba(255,255,255,0.08);">
            <div style="position:relative; flex-shrink:0; width:96px; height:54px; border-radius:6px; overflow:hidden; background:rgba(0,0,0,0.4);">
              <img src="${escHtml(it.thumbnail)}" alt="" loading="lazy" style="width:100%; height:100%; object-fit:cover; display:block;" />
              ${it.duration ? `<span style="position:absolute; right:4px; bottom:4px; background:rgba(0,0,0,0.82); color:#fff; font-size:0.65rem; font-weight:600; padding:1px 4px; border-radius:4px; line-height:1.2;">${escHtml(it.duration)}</span>` : ""}
            </div>
            <div style="flex:1; min-width:0; display:flex; flex-direction:column; gap:3px;">
              <div style="font-size:0.82rem; font-weight:600; line-height:1.25; display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden;" title="${escHtml(it.title)}">${escHtml(it.title)}</div>
              <div style="font-size:0.72rem; opacity:0.7; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${escHtml(it.channel || "YouTube")}</div>
            </div>
            <div style="display:flex; flex-direction:column; gap:4px; flex-shrink:0;">
              <button type="button" class="ha-btn ha-btn-primary" style="padding:4px 10px; font-size:0.75rem;" data-ambient-play="${escHtml(it.url)}" data-ambient-title="${escHtml(it.title)}">▶ Play</button>
              <button type="button" class="ha-btn ha-btn-ghost" style="padding:4px 10px; font-size:0.75rem;" data-ambient-set="${escHtml(it.url)}" data-ambient-title="${escHtml(it.title)}">Set</button>
            </div>
          </div>
        `).join("");
      } catch (_) {
        out.innerHTML = `<div style="font-size:0.8rem; color:#f87171; padding:4px 2px;">Search failed.</div>`;
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = "Search";
        }
      }
    }

    fsBody.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && e.target.id === "ambient-search-input") {
        e.preventDefault();
        runAmbientSearch();
      }
    });
    loadAmbientConfig();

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
      if (e.target.closest("#ambient-picker-toggle")) {
        const panel = fsBody.querySelector("#ambient-picker-panel");
        if (panel) {
          const open = panel.style.display === "none";
          panel.style.display = open ? "flex" : "none";
          if (open) loadAmbientConfig();
        }
        return;
      }
      if (e.target.closest("#ambient-search-btn")) {
        await runAmbientSearch();
        return;
      }
      if (e.target.closest("#ambient-search-clear")) {
        const inp = fsBody.querySelector("#ambient-search-input");
        const out = fsBody.querySelector("#ambient-search-results");
        if (inp) {
          inp.value = "";
          inp.focus();
        }
        if (out) out.innerHTML = "";
        return;
      }
      const chip = e.target.closest("[data-ambient-chip]");
      if (chip) {
        const inp = fsBody.querySelector("#ambient-search-input");
        if (inp) inp.value = chip.getAttribute("data-ambient-chip") || "";
        await runAmbientSearch();
        return;
      }
      const playRes = e.target.closest("[data-ambient-play]");
      if (playRes) {
        const url = playRes.getAttribute("data-ambient-play");
        const title = playRes.getAttribute("data-ambient-title") || url;
        await saveAmbient(url, title, true, true);
        return;
      }
      const setRes = e.target.closest("[data-ambient-set]");
      if (setRes) {
        const url = setRes.getAttribute("data-ambient-set");
        const title = setRes.getAttribute("data-ambient-title") || url;
        await saveAmbient(url, title, true, false);
        return;
      }
      const delPreset = e.target.closest("[data-ambient-del]");
      if (delPreset) {
        const url = delPreset.getAttribute("data-ambient-del");
        const res = await apiPost("/api/firetv/ambient/config", { remove_preset_url: url });
        if (res?.ok) renderAmbientConfig(res);
        return;
      }
      const keyBtn = e.target.closest("[data-ftv-key]");
      if (keyBtn) {
        const key = keyBtn.getAttribute("data-ftv-key");
        await sendAction("/api/firetv/key", { key });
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
      if (mode === "firestick") {
        switchModal("modal-firetv", "modal-firestick");
        sendAction("/api/firetv/wake", {}, "Waking Firestick…").catch(() => {});
        return;
      }
      const labels = {
        home: "Turning Bar TV On (Home Screen)…",
        dtv: "Switching Bar TV to DTV…",
      };
      await sendAction("/api/bartv/input", { mode }, labels[mode] || "Switching Bar TV…");
      if (mode === "dtv") {
        switchModal("modal-firetv", "modal-bartv-dtv");
        window.dispatchEvent(new CustomEvent("ha:open-dtv"));
      }
      return;
    }
    const tvPwr = e.target.closest("[data-tv-power]");
    if (tvPwr) {
      const on = tvPwr.getAttribute("data-tv-power") === "true";
      await sendAction("/api/bartv/power", { on, switch_firestick: on }, on ? "Turning Bar TV On…" : "Turning Bar TV Off…");
      return;
    }
    if (e.target.closest("[data-tv-source]")) {
      await sendAction("/api/bartv/source", {}, "Opened TV Source menu");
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

  window.addEventListener("ha:bartv-updated", (ev) => {
    if (ev.detail) {
      tvState = { ...(tvState || {}), ...ev.detail };
      updateBadges();
    }
  });

  fetchStatus();
}
