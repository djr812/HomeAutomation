// Navidrome (Subsonic) Jukebox modal controller
const POLL_MS = 4000;
const TARGETS = [
  { id: "mc20", label: "MC20" },
  { id: "zone2", label: "Zone 2" },
  { id: "main", label: "Main" },
  { id: "zone2+mc20", label: "Z2 + MC20" },
  { id: "all", label: "All" },
];

let state = null;
let ndAudioRoute = null;

function getNavidromeRouteInfo() {
  const r = ndAudioRoute || {};
  const targets = Array.isArray(r.targets) ? r.targets : [];
  const isRouted = r.source === "navidrome" && targets.length > 0;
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
  const otherSource = r.source && r.source !== "navidrome" ? (sourceNames[r.source] || r.source) : "";
  return { isRouted, targets, routeLabel, otherSource };
}

function deriveNavidromeTarget(targets) {
  if (!Array.isArray(targets) || !targets.length) return null;
  const hasMain = targets.includes("main");
  const hasZ2 = targets.includes("zone2");
  const hasMc = targets.includes("mc20");
  if (hasMain && (hasZ2 || hasMc)) return "all";
  if (hasZ2 && hasMc) return "zone2+mc20";
  if (hasMain) return "main";
  if (hasZ2) return "zone2";
  if (hasMc) return "mc20";
  return null;
}
let pollTimer = null;
let tickTimer = null;
let lastSyncAt = 0;
let seeking = false;
let initialized = false;
let playlistsCache = [];
let searchDebounce = null;
let plFilterDebounce = null;

function csrfHeaders() {
  const token =
    document.querySelector('meta[name="csrf-token"]')?.content ||
    window.__CSRF_TOKEN__ ||
    "";
  const h = { "Content-Type": "application/json" };
  if (token) h["X-CSRF-Token"] = token;
  return h;
}

async function apiGet(url) {
  const r = await fetch(url, { credentials: "same-origin" });
  return r.json();
}

async function apiPost(url, body = {}) {
  const r = await fetch(url, {
    method: "POST",
    credentials: "same-origin",
    headers: csrfHeaders(),
    body: JSON.stringify(body),
  });
  return r.json();
}

function fmtTime(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return `${m}:${String(rem).padStart(2, "0")}`;
}

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function el(id) {
  return document.getElementById(id);
}

function modalIsOpen() {
  const m = el("modal-navidrome");
  return m && !m.hidden;
}

function renderTargets(activeTarget) {
  const wrap = el("nd-targets");
  if (!wrap) return;
  const rInfo = getNavidromeRouteInfo();
  if (rInfo.isRouted) {
    wrap.innerHTML = `<a href="/audio" class="ha-btn ha-btn-ghost" style="text-decoration:none; font-size:0.85rem;" title="Change audio routing">🎛️ Route: ${esc(rInfo.routeLabel)} · Change</a>`;
  } else {
    const title = rInfo.otherSource ? `Currently routed to ${esc(rInfo.otherSource)}` : "No Navidrome route set";
    wrap.innerHTML = `<a href="/audio" class="ha-btn ha-btn-primary" style="text-decoration:none; font-size:0.85rem;" title="${title}">🎛️ Set Route in Audio Router${rInfo.otherSource ? ` (${esc(rInfo.otherSource)} active)` : ""}</a>`;
  }
}

