import { apiGet, apiPost, debounce, showToast } from "./api.js?v=1";

let lastState = null;
let spotifyState = null;
let selectedSubwaveZone = "both";
let subwaveAudioRoute = null;

function getSubwaveRouteInfo() {
  const r = subwaveAudioRoute || {};
  const targets = Array.isArray(r.targets) ? r.targets : [];
  const isRouted = r.source === "subwave" && targets.length > 0;
  const targetNames = { main: "Media Room", zone2: "Bar (Zone 2)", mc20: "Office (MC20)" };
  const routeLabel = targets.map((t) => targetNames[t] || t).join(" + ");
  const sourceNames = {
    spotify: "Spotify",
    navidrome: "Navidrome",
    subwave: "SUB/WAVE",
    net_radio: "Internet Radio",
    firetv: "Firestick",
    bartv: "Bar TV",
  };
  const otherSource = r.source && r.source !== "subwave" ? (sourceNames[r.source] || r.source) : "";
  return { isRouted, targets, routeLabel, otherSource };
}

function syncSubwaveZoneFromRoute() {
  const { isRouted, targets } = getSubwaveRouteInfo();
  if (!isRouted) return;
  const hasMain = targets.includes("main");
  const hasZ2 = targets.includes("zone2");
  if (hasMain && hasZ2) selectedSubwaveZone = "both";
  else if (hasMain) selectedSubwaveZone = "main";
  else if (hasZ2) selectedSubwaveZone = "zone2";
  else if (targets.includes("mc20")) selectedSubwaveZone = "mc20";
}

