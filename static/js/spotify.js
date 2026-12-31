import { apiGet, apiPost, showToast } from "./api.js?v=1";

let spData = null;
let selectedZone = "zone2";
let spAudioRoute = null;

function getSpotifyRouteInfo() {
  const r = spAudioRoute || {};
  const targets = Array.isArray(r.targets) ? r.targets : [];
  const isRouted = r.source === "spotify" && targets.length > 0;
  const targetNames = { main: "Media Room", zone2: "Bar (Zone 2)", mc20: "Desk (MC20)" };
  const routeLabel = targets.map((t) => targetNames[t] || t).join(" + ");
  const sourceNames = {
    spotify: "Spotify",
    navidrome: "Navidrome",
    subwave: "SUB/WAVE",
    net_radio: "Internet Radio",
    firetv: "Firestick",
    bartv: "Bar TV",
  };
  const otherSource = r.source && r.source !== "spotify" ? (sourceNames[r.source] || r.source) : "";
  return { isRouted, targets, routeLabel, otherSource };
}

function syncZoneFromRoute() {
  const { isRouted, targets } = getSpotifyRouteInfo();
  if (!isRouted) return;
  const hasMain = targets.includes("main");
  const hasZ2 = targets.includes("zone2");
  if (hasMain && hasZ2) selectedZone = "both";
  else if (hasMain) selectedZone = "main";
  else if (hasZ2) selectedZone = "zone2";
  else if (targets.includes("mc20")) selectedZone = "mc20";
}
let searchResults = [];
let isSearching = false;
let lastSearchQuery = "";

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function fmtMs(ms) {
  const total = Math.max(0, Math.floor(Number(ms || 0) / 1000));
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function updateSummaryBadges() {
  const linked = spData?.spotify?.linked ?? false;
  const pb = spData?.playback;
  const track = pb?.track;

  const modalBadge = document.getElementById("spotify-summary-badge");
  const tileMeta = document.getElementById("spotify-tile-meta");

  let label = "Idle";
  let pillClass = "ha-pill-muted";

  if (!linked) {
    label = "Not Linked";
    pillClass = "ha-pill-offline";
  } else if (pb?.is_playing && track?.name) {
    label = `${track.artist ? `${track.artist} — ` : ""}${track.name}`;
    pillClass = "ha-pill-ok";
  } else if (track?.name) {
    label = `Paused: ${track.name}`;
    pillClass = "ha-pill-accent";
  }

  if (modalBadge) {
    modalBadge.className = `ha-pill ${pillClass}`;
    modalBadge.textContent = pb?.is_playing ? "Playing" : (linked ? "Ready" : "Not Linked");
  }
  const losslessBadge = document.getElementById("spotify-lossless-badge");
  if (losslessBadge) {
    const sig = spData?.audio_signal;
    if (pb?.is_playing && sig?.is_lossless) {
      const spec = [sig.bit, sig.fs].filter(Boolean).join(" / ");
      losslessBadge.textContent = spec ? `Lossless · ${spec}` : `Lossless · ${sig.format || "FLAC"}`;
      losslessBadge.title = `Yamaha RX-V6A: ${sig.format || "FLAC"} ${spec}`.trim();
      losslessBadge.hidden = false;
    } else {
      losslessBadge.hidden = true;
    }
  }
  if (tileMeta) {
    tileMeta.className = `ha-pill ${pillClass}`;
    tileMeta.textContent = label;
  }
  window.dispatchEvent(new CustomEvent("ha:spotify-track", {
    detail: {
      linked,
      is_playing: Boolean(pb?.is_playing),
      has_track: Boolean(track?.name),
      label,
    },
  }));
}

let searchMode = "track";
let savedPlaylists = [];
let playlistsLoaded = false;

function renderSavedPlaylists() {
  const sel = document.getElementById("sp-saved-playlist");
  if (!sel) return;
  if (!playlistsLoaded) {
    sel.innerHTML = `<option value="">Loading playlists…</option>`;
    return;
  }
  if (!savedPlaylists.length) {
    sel.innerHTML = `<option value="">No saved playlists found</option>`;
    return;
  }
  const prev = sel.value;
  sel.innerHTML = savedPlaylists.map((pl) => {
    const count = pl.tracks ? ` (${pl.tracks})` : "";
    return `<option value="${esc(pl.uri)}">${esc(pl.name)}${count}</option>`;
  }).join("");
  if (prev && savedPlaylists.some((pl) => pl.uri === prev)) {
    sel.value = prev;
  }
}

async function fetchSavedPlaylists(force = false) {
  if (playlistsLoaded && !force) return;
  try {
    const res = await apiGet("/api/spotify/playlists");
    if (res?.ok) {
      savedPlaylists = res.playlists || [];
      playlistsLoaded = true;
      renderSavedPlaylists();
    }
  } catch (err) {
    console.warn("Spotify playlists fetch failed:", err);
  }
}

function renderSearchResults() {
  const box = document.getElementById("sp-search-results");
  if (!box) return;

  if (isSearching) {
    box.innerHTML = `<div class="muted small" style="padding:8px 0;">Searching Spotify…</div>`;
    return;
  }
  if (!searchResults.length) {
    if (lastSearchQuery) {
      const noun = searchMode === "playlist" ? "playlists" : "tracks";
      box.innerHTML = `<div class="muted small" style="padding:8px 0;">No ${noun} found for "${esc(lastSearchQuery)}".</div>`;
    } else {
      box.innerHTML = searchMode === "playlist"
        ? `<div class="muted small" style="padding:8px 0;">Search public playlists (e.g. Christmas, 90s rock) to play on the selected zone.</div>`
        : `<div class="muted small" style="padding:8px 0;">Search for a song or artist to add it to the Up Next queue.</div>`;
    }
    return;
  }

  if (searchMode === "playlist") {
    box.innerHTML = searchResults.map((pl) => `
      <div style="display:flex; align-items:center; gap:10px; padding:6px 8px; border-radius:8px; background:rgba(255,255,255,0.04);">
        ${pl.art_url
          ? `<img src="${esc(pl.art_url)}" alt="" style="width:40px; height:40px; border-radius:6px; object-fit:cover; flex-shrink:0;" />`
          : `<div style="width:40px; height:40px; border-radius:6px; background:rgba(255,255,255,0.08); flex-shrink:0;"></div>`}
        <div style="min-width:0; flex:1;">
          <div style="font-weight:600; font-size:0.92rem; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${esc(pl.name)}</div>
          <div style="font-size:0.8rem; opacity:0.75; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${esc(pl.owner || "Spotify")}${pl.tracks ? ` · ${pl.tracks} tracks` : ""}</div>
        </div>
        <button type="button" class="ha-btn ha-btn-primary" data-sp-play-uri="${esc(pl.uri)}" data-sp-play-name="${esc(pl.name)}" style="flex-shrink:0;">▶ Play</button>
      </div>
    `).join("");
    return;
  }

  box.innerHTML = searchResults.map((t) => `
    <div style="display:flex; align-items:center; gap:10px; padding:6px 8px; border-radius:8px; background:rgba(255,255,255,0.04);">
      ${t.art_url
        ? `<img src="${esc(t.art_url)}" alt="" style="width:40px; height:40px; border-radius:6px; object-fit:cover; flex-shrink:0;" />`
        : `<div style="width:40px; height:40px; border-radius:6px; background:rgba(255,255,255,0.08); flex-shrink:0;"></div>`}
      <div style="min-width:0; flex:1;">
        <div style="font-weight:600; font-size:0.92rem; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${esc(t.name)}</div>
        <div style="font-size:0.8rem; opacity:0.75; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${esc(t.artist)} · ${esc(t.album)}</div>
      </div>
      <button type="button" class="ha-btn ha-btn-primary" data-sp-queue-uri="${esc(t.uri)}" data-sp-queue-name="${esc(t.name)}" style="flex-shrink:0;">+ Queue</button>
    </div>
  `).join("");
}

let spSyncedAt = 0;
let spLastProgKey = "";
let spEndFetchUri = "";

function getLiveProgressMs(pb) {
  const base = Number(pb?.progress_ms || 0);
  const dur = Number(pb?.duration_ms || 0);
  if (!pb?.is_playing || !spSyncedAt) return base;
  const elapsed = Math.max(0, Date.now() - spSyncedAt);
  const live = base + elapsed;
  return dur > 0 ? Math.min(dur, live) : live;
}

function tickSpotifyProgress() {
  if (document.hidden) return;
  const modal = document.getElementById("modal-spotify");
  if (!modal || modal.hidden) return;
  const pb = spData?.playback;
  if (!pb?.is_playing) return;
  const dur = Number(pb.duration_ms || 0);
  const live = getLiveProgressMs(pb);
  const pct = dur > 0 ? Math.min(100, Math.max(0, (live / dur) * 100)) : 0;
  const timeEl = document.getElementById("sp-prog-time");
  const barEl = document.getElementById("sp-prog-bar");
  if (timeEl) timeEl.textContent = fmtMs(live);
  if (barEl) barEl.style.width = `${pct.toFixed(1)}%`;
  if (dur > 0 && live >= dur) {
    const uri = pb.track?.uri || "";
    if (uri && spEndFetchUri !== uri) {
      spEndFetchUri = uri;
      window.setTimeout(() => fetchSpotifyJukebox(), 1800);
    }
  }
}

function renderNowPlaying() {
  const npBox = document.getElementById("sp-now-playing");
  if (!npBox) return;

  const linked = spData?.spotify?.linked ?? true;
  if (!linked) {
    npBox.innerHTML = `
      <div style="display:flex; align-items:center; justify-content:space-between; gap:12px;">
        <span>Spotify is not linked yet.</span>
        <a href="/api/spotify/login" class="ha-btn ha-btn-primary">Connect Spotify</a>
      </div>`;
    return;
  }

  const pb = spData?.playback || {};
  const track = pb.track || null;
  const playing = Boolean(pb.is_playing);
  const shuffle = Boolean(pb.shuffle_state);
  const prog = getLiveProgressMs(pb);
  const dur = Number(pb.duration_ms || 0);
  const pct = dur > 0 ? Math.min(100, Math.max(0, (prog / dur) * 100)) : 0;
  const devName = pb.device?.name || "Media Room";

  npBox.innerHTML = `
    <div style="display:flex; gap:16px; align-items:center; flex-wrap:wrap;">
      ${track?.art_url
        ? `<img src="${esc(track.art_url)}" alt="Album art" style="width:128px; height:128px; border-radius:12px; object-fit:cover; box-shadow:0 6px 20px rgba(0,0,0,0.4); flex-shrink:0;" />`
        : `<div style="width:128px; height:128px; border-radius:12px; background:rgba(255,255,255,0.06); display:flex; align-items:center; justify-content:center; font-size:2.4rem; flex-shrink:0;">🎵</div>`}

      <div style="min-width:220px; flex:1; display:flex; flex-direction:column; gap:8px;">
        <div style="display:flex; justify-content:space-between; align-items:flex-end; gap:12px;">
          <div style="min-width:0; flex:1;">
            <div style="font-size:0.75rem; opacity:0.7; text-transform:uppercase; letter-spacing:0.05em;">${esc(devName)}</div>
            <div style="font-size:1.25rem; font-weight:700; line-height:1.2;">${track?.name ? esc(track.name) : "Nothing playing"}</div>
            <div style="font-size:0.95rem; opacity:0.85;">${track?.artist ? esc(track.artist) : "Tap Liked Songs to start"}</div>
            ${track?.album ? `<div style="font-size:0.8rem; opacity:0.65;">${esc(track.album)}</div>` : ""}
          </div>
          <div id="sp-spec" class="jb-spec ${playing ? "is-playing" : ""}" aria-hidden="true"><span></span><span></span><span></span><span></span><span></span><span></span><span></span><span></span><span></span><span></span></div>
        </div>

        <div style="display:flex; align-items:center; gap:8px;">
          <span id="sp-prog-time" style="font-size:0.75rem; opacity:0.75; font-variant-numeric:tabular-nums;">${fmtMs(prog)}</span>
          <div style="flex:1; height:6px; border-radius:999px; background:rgba(255,255,255,0.12); overflow:hidden;">
            <div id="sp-prog-bar" style="width:${pct.toFixed(1)}%; height:100%; background:var(--accent, #1db954); transition:width 0.4s ease;"></div>
          </div>
          <span style="font-size:0.75rem; opacity:0.75; font-variant-numeric:tabular-nums;">${fmtMs(dur)}</span>
        </div>

        ${(() => {
          const rInfo = getSpotifyRouteInfo();
          const playDisabled = !playing && !rInfo.isRouted;
          const disAttr = playDisabled ? 'disabled style="opacity:0.42; cursor:not-allowed;" title="Set a Spotify route in Audio Router first"' : "";
          const likedDisAttr = !rInfo.isRouted ? 'disabled style="opacity:0.42; cursor:not-allowed;" title="Set a Spotify route in Audio Router first"' : "";
          const routeBtn = rInfo.isRouted
            ? `<a id="sp-modal-zone" href="/audio" class="ha-btn ha-btn-ghost" style="text-decoration:none; font-size:0.85rem;" title="Change audio routing">🎛️ Route: ${esc(rInfo.routeLabel)} · Change</a>`
            : `<a id="sp-modal-zone" href="/audio" class="ha-btn ha-btn-primary" style="text-decoration:none; font-size:0.85rem;" title="${rInfo.otherSource ? `Currently routed to ${esc(rInfo.otherSource)}` : "No Spotify route set"}">🎛️ Set Route in Audio Router${rInfo.otherSource ? ` (${esc(rInfo.otherSource)} active)` : ""}</a>`;
          return `
        <div style="display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin-top:2px;">
          <button type="button" class="ha-btn ha-btn-ghost" data-sp-action="previous" aria-label="Previous">⏮</button>
          <button type="button" class="ha-btn ha-btn-primary" data-sp-action="${playing ? "pause" : "play"}" aria-label="${playing ? "Pause" : "Play"}" ${disAttr}>${playing ? "⏸ Pause" : "▶ Play"}</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-sp-action="stop" aria-label="Stop">■ Stop</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-sp-action="next" aria-label="Next">⏭</button>
          <button type="button" class="ha-btn ${shuffle ? "ha-btn-primary" : "ha-btn-ghost"}" data-sp-action="shuffle" data-sp-val="${shuffle ? "0" : "1"}">🔀 Shuffle: ${shuffle ? "On" : "Off"}</button>
          <span style="flex:1;"></span>
          ${routeBtn}
          <button type="button" class="ha-btn ha-btn-primary" data-sp-action="liked" ${likedDisAttr}>♥ Liked Songs</button>
        </div>`;
        })()}
      </div>
    </div>
  `;
  const savedPlayBtn = document.getElementById("sp-play-saved-playlist");
  if (savedPlayBtn) {
    const { isRouted } = getSpotifyRouteInfo();
    savedPlayBtn.disabled = !isRouted;
    savedPlayBtn.style.opacity = isRouted ? "" : "0.42";
    savedPlayBtn.style.cursor = isRouted ? "" : "not-allowed";
    savedPlayBtn.title = isRouted ? "Play selected playlist" : "Set a Spotify route in Audio Router first";
  }
}

function renderUpNext() {
  const box = document.getElementById("sp-up-next");
  if (!box) return;
  const items = spData?.queue || [];
  if (!items.length) {
    box.innerHTML = `<div style="font-size:0.78rem; opacity:0.75; text-transform:uppercase; letter-spacing:0.04em;">Up Next</div><div class="muted small">Queue is empty.</div>`;
    return;
  }
  const [first, ...rest] = items;
  box.innerHTML = `
    <div style="font-size:0.78rem; opacity:0.75; text-transform:uppercase; letter-spacing:0.04em;">Up Next</div>
    <div style="display:flex; align-items:center; gap:10px; padding:6px 8px; border-radius:8px; background:rgba(29,185,84,0.12); border:1px solid rgba(29,185,84,0.28);">
      ${first.art_url
        ? `<img src="${esc(first.art_url)}" alt="" style="width:36px; height:36px; border-radius:6px; object-fit:cover; flex-shrink:0;" />`
        : `<div style="width:36px; height:36px; border-radius:6px; background:rgba(255,255,255,0.08); flex-shrink:0;"></div>`}
      <div style="min-width:0; flex:1;">
        <div style="font-weight:600; font-size:0.92rem; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${esc(first.name)}</div>
        <div style="font-size:0.8rem; opacity:0.8; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${esc(first.artist)}</div>
      </div>
      <span class="ha-pill ha-pill-ok" style="flex-shrink:0;">Next</span>
    </div>
    ${rest.length ? `
    <div style="display:flex; flex-wrap:wrap; gap:6px; font-size:0.78rem; opacity:0.78;">
      ${rest.slice(0, 3).map((t, i) => `<span style="padding:3px 8px; border-radius:6px; background:rgba(255,255,255,0.05);">${i + 2}. ${esc(t.name)} — ${esc(t.artist)}</span>`).join("")}
    </div>` : ""}
  `;
}

let ymLastKey = "";

async function fetchYamahaNowPlaying() {
  try {
    const res = await apiGet("/api/yamaha/now-playing");
    if (!res?.ok || res.input !== "spotify") return;

    const playing = res.playback === "play";
    const shuffle = Boolean(res.shuffle);
    const name = res.track || "";
    const artist = res.artist || "";
    const album = res.album || "";
    const artUrl = res.albumart_url || "";

    const key = `${playing}|${shuffle}|${name}|${artist}|${album}|${artUrl}`;
    if (key === ymLastKey) return;
    ymLastKey = key;

    if (!spData) spData = { ok: true, spotify: { linked: true }, playback: {} };
    if (!spData.playback) spData.playback = {};
    const pb = spData.playback;
    const prevTrack = pb.track || {};
    const trackChanged = Boolean(name) && (name !== (prevTrack.name || "") || artist !== (prevTrack.artist || ""));
    const playStateChanged = Boolean(pb.is_playing) !== playing;

    if (trackChanged) {
      pb.progress_ms = 0;
      spSyncedAt = Date.now();
    } else if (playStateChanged) {
      pb.progress_ms = getLiveProgressMs(pb);
      spSyncedAt = Date.now();
    }

    pb.is_playing = playing;
    pb.shuffle_state = shuffle;
    pb.track = {
      ...prevTrack,
      name: name || prevTrack.name || "",
      artist: artist || prevTrack.artist || "",
      album: album || prevTrack.album || "",
      art_url: artUrl || prevTrack.art_url || "",
    };

    updateSummaryBadges();
    renderNowPlaying();
  } catch (err) {
    // Silent fallback — Spotify status poll remains intact
  }
}

export async function fetchSpotifyJukebox() {
  try {
    const [res, routeRes] = await Promise.all([
      apiGet("/api/spotify/status"),
      apiGet("/api/audio/route").catch(() => null),
    ]);
    if (routeRes?.ok && routeRes.route) {
      spAudioRoute = routeRes.route;
      syncZoneFromRoute();
    }
    if (res?.ok) {
      spData = res;
      const pb = res.playback || {};
      const key = `${pb.track?.uri || ""}|${pb.progress_ms || 0}|${Boolean(pb.is_playing)}`;
      if (key !== spLastProgKey) {
        spLastProgKey = key;
        spSyncedAt = Date.now();
      }
      updateSummaryBadges();
      renderNowPlaying();
      renderUpNext();
    }
  } catch (err) {
    console.warn("Spotify jukebox status failed:", err);
  }
}

export function openSpotifyJukebox() {
  const ymModal = document.getElementById("modal-yamaha");
  if (ymModal && !ymModal.hidden) ymModal.hidden = true;

  const trigger = document.querySelector('[data-modal-open="modal-spotify"]');
  const spModal = document.getElementById("modal-spotify");
  if (trigger && spModal?.hidden) {
    trigger.click();
  } else if (spModal) {
    spModal.hidden = false;
  }
  fetchSpotifyJukebox();
  fetchYamahaNowPlaying();
}

window.openSpotifyJukebox = openSpotifyJukebox;

export function mountSpotify() {
  const body = document.getElementById("spotify-body");
  if (!body) return;

  body.innerHTML = `
    <div class="jb-stack">
      <section id="sp-now-playing" class="jb-card"></section>

      <section id="sp-up-next" class="jb-card"></section>

      <div class="jb-grid-2">
        <section class="jb-card">
          <div class="jb-section-title">Saved &amp; Shared Playlists</div>
          <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
            <select id="sp-saved-playlist" class="ha-btn ha-btn-ghost" aria-label="Saved Playlists" style="flex:1; min-width:160px; text-align:left;"></select>
            <button type="button" id="sp-play-saved-playlist" class="ha-btn ha-btn-primary">▶ Play</button>
            <button type="button" id="sp-refresh-playlists" class="ha-btn ha-btn-ghost" title="Reload playlists" aria-label="Reload playlists">↻</button>
          </div>
        </section>

        <section class="jb-card">
          <div style="display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap;">
            <div class="jb-section-title">Jukebox — Search</div>
            <div style="display:flex; gap:6px;">
              <button type="button" class="ha-btn ha-btn-primary" data-sp-search-mode="track">Tracks</button>
              <button type="button" class="ha-btn ha-btn-ghost" data-sp-search-mode="playlist">Playlists</button>
            </div>
          </div>
          <form id="sp-search-form" style="display:flex; gap:8px;">
            <input id="sp-search-input" class="jb-input" type="search" placeholder="Search song or artist…" autocomplete="off" style="flex:1;" />
            <button type="submit" class="ha-btn ha-btn-primary">Search</button>
            <button type="button" id="sp-search-clear" class="ha-btn ha-btn-ghost">Clear</button>
          </form>
          <div id="sp-search-results" class="jb-list"></div>
        </section>
      </div>
    </div>
  `;

  renderNowPlaying();
  renderUpNext();
  renderSavedPlaylists();
  renderSearchResults();
  fetchSavedPlaylists();

  const refreshBtn = document.getElementById("btn-refresh-spotify");
  if (refreshBtn) {
    refreshBtn.addEventListener("click", () => fetchSpotifyJukebox());
  }

  function clearSearch() {
    const input = document.getElementById("sp-search-input");
    if (input) input.value = "";
    lastSearchQuery = "";
    searchResults = [];
    isSearching = false;
    renderSearchResults();
  }

  body.addEventListener("change", async (e) => {
    if (e.target?.id === "sp-modal-zone") {
      selectedZone = e.target.value;
      try {
        const res = await apiPost("/api/spotify/zone", { zone: selectedZone });
        if (res?.switched) {
          const names = { main: "Main Zone", zone2: "Zone 2", both: "Both Zones", mc20: "MC20" };
          showToast(`Spotify moved to ${names[selectedZone] || selectedZone}`);
        }
      } catch (err) {
        showToast(`Zone switch failed: ${err.message}`, true);
      }
    }
  });

  // Handle native search-input clear (X) or backspacing to empty
  const onSearchEmpty = (e) => {
    if (e.target?.id === "sp-search-input" && !e.target.value.trim()) {
      clearSearch();
    }
  };
  body.addEventListener("search", onSearchEmpty);
  body.addEventListener("input", onSearchEmpty);

  body.addEventListener("submit", async (e) => {
    if (e.target?.id !== "sp-search-form") return;
    e.preventDefault();
    const input = document.getElementById("sp-search-input");
    const q = (input?.value || "").trim();
    if (!q) return;
    lastSearchQuery = q;
    isSearching = true;
    renderSearchResults();
    try {
      const res = await apiGet(`/api/spotify/search?q=${encodeURIComponent(q)}&type=${encodeURIComponent(searchMode)}`);
      searchResults = searchMode === "playlist" ? (res?.playlists || []) : (res?.tracks || []);
    } catch (err) {
      showToast(err?.message || "Spotify search failed", "error");
      searchResults = [];
    } finally {
      isSearching = false;
      renderSearchResults();
    }
  });

  body.addEventListener("click", async (e) => {
    if (e.target.closest("#sp-search-clear")) {
      clearSearch();
      return;
    }
    const modeBtn = e.target.closest("[data-sp-search-mode]");
    if (modeBtn) {
      const nextMode = modeBtn.getAttribute("data-sp-search-mode") === "playlist" ? "playlist" : "track";
      if (nextMode !== searchMode) {
        searchMode = nextMode;
        body.querySelectorAll("[data-sp-search-mode]").forEach((b) => {
          const isAct = b.getAttribute("data-sp-search-mode") === searchMode;
          b.classList.toggle("ha-btn-primary", isAct);
          b.classList.toggle("ha-btn-ghost", !isAct);
        });
        const inp = document.getElementById("sp-search-input");
        if (inp) {
          inp.placeholder = searchMode === "playlist"
            ? "Search public playlists (e.g. Christmas)…"
            : "Search song or artist…";
        }
        searchResults = [];
        lastSearchQuery = "";
        renderSearchResults();
      }
      return;
    }
    if (e.target.closest("#sp-refresh-playlists")) {
      fetchSavedPlaylists(true);
      showToast("Refreshing playlists…", "ok");
      return;
    }
    if (e.target.closest("#sp-play-saved-playlist")) {
      const sel = document.getElementById("sp-saved-playlist");
      const uri = sel?.value;
      if (!uri) {
        showToast("No playlist selected", "error");
        return;
      }
      const label = sel.options[sel.selectedIndex]?.textContent || "Playlist";
      try {
        await apiPost("/api/spotify/play-uri", { uri, zone: selectedZone, shuffle: true });
        showToast(`Playing: ${label}`, "ok");
        window.setTimeout(fetchSpotifyJukebox, 1000);
      } catch (err) {
        showToast(err?.message || "Failed to start playlist", "error");
      }
      return;
    }
    const playPlBtn = e.target.closest("[data-sp-play-uri]");
    if (playPlBtn) {
      const uri = playPlBtn.getAttribute("data-sp-play-uri");
      const name = playPlBtn.getAttribute("data-sp-play-name") || "Playlist";
      try {
        await apiPost("/api/spotify/play-uri", { uri, zone: selectedZone, shuffle: true });
        showToast(`Playing: ${name}`, "ok");
        window.setTimeout(fetchSpotifyJukebox, 1000);
      } catch (err) {
        showToast(err?.message || "Failed to start playlist", "error");
      }
      return;
    }
    const qBtn = e.target.closest("[data-sp-queue-uri]");
    if (qBtn) {
      const uri = qBtn.getAttribute("data-sp-queue-uri");
      const name = qBtn.getAttribute("data-sp-queue-name") || "Track";
      try {
        await apiPost("/api/spotify/queue", { uri });
        showToast(`Queued: ${name}`, "ok");
        window.setTimeout(fetchSpotifyJukebox, 800);
      } catch (err) {
        showToast(err?.message || "Could not add to queue", "error");
      }
      return;
    }

    const btn = e.target.closest("[data-sp-action]");
    if (!btn) return;
    const action = btn.getAttribute("data-sp-action");
    try {
      if (action === "liked") {
        showToast(`Starting Liked Songs on ${selectedZone}…`, "info");
        await apiPost("/api/spotify/play-liked", { zone: selectedZone, shuffle: true });
        window.setTimeout(fetchSpotifyJukebox, 1200);
      } else if (action === "stop") {
        await apiPost("/api/spotify/stop", { zone: selectedZone });
        showToast("Spotify stopped & AVR zone off", "info");
      } else if (action === "shuffle") {
        const nextVal = btn.getAttribute("data-sp-val") === "1";
        await apiPost("/api/spotify/shuffle", { state: nextVal });
        showToast(`Shuffle ${nextVal ? "On" : "Off"}`, "info");
        window.setTimeout(fetchSpotifyJukebox, 600);
      } else {
        await apiPost("/api/spotify/playback", { action });
        window.setTimeout(fetchSpotifyJukebox, 800);
      }
    } catch (err) {
      showToast(err?.message || "Spotify command failed", "error");
    }
  });

  // Auto-open Jukebox when tapping the Spotify Liked scene on the dashboard
  document.addEventListener("click", (e) => {
    const sceneBtn = e.target.closest('[data-scene="spotify_liked"], [data-scene-slug="spotify_liked"]');
    if (sceneBtn) {
      window.setTimeout(() => openSpotifyJukebox(), 700);
    }
    const partyBtn = e.target.closest('[data-scene="lets_party"], [data-scene-slug="lets_party"]');
    if (partyBtn) {
      window.setTimeout(() => fetchSpotifyJukebox(), 6000);
    }
    if (e.target.closest('[data-modal-open="modal-spotify"]')) {
      fetchSpotifyJukebox();
    }
  });

  // Poll every 15s while the Jukebox modal is open and tab is visible
  window.setInterval(() => {
    if (document.hidden) return;
    const modal = document.getElementById("modal-spotify");
    if (modal && !modal.hidden) {
      fetchSpotifyJukebox();
    }
  }, 15000);

  // Poll local Yamaha RX-V6A every 2s while Jukebox modal is open (zero Spotify API calls)
  window.setInterval(() => {
    if (document.hidden) return;
    const modal = document.getElementById("modal-spotify");
    if (modal && !modal.hidden) {
      fetchYamahaNowPlaying();
    }
  }, 2000);

  fetchSpotifyJukebox();
}

window.setInterval(tickSpotifyProgress, 1000);


/* --- Spotify API Health Tile & Circuit Breaker (Local Only — Zero Outbound Spotify Calls) --- */
(function initSpotifyHealthTile() {
  let lastHealth = null;

  function renderSpotifyHealth(h) {
    lastHealth = h;
    const badge = document.getElementById("spotify-health-badge");
    const meta = document.getElementById("spotify-health-meta");
    const btn = document.getElementById("btn-spotify-health-toggle");
    if (!badge || !meta || !btn || !h) return;

    const paused = Boolean(h.polling_paused);
    const trips = Number(h.storm_trips || 0);
    const rl = Number(h.rate_limit_remaining_s || 0);

    if (paused) {
      const tripped = String(h.paused_reason || "").toLowerCase().includes("auto-tripped");
      badge.textContent = tripped ? "Auto-Tripped" : "Paused";
      badge.className = "ha-pill ha-pill-danger";
      btn.textContent = "Resume Spotify";
      btn.className = "ha-btn ha-btn-primary";
    } else if (rl > 0) {
      badge.textContent = `429 (${rl}s)`;
      badge.className = "ha-pill ha-pill-warn";
      btn.textContent = "Stop Spotify";
      btn.className = "ha-btn ha-btn-danger";
    } else {
      badge.textContent = "Healthy";
      badge.className = "ha-pill ha-pill-ok";
      btn.textContent = "Stop Spotify";
      btn.className = "ha-btn ha-btn-danger";
    }

    const parts = [
      `1m: ${h.calls_1m ?? 0}/20`,
      `15m: ${h.calls_15m ?? 0} (${h.avg_per_min_15m ?? 0}/m)`,
      `Cache: ${h.cache_hits ?? 0}`,
    ];
    if (trips > 0) parts.push(`Trips: ${trips}`);
    if (paused && h.paused_reason) parts.push(h.paused_reason);
    meta.textContent = parts.join(" · ");
  }

  async function refreshSpotifyHealth() {
    try {
      const res = await apiGet("/api/spotify/health");
      if (res && res.ok && res.health) {
        renderSpotifyHealth(res.health);
      }
    } catch (_err) {
      // Ignore transient local fetch errors
    }
  }

  function bootHealthTile() {
    const btn = document.getElementById("btn-spotify-health-toggle");
    if (btn) {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          const endpoint = (lastHealth && lastHealth.polling_paused)
            ? "/api/spotify/resume"
            : "/api/spotify/pause";
          const res = await apiPost(endpoint, {});
          if (res && res.ok && res.health) {
            renderSpotifyHealth(res.health);
          }
        } catch (err) {
          console.error("Spotify health toggle failed:", err);
        } finally {
          btn.disabled = false;
        }
      });
    }
    refreshSpotifyHealth();
    window.setInterval(refreshSpotifyHealth, 15000);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bootHealthTile);
  } else {
    bootHealthTile();
  }
})();

// --- Shared /api/audio/route sync ---
async function syncSpotifyZoneFromRoute() {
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
    if (z && z !== selectedZone) {
      selectedZone = z;
      const sel = document.getElementById("sp-modal-zone");
      if (sel) sel.value = selectedZone;
    }
  } catch {}
}
syncSpotifyZoneFromRoute();
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") syncSpotifyZoneFromRoute();
});
document.addEventListener("click", (e) => {
  if (e.target && e.target.closest && e.target.closest("[data-open-modal], [data-modal]")) {
    syncSpotifyZoneFromRoute();
  }
});
document.addEventListener("change", (e) => {
  if (e.target && e.target.id === "sp-modal-zone") {
    const v = e.target.value;
    const targets = v === "both" ? ["main", "zone2"] : [v];
    const csrf = document.querySelector('meta[name="csrf-token"]')?.getAttribute("content") || "";
    fetch("/api/audio/route", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify({ source: "spotify", targets }),
    }).catch(() => {});
  }
});