function renderState(nd) {
  if (!nd) return;
  state = nd;
  lastSyncAt = Date.now();

  const cur = nd.current;
  const spec = el("nd-spec");
  if (spec) spec.classList.toggle("is-playing", nd.playback === "playing");
  const badge = el("nd-status-badge");
  if (badge) {
    if (!nd.enabled) {
      badge.textContent = "Disabled";
      badge.className = "ha-pill ha-pill-muted";
    } else if (nd.playback === "playing") {
      badge.textContent = nd.format ? `Playing - ${nd.format}` : "Playing";
      badge.className = "ha-pill ha-pill-ok";
    } else if (nd.playback === "paused") {
      badge.textContent = nd.format ? `Paused - ${nd.format}` : "Paused";
      badge.className = "ha-pill ha-pill-warn";
    } else {
      badge.textContent = "Stopped";
      badge.className = "ha-pill ha-pill-muted";
    }
  }

  renderTargets(nd.target || "zone2");

  const art = el("nd-art");
  const artPh = el("nd-art-placeholder");
  if (art) {
    if (cur && cur.coverArt) {
      art.onerror = () => {
        art.hidden = true;
        if (artPh) artPh.hidden = false;
      };
      art.src = `/api/navidrome/art?id=${encodeURIComponent(cur.coverArt)}&size=400`;
      art.hidden = false;
      if (artPh) artPh.hidden = true;
    } else {
      art.removeAttribute("src");
      art.hidden = true;
      if (artPh) artPh.hidden = false;
    }
  }

  if (el("nd-title")) el("nd-title").textContent = cur ? cur.title : "Nothing playing";
  if (el("nd-artist")) el("nd-artist").textContent = cur ? [cur.artist, cur.album].filter(Boolean).join(" · ") : "Pick a playlist or search for a song below";

  const playBtn = el("nd-btn-play");
  if (playBtn) {
    const isPlaying = nd.playback === "playing";
    const { isRouted } = getNavidromeRouteInfo();
    const disablePlay = !isPlaying && !isRouted;
    playBtn.textContent = isPlaying ? "⏸" : "▶";
    playBtn.setAttribute("aria-label", isPlaying ? "Pause" : "Play");
    playBtn.disabled = disablePlay;
    playBtn.style.opacity = disablePlay ? "0.42" : "";
    playBtn.style.cursor = disablePlay ? "not-allowed" : "";
    playBtn.title = disablePlay ? "Set a Navidrome route in Audio Router first" : (isPlaying ? "Pause" : "Play");
  }

  const shufBtn = el("nd-btn-shuffle");
  if (shufBtn) {
    shufBtn.className = nd.shuffle ? "ha-btn ha-btn-primary" : "ha-btn ha-btn-ghost";
    shufBtn.setAttribute("aria-pressed", nd.shuffle ? "true" : "false");
    shufBtn.title = nd.shuffle ? "Shuffle: ON" : "Shuffle: OFF";
  }

  updateSeekBar();

  const qWrap = el("nd-up-next");
  if (qWrap) {
    const items = nd.up_next || [];
    if (!items.length) {
      qWrap.innerHTML = `<div class="muted small" style="padding:6px 0;">Queue is empty</div>`;
    } else {
      const baseIdx = (nd.index ?? -1) + 1;
      qWrap.innerHTML = items
        .map(
          (s, i) => `
          <button type="button" class="ha-btn ha-btn-ghost" data-nd-play-idx="${baseIdx + i}"
            style="display:flex; justify-content:space-between; align-items:center; width:100%; text-align:left; padding:7px 10px; gap:8px;">
            <span style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">
              <strong>${esc(s.title)}</strong>
              <span class="muted small"> · ${esc(s.artist)}</span>
            </span>
            <span class="muted small" style="flex-shrink:0;">${fmtTime(s.duration)}</span>
          </button>`
        )
        .join("");
    }
  }
}

function updateSeekBar() {
  if (!state || seeking) return;
  const dur = Math.max(0, Number(state.duration_sec) || 0);
  let pos = Math.max(0, Number(state.position_sec) || 0);
  if (state.playback === "playing" && lastSyncAt) {
    pos += (Date.now() - lastSyncAt) / 1000;
  }
  if (dur > 0) pos = Math.min(pos, dur);

  const bar = el("nd-seek");
  if (bar) {
    bar.max = dur || 100;
    bar.value = pos;
    bar.disabled = dur === 0;
  }
  if (el("nd-time-cur")) el("nd-time-cur").textContent = fmtTime(pos);
  if (el("nd-time-dur")) el("nd-time-dur").textContent = fmtTime(dur);
}

function renderPlaylists(items) {
  const sel = el("nd-playlists");
  const playBtn = el("nd-play-playlist");
  if (!sel) return;
  const prevVal = sel.value;
  if (!items.length) {
    sel.innerHTML = `<option value="">No playlists found</option>`;
    if (playBtn) {
      playBtn.dataset.ndPlaylist = "";
      playBtn.disabled = true;
    }
    return;
  }
  sel.innerHTML = items
    .map((p) => `<option value="${esc(p.id)}">${esc(p.name)} (${p.songCount} tracks)</option>`)
    .join("");
  if (prevVal && items.some((p) => String(p.id) === String(prevVal))) {
    sel.value = prevVal;
  }
  if (playBtn) {
    playBtn.dataset.ndPlaylist = sel.value;
    playBtn.disabled = !sel.value;
  }
}