async function fetchSubwaveAudioRoute() {
  try {
    const res = await apiGet("/api/audio/route");
    if (res?.ok && res.route) {
      subwaveAudioRoute = res.route;
      syncSubwaveZoneFromRoute();
      if (lastState) render(lastState);
    }
  } catch (_) {
    // Silent fallback
  }
}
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
          <a id="ym-spotify-zone" href="/audio" class="ha-btn ha-btn-ghost" style="text-decoration:none; font-size:0.85rem;" title="Change audio routing">Output: ${({ main: "Main Zone", zone2: "Zone 2", both: "Both Zones", mc20: "MC20" })[selectedSpotifyZone] || selectedSpotifyZone} · Change</a>
          <button type="button" class="ha-btn ha-btn-primary" data-ym-action="spotify-liked">♥ Liked Songs</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-ym-action="open-jukebox">🎵 Jukebox</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-ym-action="spotify-ctl" data-sp-cmd="previous" aria-label="Previous">⏮</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-ym-action="spotify-ctl" data-sp-cmd="${pb?.is_playing ? "pause" : "play"}" aria-label="${pb?.is_playing ? "Pause" : "Play"}">${pb?.is_playing ? "⏸" : "▶"}</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-ym-action="spotify-ctl" data-sp-cmd="next" aria-label="Next">⏭</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-ym-action="spotify-stop" aria-label="Stop">■ Stop</button>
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
  const subwaveBody = document.getElementById("subwave-body");
  const spConnectBody = document.getElementById("spotify-connect-body");

  if (
    !document.hidden &&
    spConnectBody &&
    spConnectBody.offsetParent !== null &&
    isYamahaOnSpotify(slice) &&
    (Date.now() - lastSpotifyFetchAt > 15000)
  ) {
    window.setTimeout(fetchSpotifyStatus, 1200);
  }

  if (spConnectBody) {
    spConnectBody.innerHTML = renderSpotifySection();
  }

  if (!slice || !slice.online) {
    const offlineHtml = `<div class="ha-pill ha-pill-offline">Yamaha RX-V6A offline${slice?.last_error ? `: ${escapeHtml(slice.last_error)}` : ""}</div>`;
    if (body) body.innerHTML = offlineHtml;
    if (subwaveBody) subwaveBody.innerHTML = offlineHtml;
    return;
  }

  const np = slice.now_playing || {};
  const swPlaying = Boolean(slice.subwave_playing);
  const swOnline = np.stream_online !== false;
  const swBadge = document.getElementById("subwave-summary-badge");
  if (swBadge) {
    if (swPlaying) {
      swBadge.className = "ha-pill ha-pill-ok";
      swBadge.textContent = "Playing";
    } else if (swOnline) {
      swBadge.className = "ha-pill ha-pill-accent";
      swBadge.textContent = "On Air";
    } else {
      swBadge.className = "ha-pill ha-pill-offline";
      swBadge.textContent = "Stream Offline";
    }
  }

  if (subwaveBody) {
    const station = escapeHtml(np.station || "The Furry Groove");
    const showName = np.show ? escapeHtml(np.show) : "";
    const djName = np.dj ? escapeHtml(np.dj) : "";
    const djTagline = np.dj_tagline ? escapeHtml(np.dj_tagline) : "";
    const title = np.title ? escapeHtml(np.title) : "The Furry Groove";
    const artist = np.artist ? escapeHtml(np.artist) : "SUB/WAVE Radio";
    const albumLine = [np.album ? escapeHtml(np.album) : "", np.year ? escapeHtml(String(np.year)) : ""].filter(Boolean).join(" · ");

    const chips = [];
    if (np.genre) chips.push(`<span class="sw-chip">${escapeHtml(np.genre)}</span>`);
    if (np.bpm) chips.push(`<span class="sw-chip sw-chip-muted">${Math.round(Number(np.bpm))} BPM</span>`);
    if (np.musical_key) chips.push(`<span class="sw-chip sw-chip-muted">Key ${escapeHtml(np.musical_key)}</span>`);
    if (np.energy) chips.push(`<span class="sw-chip sw-chip-muted">Energy: ${escapeHtml(np.energy)}</span>`);
    if (Array.isArray(np.moods)) {
      np.moods.slice(0, 3).forEach((m) => {
        if (m) chips.push(`<span class="sw-chip sw-chip-muted">${escapeHtml(m)}</span>`);
      });
    }

    const stationPills = [];
    if (np.listeners !== null && np.listeners !== undefined) {
      stationPills.push(`<span class="sw-chip sw-chip-muted">👥 ${escapeHtml(String(np.listeners))} ${Number(np.listeners) === 1 ? "Listener" : "Listeners"}</span>`);
    }
    if (np.bitrate) {
      stationPills.push(`<span class="sw-chip sw-chip-muted">${escapeHtml(String(np.bitrate))} kbps</span>`);
    }

    const specBars = Array.from({ length: 10 }, () => "<span></span>").join("");
    const zoneLabel = ({ main: "Main Zone", zone2: "Zone 2", both: "Both Zones", mc20: "MC20" })[selectedSubwaveZone] || selectedSubwaveZone;

    subwaveBody.innerHTML = `
      <div class="jb-stack">
        <section class="jb-card">
          <div style="display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap;">
            <div style="display:flex; align-items:center; gap:12px; min-width:0; flex:1;">
              ${np.dj_avatar_id ? `<img class="sw-avatar" src="/api/yamaha/subwave/avatar?id=${encodeURIComponent(np.dj_avatar_id)}" alt="${djName || "DJ"}" onerror="this.style.display='none'" />` : ""}
              <div style="min-width:0;">
                <div style="font-size:0.75rem; opacity:0.72; text-transform:uppercase; letter-spacing:0.06em;">Station &amp; Show</div>
                <div style="font-size:1.15rem; font-weight:700; margin-top:2px;">${station}${showName ? ` · <span style="color:var(--accent);">${showName}</span>` : ""}</div>
                ${djName ? `<div style="font-size:0.86rem; opacity:0.82; margin-top:3px;">🎙️ DJ ${djName}${djTagline ? ` — <span style="opacity:0.75;">${djTagline}</span>` : ""}</div>` : ""}
              </div>
            </div>
            ${stationPills.length ? `<div style="display:flex; gap:6px; flex-wrap:wrap;">${stationPills.join("")}</div>` : ""}
          </div>
        </section>

        <section class="jb-card">
          <div style="display:flex; align-items:center; justify-content:space-between; gap:14px;">
            ${np.subsonic_id ? `<img class="sw-art" src="/api/navidrome/art?id=${encodeURIComponent(np.subsonic_id)}&amp;size=300" alt="${albumLine || title}" onerror="this.style.display='none'" />` : ""}
            <div style="min-width:0; flex:1;">
              <div style="font-size:0.75rem; opacity:0.72; text-transform:uppercase; letter-spacing:0.06em;">Now Playing</div>
              <div style="font-size:1.22rem; font-weight:700; margin-top:4px; line-height:1.25;">${title}</div>
              <div style="font-size:0.98rem; opacity:0.88; margin-top:3px;">${artist}</div>
              ${albumLine ? `<div style="font-size:0.82rem; opacity:0.68; margin-top:2px;">${albumLine}</div>` : ""}
            </div>
            <div class="jb-spec ${swPlaying ? "is-playing" : ""}" aria-hidden="true">${specBars}</div>
          </div>
          ${chips.length ? `<div class="sw-meta-chips">${chips.join("")}</div>` : ""}
        </section>

        ${(() => {
          const rInfo = getSubwaveRouteInfo();
          const playDisAttr = !rInfo.isRouted
            ? 'disabled style="opacity:0.42; cursor:not-allowed;" title="Set a SUB/WAVE route in Audio Router first"'
            : "";
          const routeBtn = rInfo.isRouted
            ? `<a id="ym-subwave-zone" href="/audio" class="ha-btn ha-btn-ghost" style="text-decoration:none; font-size:0.88rem;" title="Change audio routing">🎛️ Route: ${escapeHtml(rInfo.routeLabel)} · Change</a>`
            : `<a id="ym-subwave-zone" href="/audio" class="ha-btn ha-btn-primary" style="text-decoration:none; font-size:0.88rem;" title="${rInfo.otherSource ? `Currently routed to ${escapeHtml(rInfo.otherSource)}` : "No SUB/WAVE route set"}">🎛️ Set Route in Audio Router${rInfo.otherSource ? ` (${escapeHtml(rInfo.otherSource)} active)` : ""}</a>`;
          return `
        <section class="jb-card">
          <div style="display:flex; gap:10px; align-items:center; justify-content:space-between; flex-wrap:wrap;">
            ${routeBtn}
            <div style="display:flex; gap:8px; align-items:center;">
              <button type="button" class="ha-btn ha-btn-primary" data-ym-action="subwave-play" ${playDisAttr}>▶ Play</button>
              <button type="button" class="ha-btn ha-btn-ghost" data-ym-action="subwave-stop">■ Stop</button>
            </div>
          </div>
        </section>`;
        })()}
      </div>
    `;
  }

  if (body) {
    body.innerHTML = `
      <div style="display:flex; flex-direction:column; gap:12px;">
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
        </div>
      </div>
    `;
  }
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
    });
  }

  // Refresh Spotify status whenever the Spotify Connect modal opens
  document.addEventListener("click", (e) => {
    if (
      e.target.closest('[data-modal-open="modal-spotify-connect"]') ||
      e.target.closest('[data-modal-switch="modal-spotify-connect"]')
    ) {
      fetchSpotifyStatus();
    }
  });

  const handleActionClick = async (e) => {
    const btn = e.target.closest("[data-ym-action]");
    if (!btn) return;
    const action = btn.getAttribute("data-ym-action");
    const zone = btn.getAttribute("data-zone") || "main";

    if (action === "party-mode") {
      const enable = btn.getAttribute("data-enable") === "true";
      await sendYamaha("/api/yamaha/party-mode", { enable });
    } else if (action === "dialogue-level") {
      const level = Number(btn.getAttribute("data-level"));
      await sendYamaha("/api/yamaha/dialogue-level", { level });
    } else if (action === "power") {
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
    } else if (action === "spotify-stop") {
          await sendYamaha("/api/spotify/stop", { zone: selectedSpotifyZone });
        } else if (action === "spotify-ctl") {
      const cmd = btn.getAttribute("data-sp-cmd");
      await sendYamaha("/api/spotify/playback", { action: cmd, zone: selectedSpotifyZone });
      window.setTimeout(fetchSpotifyStatus, 800);
    }
  };

  const handleZoneChange = async (e) => {
    if (e.target?.id === "ym-subwave-zone") {
      selectedSubwaveZone = e.target.value;
    } else if (e.target?.id === "ym-spotify-zone") {
      selectedSpotifyZone = e.target.value;
      try {
        const res = await apiPost("/api/spotify/zone", { zone: selectedSpotifyZone });
        if (res?.switched) {
          const names = { main: "Main Zone", zone2: "Zone 2", both: "Both Zones" };
          showToast(`Spotify moved to ${names[selectedSpotifyZone] || selectedSpotifyZone}`);
        }
      } catch (err) {
        showToast(`Zone switch failed: ${err.message}`, true);
      }
    }
  };

  const body = document.getElementById("yamaha-body");
  if (body) {
    body.addEventListener("input", (e) => {
      const slider = e.target.closest("[data-ym-slider]");
      if (!slider) return;
      const zone = slider.getAttribute("data-ym-slider");
      const val = Number(slider.value);
      const lbl = body.querySelector(`[data-ym-vol-label="${zone}"]`);
      if (lbl) lbl.textContent = val.toFixed(1);
      debouncedVolume(zone, val);
    });
    body.addEventListener("click", handleActionClick);
  }

  for (const id of ["subwave-body", "spotify-connect-body"]) {
    const el = document.getElementById(id);
    if (el) {
      el.addEventListener("change", handleZoneChange);
      el.addEventListener("click", handleActionClick);
    }
  }

  window.setInterval(() => {
    if (document.hidden) return;
    const el = document.getElementById("spotify-connect-body");
    if (el && el.offsetParent !== null && isYamahaOnSpotify(lastState)) {
      fetchSpotifyStatus();
    }
  }, 15000);

  document.addEventListener("click", (e) => {
    if (
      e.target.closest('[data-modal-open="modal-subwave"]') ||
      e.target.closest('[data-modal-switch="modal-subwave"]')
    ) {
      fetchSubwaveAudioRoute();
    }
  });
  fetchSubwaveAudioRoute();
  fetchSpotifyStatus();
  if (lastState) render(lastState);
}

