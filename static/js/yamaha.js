import { apiGet, apiPost, debounce, showToast } from "./api.js?v=1";

let lastState = null;
let spotifyState = null;
let selectedSubwaveZone = "both";
let selectedSpotifyZone = "zone2";
let pendingApply = null;
let lastSpotifyFetchAt = 0;

function formatZoneSource(z, subwavePlaying) {
  const src = (z?.input === "server" && subwavePlaying)
    ? "SUB/WAVE"
    : (z?.input_text || z?.input || "On").trim();
  return z?.mute ? `${src} (Muted)` : src;
}

function updateSummaryBadge(slice) {
  const badge = document.getElementById("yamaha-summary-badge");
  if (!badge || !slice) return;

  badge.className = "ha-pill";
  if (!slice.online) {
    badge.textContent = "Offline";
    badge.classList.add("ha-pill-offline");
    return;
  }

  const main = slice.zones?.main || {};
  const z2 = slice.zones?.zone2 || {};
  const parts = [];
  if (main.on) parts.push(`Main: ${formatZoneSource(main, slice.subwave_playing)}`);
  if (z2.on) parts.push(`Z2: ${formatZoneSource(z2, slice.subwave_playing)}`);

  if (!parts.length) {
    badge.textContent = "Standby";
    badge.classList.add("ha-pill-muted");
  } else {
    badge.textContent = parts.join(" · ");
    badge.classList.add(slice.subwave_playing ? "ha-pill-ok" : "ha-pill-accent");
  }
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderZoneCard(zoneKey, label, z) {
  const on = Boolean(z?.on);
  const mute = Boolean(z?.mute);
  const vol = Number(z?.volume_display ?? 0);
  const maxVol = Number((z?.max_volume ?? 161) / 2);
  const input = z?.input_text || z?.input || "—";

  return `
    <section class="ym-zone-card" data-zone="${zoneKey}" style="border:1px solid var(--border, rgba(255,255,255,0.12)); border-radius:12px; padding:12px; display:flex; flex-direction:column; gap:10px;">
      <div style="display:flex; align-items:center; justify-content:space-between; gap:8px;">
        <div>
          <strong style="font-size:1rem;">${label}</strong>
          <span class="ha-pill ${on ? "ha-pill-ok" : "ha-pill-muted"}" style="margin-left:6px;">${on ? escapeHtml(input) : "Standby"}</span>
        </div>
        <div style="display:flex; gap:6px;">
          <button type="button" class="ha-btn ${mute ? "ha-btn-warn" : "ha-btn-ghost"}" data-ym-action="mute" data-zone="${zoneKey}" data-val="${mute ? "0" : "1"}">${mute ? "Unmute" : "Mute"}</button>
          <button type="button" class="ha-btn ${on ? "ha-btn-primary" : "ha-btn-ghost"}" data-ym-action="power" data-zone="${zoneKey}" data-val="${on ? "0" : "1"}">${on ? "On" : "Off"}</button>
        </div>
      </div>

      ${zoneKey === "main" ? `
      <div style="display:flex; align-items:center; gap:8px;">
        <button type="button" class="ha-btn ha-btn-ghost" data-ym-action="vol-step" data-zone="${zoneKey}" data-delta="-2.5">−2.5</button>
        <input type="range" min="0" max="${maxVol}" step="0.5" value="${vol}" data-ym-slider="${zoneKey}" style="flex:1; accent-color:var(--accent, #38bdf8);" />
        <span data-ym-vol-label="${zoneKey}" style="min-width:44px; text-align:right; font-variant-numeric:tabular-nums; font-weight:600;">${vol.toFixed(1)}</span>
        <button type="button" class="ha-btn ha-btn-ghost" data-ym-action="vol-step" data-zone="${zoneKey}" data-delta="2.5">+2.5</button>
      </div>
      ` : `<div style="font-size:0.85rem; opacity:0.75;">Line-out to Bar Amp (volume controlled at bar amp)</div>`}

      <div style="display:flex; flex-wrap:wrap; gap:6px; align-items:center; justify-content:space-between;">
        ${zoneKey === "main" ? `
        <div style="display:flex; gap:6px;">
          <button type="button" class="ha-btn ha-btn-ghost" data-ym-action="vol-set" data-zone="${zoneKey}" data-level="35">35</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-ym-action="vol-set" data-zone="${zoneKey}" data-level="50">50</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-ym-action="vol-set" data-zone="${zoneKey}" data-level="65">65</button>
        </div>` : `<div></div>`}
        <div style="display:flex; gap:6px;">
          <button type="button" class="ha-btn ${z?.input === "server" ? "ha-btn-primary" : "ha-btn-ghost"}" data-ym-action="input" data-zone="${zoneKey}" data-input="server">SERVER</button>
          <button type="button" class="ha-btn ${z?.input === "spotify" ? "ha-btn-primary" : "ha-btn-ghost"}" data-ym-action="input" data-zone="${zoneKey}" data-input="spotify">Spotify</button>
          <button type="button" class="ha-btn ${z?.input === "hdmi5" ? "ha-btn-primary" : "ha-btn-ghost"}" data-ym-action="input" data-zone="${zoneKey}" data-input="hdmi5">FireStick</button>
        </div>
      </div>
    </section>
  `;
}

function renderSpotifySection() {
  const linked = spotifyState?.spotify?.linked ?? true;
  const pb = spotifyState?.playback;
  const track = pb?.track;
  const spText = !linked
    ? "Not linked — tap Connect to authorize Spotify"
    : track?.name
      ? `${escapeHtml(track.artist || "")}${track.artist ? " — " : ""}${escapeHtml(track.name)}`
      : "Spotify Connect (Media Room)";

  return `
    <section style="border:1px solid var(--border, rgba(255,255,255,0.12)); border-radius:12px; padding:12px; display:flex; flex-direction:column; gap:10px;">
      <div style="display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap;">
        <div style="min-width:0; flex:1;">
          <div style="font-size:0.78rem; opacity:0.75; text-transform:uppercase; letter-spacing:0.04em;">Spotify</div>
          <div style="font-weight:600; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${spText}</div>
        </div>
        <div style="display:flex; gap:6px; align-items:center; flex-wrap:wrap;">
          ${linked ? `
          <select id="ym-spotify-zone" class="ha-btn ha-btn-ghost" aria-label="Spotify target zone">
            <option value="zone2" ${selectedSpotifyZone === "zone2" ? "selected" : ""}>Zone 2</option>
            <option value="main" ${selectedSpotifyZone === "main" ? "selected" : ""}>Main Zone</option>
            <option value="both" ${selectedSpotifyZone === "both" ? "selected" : ""}>Both Zones</option>
          </select>
          <button type="button" class="ha-btn ha-btn-primary" data-ym-action="spotify-liked">♥ Liked Songs</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-ym-action="open-jukebox">🎵 Jukebox</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-ym-action="spotify-ctl" data-sp-cmd="previous" aria-label="Previous">⏮</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-ym-action="spotify-ctl" data-sp-cmd="${pb?.is_playing ? "pause" : "play"}" aria-label="${pb?.is_playing ? "Pause" : "Play"}">${pb?.is_playing ? "⏸" : "▶"}</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-ym-action="spotify-ctl" data-sp-cmd="next" aria-label="Next">⏭</button>
          ` : `
          <a href="/api/spotify/login" class="ha-btn ha-btn-primary">Connect Spotify</a>
          `}
        </div>
      </div>
    </section>
  `;
}

function isYamahaOnSpotify(slice) {
  const m = slice?.zones?.main;
  const z2 = slice?.zones?.zone2;
  return Boolean((m?.on && m?.input === "spotify") || (z2?.on && z2?.input === "spotify"));
}

function render(slice) {
  lastState = slice;
  updateSummaryBadge(slice);
  const body = document.getElementById("yamaha-body");
  if (!body) return;

  if (
    !document.hidden &&
    body.offsetParent !== null &&
    isYamahaOnSpotify(slice) &&
    (Date.now() - lastSpotifyFetchAt > 15000)
  ) {
    window.setTimeout(fetchSpotifyStatus, 1200);
  }

  if (!slice || !slice.online) {
    body.innerHTML = `<div class="ha-pill ha-pill-offline">Yamaha RX-V6A offline${slice?.last_error ? `: ${escapeHtml(slice.last_error)}` : ""}</div>`;
    return;
  }

  const np = slice.now_playing || {};
  const trackText = np.title
    ? `${escapeHtml(np.artist || "SUB/WAVE")} — ${escapeHtml(np.title)}${np.show ? ` (${escapeHtml(np.show)})` : ""}`
    : "The Furry Groove (SUB/WAVE)";

  body.innerHTML = `
    <div style="display:flex; flex-direction:column; gap:12px;">
      <section style="border:1px solid var(--border, rgba(255,255,255,0.12)); border-radius:12px; padding:12px; display:flex; flex-direction:column; gap:10px;">
        <div style="display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap;">
          <div style="min-width:0; flex:1;">
            <div style="font-size:0.78rem; opacity:0.75; text-transform:uppercase; letter-spacing:0.04em;">SUB/WAVE Radio</div>
            <div style="font-weight:600; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${trackText}</div>
          </div>
          <div style="display:flex; gap:6px; align-items:center;">
            <select id="ym-subwave-zone" class="ha-btn ha-btn-ghost" aria-label="Target zone">
              <option value="both" ${selectedSubwaveZone === "both" ? "selected" : ""}>Both Zones</option>
              <option value="main" ${selectedSubwaveZone === "main" ? "selected" : ""}>Main Zone</option>
              <option value="zone2" ${selectedSubwaveZone === "zone2" ? "selected" : ""}>Zone 2</option>
            </select>
            <button type="button" class="ha-btn ha-btn-primary" data-ym-action="subwave-play">▶ Play</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-ym-action="subwave-stop">■ Stop</button>
          </div>
        </div>
      </section>

      ${renderSpotifySection()}

      <section style="border:1px solid var(--border, rgba(255,255,255,0.12)); border-radius:12px; padding:12px; display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap;">
        <div style="display:flex; align-items:center; gap:8px;">
          <span style="font-size:0.78rem; opacity:0.75; text-transform:uppercase; letter-spacing:0.04em;">Party Mode</span>
          <button type="button"
                  class="ha-btn ${slice.party_mode ? "ha-btn-primary" : "ha-btn-ghost"}"
                  data-ym-action="party-mode"
                  data-enable="${slice.party_mode ? "false" : "true"}">
            ${slice.party_mode ? "🎉 On (Mirrored)" : "Off"}
          </button>
        </div>
        <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
          <span style="font-size:0.78rem; opacity:0.75; text-transform:uppercase; letter-spacing:0.04em;">Dialogue Boost</span>
          ${[0, 1, 2, 3].map((lvl) => {
            const active = Number(slice.zones?.main?.dialogue_level ?? 0) === lvl;
            return `<button type="button" class="ha-btn ${active ? "ha-btn-primary" : "ha-btn-ghost"}" data-ym-action="dialogue-level" data-level="${lvl}">${lvl === 0 ? "0" : `+${lvl}`}</button>`;
          }).join("")}
        </div>
      </section>

      <div style="display:grid; grid-template-columns:repeat(auto-fit, minmax(260px, 1fr)); gap:12px;">
        ${renderZoneCard("main", "Main Zone", slice.zones?.main)}
        ${renderZoneCard("zone2", "Zone 2", slice.zones?.zone2)}
        <div id="ym-fosi-strip" style="margin-top:12px; padding:10px 12px; border-radius:10px; background:rgba(255,255,255,0.04); border:1px solid rgba(255,255,255,0.08); display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px;">
          <div style="display:flex; align-items:center; gap:8px;">
            <span style="font-size:0.85rem; font-weight:600;">🔊 Fosi Bar Amp</span>
            <span id="ym-fosi-pill" class="ha-pill ha-pill-muted">…</span>
          </div>
          <div style="display:flex; flex-wrap:wrap; gap:6px;">
            <button type="button" class="ha-btn ha-btn-ghost" data-ym-fosi="power">⏻ Power</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-ym-fosi="volume_down">Vol −</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-ym-fosi="volume_up">Vol +</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-ym-fosi="resync" title="Flip assumed ON/OFF state without sending IR">↻ Resync</button>
          </div>
        </div>
      </div>
    </div>
  `;
}

async function fetchSpotifyStatus() {
  lastSpotifyFetchAt = Date.now();
  try {
    const res = await apiGet("/api/spotify/status");
    if (res?.ok) {
      spotifyState = res;
      if (lastState) render(lastState);
    }
  } catch (err) {
    console.warn("Spotify status fetch failed:", err);
  }
}

async function sendYamaha(path, payload = {}) {
  try {
    const res = await apiPost(path, payload);
    if (res?.yamaha) {
      if (pendingApply) pendingApply(res);
      else render(res.yamaha);
    }
    return res;
  } catch (err) {
    showToast(err?.message || "Yamaha command failed", "error");
    return null;
  }
}

const debouncedVolume = debounce((zone, level) => {
  sendYamaha("/api/yamaha/volume", { zone, level: Number(level) });
}, 180);

export function mountYamaha(dashboard) {
  pendingApply = dashboard?.applyPartialFromResponse || null;

  if (dashboard?.onRender) {
    dashboard.onRender("yamaha", render);
  }

  const refreshBtn = document.getElementById("btn-refresh-yamaha");
  if (refreshBtn) {
    refreshBtn.addEventListener("click", () => {
      sendYamaha("/api/yamaha/refresh", {});
      fetchSpotifyStatus();
    });
  }

  // Refresh Spotify status whenever the Yamaha tile opens the modal
  document.addEventListener("click", (e) => {
    if (e.target.closest('[data-modal-open="modal-yamaha"]')) {
      fetchSpotifyStatus();
    }
  });

  const body = document.getElementById("yamaha-body");
  if (body) {
    body.addEventListener("change", (e) => {
      if (e.target?.id === "ym-subwave-zone") {
        selectedSubwaveZone = e.target.value;
      } else if (e.target?.id === "ym-spotify-zone") {
        selectedSpotifyZone = e.target.value;
      }
    });

    body.addEventListener("input", (e) => {
      const slider = e.target.closest("[data-ym-slider]");
      if (!slider) return;
      const zone = slider.getAttribute("data-ym-slider");
      const val = Number(slider.value);
      const lbl = body.querySelector(`[data-ym-vol-label="${zone}"]`);
      if (lbl) lbl.textContent = val.toFixed(1);
      debouncedVolume(zone, val);
    });

    body.addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-ym-action]");
      if (btn) {
        const ymAct = btn.getAttribute("data-ym-action");
        if (ymAct === "party-mode") {
          const enable = btn.getAttribute("data-enable") === "true";
          await sendYamaha("/api/yamaha/party-mode", { enable });
          return;
        }
        if (ymAct === "dialogue-level") {
          const level = Number(btn.getAttribute("data-level"));
          await sendYamaha("/api/yamaha/dialogue-level", { level });
          return;
        }
      }
      if (!btn) return;
      const action = btn.getAttribute("data-ym-action");
      const zone = btn.getAttribute("data-zone") || "main";

      if (action === "power") {
        sendYamaha("/api/yamaha/power", { zone, on: btn.getAttribute("data-val") === "1" });
      } else if (action === "mute") {
        sendYamaha("/api/yamaha/mute", { zone, muted: btn.getAttribute("data-val") === "1" });
      } else if (action === "vol-step") {
        sendYamaha("/api/yamaha/volume", { zone, delta: Number(btn.getAttribute("data-delta")) });
      } else if (action === "vol-set") {
        sendYamaha("/api/yamaha/volume", { zone, level: Number(btn.getAttribute("data-level")) });
      } else if (action === "input") {
        sendYamaha("/api/yamaha/input", { zone, input: btn.getAttribute("data-input") });
      } else if (action === "subwave-play") {
        sendYamaha("/api/yamaha/subwave/play", { zone: selectedSubwaveZone });
      } else if (action === "subwave-stop") {
        sendYamaha("/api/yamaha/subwave/stop", {});
      } else if (action === "spotify-liked") {
        showToast(`Starting Liked Songs on ${selectedSpotifyZone}...`, "info");
        await sendYamaha("/api/spotify/play-liked", { zone: selectedSpotifyZone, shuffle: true });
        window.setTimeout(fetchSpotifyStatus, 1200);
      } else if (action === "open-jukebox") {
        window.openSpotifyJukebox?.();
      } else if (action === "spotify-ctl") {
        const cmd = btn.getAttribute("data-sp-cmd");
        await sendYamaha("/api/spotify/playback", { action: cmd, zone: selectedSpotifyZone });
        window.setTimeout(fetchSpotifyStatus, 800);
      }
    });
  }

  window.setInterval(() => {
    if (document.hidden) return;
    const el = document.getElementById("yamaha-body");
    if (el && el.offsetParent !== null && isYamahaOnSpotify(lastState)) {
      fetchSpotifyStatus();
    }
  }, 15000);

  fetchSpotifyStatus();
  if (lastState) render(lastState);
}