function renderSearchResults(songs) {
  const wrap = el("nd-search-results");
  if (!wrap) return;
  if (!songs.length) {
    wrap.innerHTML = `<div class="muted small" style="padding:6px 0;">No matching tracks</div>`;
    return;
  }
  wrap.innerHTML = songs
    .map(
      (s, i) => `
      <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; padding:6px 4px; border-bottom:1px solid rgba(255,255,255,0.06);">
        <div style="min-width:0; flex:1;">
          <div style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;"><strong>${esc(s.title)}</strong></div>
          <div class="muted small" style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${esc(s.artist)} · ${fmtTime(s.duration)}</div>
        </div>
        <div style="display:flex; gap:6px; flex-shrink:0;">
          <button type="button" class="ha-btn ha-btn-ghost" data-nd-qadd="${i}" style="padding:5px 9px; font-size:0.8rem;">+ Queue</button>
          <button type="button" class="ha-btn ha-btn-primary" data-nd-qplay="${i}" style="padding:5px 9px; font-size:0.8rem;">▶</button>
        </div>
      </div>`
    )
    .join("");
  wrap._songs = songs;
}

async function fetchState() {
  try {
    const [res, routeRes] = await Promise.all([
      apiGet("/api/navidrome/state"),
      apiGet("/api/audio/route").catch(() => null),
    ]);
    if (routeRes && routeRes.ok && routeRes.route) {
      ndAudioRoute = routeRes.route;
    }
    if (res && res.ok) renderState(res.navidrome);
  } catch (_) {}
}

async function fetchPlaylists(q = "") {
  try {
    const res = await apiGet(`/api/navidrome/playlists?q=${encodeURIComponent(q)}`);
    if (res && res.ok) {
      playlistsCache = res.playlists || [];
      renderPlaylists(playlistsCache);
    }
  } catch (_) {}
}

function startPolling() {
  stopPolling();
  fetchState();
  fetchPlaylists(el("nd-playlist-filter")?.value || "");
  pollTimer = setInterval(() => {
    if (modalIsOpen()) fetchState();
    else stopPolling();
  }, POLL_MS);
  tickTimer = setInterval(() => {
    if (modalIsOpen()) updateSeekBar();
  }, 1000);
}

function stopPolling() {
  if (pollTimer) clearInterval(pollTimer);
  if (tickTimer) clearInterval(tickTimer);
  pollTimer = null;
  tickTimer = null;
}