// --- Shared /api/audio/route sync ---
async function syncYamahaZonesFromRoute() {
  try {
    const r = await fetch("/api/audio/route", { credentials: "same-origin", cache: "no-store" });
    if (!r.ok) return;
    const d = await r.json();
    const t = new Set((d.route && d.route.targets) || []);
    let z = null;
    if (t.has("mc20") && !t.has("main") && !t.has("zone2")) z = "mc20";
    else if (t.has("main") && t.has("zone2")) z = "both";
    else if (t.has("main")) z = "main";
    else if (t.has("zone2")) z = "zone2";
    if (!z) return;
    if (typeof selectedSpotifyZone !== "undefined") {
      selectedSpotifyZone = z;
      const sel = document.getElementById("ym-spotify-zone");
      if (sel && [...sel.options].some(o => o.value === z)) sel.value = z;
    }
    if (typeof selectedSubwaveZone !== "undefined") {
      const sz = z === "both" ? "zone2" : z;
      selectedSubwaveZone = sz;
      const sel = document.getElementById("ym-subwave-zone");
      if (sel && [...sel.options].some(o => o.value === sz)) sel.value = sz;
    }
  } catch {}
}
syncYamahaZonesFromRoute();
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") syncYamahaZonesFromRoute();
});
document.addEventListener("click", (e) => {
  if (e.target && e.target.closest && e.target.closest("[data-open-modal], [data-modal]")) {
    syncYamahaZonesFromRoute();
  }
});
document.addEventListener("change", (e) => {
  if (e.target && (e.target.id === "ym-spotify-zone" || e.target.id === "ym-subwave-zone")) {
    const v = e.target.value;
    const targets = v === "both" ? ["main", "zone2"] : [v];
    const source = e.target.id === "ym-spotify-zone" ? "spotify" : "subwave";
    const csrf = document.querySelector('meta[name="csrf-token"]')?.getAttribute("content") || "";
    fetch("/api/audio/route", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify({ source, targets }),
    }).catch(() => {});
  }
});