// --- Fosi Audio Bar Amp strip inside Yamaha RX-V6A modal ---
let _ymFosiPower = null;

async function refreshYmFosiState() {
  const pill = document.getElementById("ym-fosi-pill");
  if (!pill) return;
  try {
    const res = await fetch("/api/broadlink/status");
    const data = await res.json();
    _ymFosiPower = Boolean(data?.broadlink?.assumed_state?.fosi_amp?.power);
    pill.textContent = _ymFosiPower ? "Assumed: ON" : "Assumed: OFF";
    pill.className = _ymFosiPower ? "ha-pill" : "ha-pill ha-pill-muted";
  } catch {
    pill.textContent = "Offline";
  }
}

document.addEventListener("click", async (ev) => {
  const openBtn = ev.target.closest('[data-modal-open="modal-yamaha"]');
  if (openBtn) {
    setTimeout(refreshYmFosiState, 150);
    return;
  }
  const btn = ev.target.closest("button[data-ym-fosi]");
  if (!btn || btn.disabled) return;
  const action = btn.dataset.ymFosi;
  btn.disabled = true;
  try {
    if (action === "resync") {
      const nextPower = !Boolean(_ymFosiPower);
      await fetch("/api/broadlink/state", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ device: "fosi_amp", power: nextPower }),
      });
    } else {
      await fetch("/api/broadlink/send", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ device: "fosi_amp", command: action }),
      });
    }
    await refreshYmFosiState();
  } finally {
    btn.disabled = false;
  }
});