function bindEvents() {
  if (initialized) return;
  const modal = el("modal-navidrome");
  if (!modal) return;
  initialized = true;

  modal.addEventListener("click", async (e) => {
    const targetBtn = e.target.closest("[data-nd-target]");
    if (targetBtn) {
      const target = targetBtn.dataset.ndTarget;
      const res = await apiPost("/api/navidrome/target", { target });
      if (res && res.ok) renderState(res.navidrome);
      return;
    }

    const plBtn = e.target.closest("[data-nd-playlist]");
    if (plBtn) {
      const rInfo = getNavidromeRouteInfo();
      if (!rInfo.isRouted) return;
      const target = deriveNavidromeTarget(rInfo.targets) || state?.target || "zone2";
      const res = await apiPost("/api/navidrome/play/playlist", {
        playlist_id: plBtn.dataset.ndPlaylist,
        target,
      });
      if (res && res.ok) renderState(res.navidrome);
      return;
    }

    const idxBtn = e.target.closest("[data-nd-play-idx]");
    if (idxBtn) {
      if (!getNavidromeRouteInfo().isRouted) return;
      const res = await apiPost("/api/navidrome/play/index", {
        index: Number(idxBtn.dataset.ndPlayIdx),
      });
      if (res && res.ok) renderState(res.navidrome);
      return;
    }

    const addBtn = e.target.closest("[data-nd-qadd]");
    if (addBtn) {
      const songs = el("nd-search-results")?._songs || [];
      const song = songs[Number(addBtn.dataset.ndQadd)];
      if (!song) return;
      const res = await apiPost("/api/navidrome/queue/add", { song, play_now: false });
      if (res && res.ok) renderState(res.navidrome);
      return;
    }

    const playNowBtn = e.target.closest("[data-nd-qplay]");
    if (playNowBtn) {
      const songs = el("nd-search-results")?._songs || [];
      const song = songs[Number(playNowBtn.dataset.ndQplay)];
      if (!song) return;
      const res = await apiPost("/api/navidrome/queue/add", {
        song,
        play_now: true,
        target: state?.target || "zone2",
      });
      if (res && res.ok) renderState(res.navidrome);
      return;
    }
  });

  el("nd-btn-prev")?.addEventListener("click", async () => {
    const res = await apiPost("/api/navidrome/prev");
    if (res && res.ok) renderState(res.navidrome);
  });
  el("nd-btn-rew")?.addEventListener("click", async () => {
    const pos = Math.max(0, (Number(el("nd-seek")?.value) || 0) - 10);
    const res = await apiPost("/api/navidrome/seek", { position_sec: pos });
    if (res && res.ok) renderState(res.navidrome);
  });
  el("nd-btn-play")?.addEventListener("click", async () => {
    const url = state?.playback === "playing" ? "/api/navidrome/pause" : "/api/navidrome/resume";
    const res = await apiPost(url);
    if (res && res.ok) renderState(res.navidrome);
  });
  el("nd-btn-stop")?.addEventListener("click", async () => {
    const res = await apiPost("/api/navidrome/stop");
    if (res && res.ok) renderState(res.navidrome);
  });
  el("nd-btn-fwd")?.addEventListener("click", async () => {
    const dur = Number(state?.duration_sec) || 0;
    let pos = (Number(el("nd-seek")?.value) || 0) + 10;
    if (dur > 0) pos = Math.min(dur, pos);
    const res = await apiPost("/api/navidrome/seek", { position_sec: pos });
    if (res && res.ok) renderState(res.navidrome);
  });
  el("nd-btn-next")?.addEventListener("click", async () => {
    const res = await apiPost("/api/navidrome/next");
    if (res && res.ok) renderState(res.navidrome);
  });
  el("nd-btn-shuffle")?.addEventListener("click", async () => {
    const res = await apiPost("/api/navidrome/shuffle");
    if (res && res.ok) renderState(res.navidrome);
  });

  const seek = el("nd-seek");
  if (seek) {
    seek.addEventListener("input", () => {
      seeking = true;
      if (el("nd-time-cur")) el("nd-time-cur").textContent = fmtTime(seek.value);
    });
    seek.addEventListener("change", async () => {
      seeking = false;
      const res = await apiPost("/api/navidrome/seek", { position_sec: Number(seek.value) || 0 });
      if (res && res.ok) renderState(res.navidrome);
    });
  }

  el("nd-playlists")?.addEventListener("change", (e) => {
    const playBtn = el("nd-play-playlist");
    if (playBtn) {
      playBtn.dataset.ndPlaylist = e.target.value || "";
      playBtn.disabled = !e.target.value;
    }
  });

  el("nd-refresh-playlists")?.addEventListener("click", async () => {
    const btn = el("nd-refresh-playlists");
    if (btn) btn.disabled = true;
    try {
      await fetchPlaylists("");
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  el("nd-song-search")?.addEventListener("input", (e) => {
    clearTimeout(searchDebounce);
    const q = (e.target.value || "").trim();
    if (q.length < 2) {
      const wrap = el("nd-search-results");
      if (wrap) wrap.innerHTML = `<div class="muted small" style="padding:6px 0;">Type at least 2 characters to search…</div>`;
      return;
    }
    searchDebounce = setTimeout(async () => {
      const res = await apiGet(`/api/navidrome/search?q=${encodeURIComponent(q)}&limit=20`);
      if (res && res.ok) renderSearchResults(res.songs || []);
    }, 250);
  });

  // Watch modal hidden attribute so polling runs only while open
  const obs = new MutationObserver(() => {
    if (modalIsOpen()) startPolling();
    else stopPolling();
  });
  obs.observe(modal, { attributes: true, attributeFilter: ["hidden"] });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", bindEvents);
} else {
  bindEvents();
}
