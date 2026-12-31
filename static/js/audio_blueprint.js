const SVG_NS = "http://www.w3.org/2000/svg";

const SOURCES = [
  { id: "navidrome", label: "Navidrome Jukebox", sub: "FLAC + ReplayGain", y: 95,  yamInput: "server",    mcInput: "server" },
  { id: "spotify",   label: "Spotify Connect",   sub: "Stream",            y: 185, yamInput: "spotify",   mcInput: "spotify" },
  { id: "subwave",   label: "The Furry Groove",  sub: "SUB/WAVE Radio",    y: 275, yamInput: "net_radio", mcInput: "net_radio" },
  { id: "net_radio", label: "Internet Radio",    sub: "vTuner / NetRadio", y: 365, yamInput: "net_radio", mcInput: "net_radio" },
  { id: "firetv",    label: "Media Rm Firestick 4K",  sub: "HDMI",              y: 455, yamInput: "hdmi1",     mcInput: null },
  { id: "bartv",     label: "Bar TV (Kogan)",    sub: "Optical / ARC",     y: 545, yamInput: "audio1",    mcInput: null },
];

const HUB = { id: "rxv6a", label: "Yamaha RX-V6A", x: 470, y: 215, w: 260, h: 210 };

const ENDPOINTS = [
  { id: "main",  label: "Media Room (Main)",        sub: "5.1.2 Atmos", y: 145 },
  { id: "zone2", label: "Bar (Zone 2)", sub: "Outdoor Bar", y: 320 },
  { id: "mc20",  label: "Office (MC20)",       sub: "10.1.1.115",  y: 495 },
];

const SRC_X = 40, SRC_W = 240, SRC_H = 68;
const END_X = 890, END_W = 270, END_H = 104;

const pathsEl = document.getElementById("bp-paths");
const nodesEl = document.getElementById("bp-nodes");
const alertsEl = document.getElementById("bp-alerts");
const pillEl = document.getElementById("bp-live-pill");
const updatedEl = document.getElementById("bp-updated");
const refreshBtn = document.getElementById("bp-refresh-btn");
const patchBarEl = document.getElementById("bp-patch-bar");
const patchTextEl = document.getElementById("bp-patch-text");
const patchGoBtn = document.getElementById("bp-patch-go");
const patchCancelBtn = document.getElementById("bp-patch-cancel");
const mixerEl = document.getElementById("bp-mixer");
const routingOverlayEl = document.getElementById("bp-routing-overlay");
const routingMsgEl = document.getElementById("bp-routing-msg");

const jpBackdropEl = document.getElementById("bp-jukebox-prompt");
const jpTitleEl = document.getElementById("bp-jp-title");
const jpSubEl = document.getElementById("bp-jp-sub");
const jpStayBtn = document.getElementById("bp-jp-stay");
const jpOpenBtn = document.getElementById("bp-jp-open");
let jpTargetModal = null;

function showJukeboxPrompt(sourceId) {
  if (!jpBackdropEl) return;
  if (sourceId === "spotify") {
    jpTargetModal = "modal-spotify";
    if (jpTitleEl) jpTitleEl.textContent = "Open Spotify Jukebox?";
    if (jpSubEl) jpSubEl.textContent = "Route applied. Jump to the Spotify Jukebox to pick music and start playback?";
    if (jpOpenBtn) jpOpenBtn.textContent = "Open Spotify Jukebox";
  } else if (sourceId === "navidrome") {
    jpTargetModal = "modal-navidrome";
    if (jpTitleEl) jpTitleEl.textContent = "Open Navidrome Jukebox?";
    if (jpSubEl) jpSubEl.textContent = "Route applied. Jump to the Navidrome Jukebox to pick music and start playback?";
    if (jpOpenBtn) jpOpenBtn.textContent = "Open Navidrome Jukebox";
  } else if (sourceId === "net_radio") {
    jpTargetModal = "modal-radio";
    if (jpTitleEl) jpTitleEl.textContent = "Open Internet Radio?";
    if (jpSubEl) jpSubEl.textContent = "Route applied. Jump to Internet Radio to pick a station and start listening?";
    if (jpOpenBtn) jpOpenBtn.textContent = "Open Internet Radio";
  } else if (sourceId === "subwave") {
    jpTargetModal = "modal-subwave";
    if (jpTitleEl) jpTitleEl.textContent = "Open SUB/WAVE Radio?";
    if (jpSubEl) jpSubEl.textContent = "Route applied. Jump to SUB/WAVE Radio to start playback?";
    if (jpOpenBtn) jpOpenBtn.textContent = "Open SUB/WAVE Radio";
  } else {
    return;
  }
  jpBackdropEl.hidden = false;
}

if (jpStayBtn && jpBackdropEl) {
  jpStayBtn.addEventListener("click", () => { jpBackdropEl.hidden = true; });
  jpBackdropEl.addEventListener("click", (e) => {
    if (e.target === jpBackdropEl) jpBackdropEl.hidden = true;
  });
}
if (jpOpenBtn) {
  jpOpenBtn.addEventListener("click", () => {
    if (jpTargetModal) window.location.href = `/?open=${encodeURIComponent(jpTargetModal)}`;
  });
}


let lastModel = null;
let stagedSource = null;
const stagedTargets = new Set();
let applyingPatch = false;
let slidingZone = null;

function getCsrf() {
  const m = document.querySelector('meta[name="csrf-token"]');
  return m ? m.getAttribute("content") || "" : "";
}

async function safeGet(url) {
  try {
    const r = await fetch(url, { credentials: "same-origin", cache: "no-store" });
    if (!r.ok) return null;
    return await r.json();
  } catch {
    return null;
  }
}

async function safePost(url, body = {}) {
  const r = await fetch(url, {
    method: "POST",
    credentials: "same-origin",
    headers: {
      "Content-Type": "application/json",
      "X-CSRF-Token": getCsrf(),
    },
    body: JSON.stringify(body),
  });
  if (!r.ok) {
    const txt = await r.text().catch(() => "");
    throw new Error(`${url} -> ${r.status} ${txt.slice(0, 120)}`);
  }
  return r.json().catch(() => ({ ok: true }));
}

function el(tag, attrs = {}, text = null) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  if (text !== null) node.textContent = text;
  return node;
}

function curvePath(x1, y1, x2, y2) {
  const dx = Math.max(60, Math.abs(x2 - x1) * 0.45);
  return `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
}

let lastSavedRoute = null;

function classifyYamahaInput(inp, navState) {
  const v = String(inp || "").toLowerCase();
  if (!v) return null;
  if (v.includes("spotify")) return "spotify";
  if (v.includes("server") || v.includes("dlna")) {
    if (lastSavedRoute && lastSavedRoute.source === "subwave" && navState?.playback !== "playing") {
      return "subwave";
    }
    return "navidrome";
  }
  if (v.includes("net_radio") || v.includes("radio")) return "net_radio";
  if (v.startsWith("hdmi") || v.includes("fire")) return "firetv";
  if (v.includes("audio") || v.includes("tv") || v.includes("av")) return "bartv";
  return null;
}

function deriveModel(raw) {
  const yam = (raw.yamaha && raw.yamaha.yamaha) || {};
  const yamZones = yam.zones || {};
  const main = yamZones.main || yam.main || {};
  const z2 = yamZones.zone2 || yam.zone2 || {};
  const mc20 = (raw.mc20 && raw.mc20.mc20) || {};
  const nav = raw.navidrome || {};
  const spot = (raw.spotify && raw.spotify.spotify) || {};
  const bl = (raw.broadlink && raw.broadlink.assumed_state) || {};
  const fosiOn = Boolean(bl.fosi_amp && (bl.fosi_amp.power === true || bl.fosi_amp.power === "on"));
  const fosiInput = String((bl.fosi_amp && bl.fosi_amp.input) || "").toLowerCase();

  const mainOn = Boolean(main.on) || main.power === "on" || main.power === true;
  const z2On = Boolean(z2.on) || z2.power === "on" || z2.power === true;
  const mcOn = mc20.power === "on" || mc20.power === true;
  const mcLinked = Boolean(mc20.linked || mc20.input === "mc_link");
  const yamOnline = yam.online !== false && Object.keys(yam).length > 0;
  const mcOnline = mc20.online === true;

  const activeSources = new Set();
  const activeSrcToHub = new Set();
  const activeDirectMc20 = new Set();

  const mainSrc = mainOn ? classifyYamahaInput(main.input, nav) : null;
  const z2Src = z2On ? classifyYamahaInput(z2.input, nav) : null;
  if (mainSrc) { activeSources.add(mainSrc); activeSrcToHub.add(mainSrc); }
  if (z2Src)   { activeSources.add(z2Src);   activeSrcToHub.add(z2Src); }

  if (nav.playback === "playing") {
    activeSources.add("navidrome");
    if (nav.target === "mc20") activeDirectMc20.add("navidrome");
    else activeSrcToHub.add("navidrome");
  }

  if (mcOn && !mcLinked) {
    const mcSrc = classifyYamahaInput(mc20.input, nav);
    if (mcSrc) {
      activeSources.add(mcSrc);
      activeDirectMc20.add(mcSrc);
    }
  }

  const alerts = [];
  if (!yamOnline) alerts.push({ level: "error", text: "Yamaha RX-V6A is unreachable." });
  if (!mcOnline)  alerts.push({ level: "error", text: "MusicCast 20 (10.1.1.115) is offline." });
  if (z2On && !fosiOn) {
    alerts.push({
      level: "warn",
      text: "Zone 2 is ON, but Fosi HT4S bar amp is assumed OFF.",
      action: { label: "Mark Fosi ON", fosiPower: true },
    });
  }
  if (!z2On && fosiOn && fosiInput !== "optical") {
    alerts.push({
      level: "warn",
      text: "Fosi HT4S bar amp is assumed ON while Zone 2 is OFF.",
      action: { label: "Mark Fosi OFF", fosiPower: false },
    });
  }
  if (mainOn && main.mute) alerts.push({ level: "warn", text: "Media Room (Main) is muted." });
  if (z2On && z2.mute)     alerts.push({ level: "warn", text: "RX-V6A Zone 2 is muted." });
  if (mcOn && mc20.mute)   alerts.push({ level: "warn", text: "MusicCast 20 is muted." });

  const mcLinkedSrc = mcLinked
    ? (lastSavedRoute?.targets?.includes("mc20") && lastSavedRoute?.source
        ? lastSavedRoute.source
        : (z2Src || mainSrc))
    : null;

  return {
    yamOnline, main, z2, mainOn, z2On, fosiOn, fosiInput,
    mainSrc, z2Src, mcLinkedSrc,
    mc20, mcOn, mcOnline, mcLinked,
    nav, spot,
    activeSources, activeSrcToHub, activeDirectMc20,
    alerts,
  };
}

function updatePatchBar() {
  if (!stagedSource && stagedTargets.size === 0) {
    patchBarEl.hidden = true;
    return;
  }
  patchBarEl.hidden = false;
  const srcObj = SOURCES.find(s => s.id === stagedSource);
  const tgtNames = ENDPOINTS.filter(e => stagedTargets.has(e.id)).map(e => e.label);
  if (!srcObj) {
    patchTextEl.textContent = `Target${tgtNames.length > 1 ? "s" : ""}: ${tgtNames.join(" + ")} — now tap a Source.`;
    patchGoBtn.disabled = true;
  } else if (tgtNames.length === 0) {
    patchTextEl.textContent = `Source: ${srcObj.label} — now tap one or more Endpoints.`;
    patchGoBtn.disabled = true;
  } else {
    patchTextEl.textContent = `Route ${srcObj.label} → ${tgtNames.join(" + ")}`;
    patchGoBtn.disabled = applyingPatch;
  }
}

function toggleSource(id) {
  stagedSource = (stagedSource === id) ? null : id;
  updatePatchBar();
  if (lastModel) renderSvg(lastModel);
}

function toggleTarget(id) {
  if (stagedTargets.has(id)) stagedTargets.delete(id);
  else stagedTargets.add(id);
  updatePatchBar();
  if (lastModel) renderSvg(lastModel);
}

async function applyStagedPatch() {
  if (!stagedSource || stagedTargets.size === 0 || applyingPatch) return;
  const srcObj = SOURCES.find(s => s.id === stagedSource);
  if (!srcObj) return;

  applyingPatch = true;
  patchGoBtn.disabled = true;
  patchGoBtn.textContent = "Routing…";
  if (routingOverlayEl) {
    const tgtNames = ENDPOINTS.filter(e => stagedTargets.has(e.id)).map(e => e.label);
    if (routingMsgEl) routingMsgEl.textContent = `Routing ${srcObj.label} → ${tgtNames.join(" + ")}…`;
    routingOverlayEl.hidden = false;
  }

  const routedSource = stagedSource;
  let patchSucceeded = false;
  try {
    const wantsMain = stagedTargets.has("main");
    const wantsZ2 = stagedTargets.has("zone2");
    const wantsMc20 = stagedTargets.has("mc20");
    const wantsHub = wantsMain || wantsZ2;

    if (stagedSource === "navidrome") {
      let ndTarget = "zone2";
      if (wantsMain && wantsZ2 && wantsMc20) ndTarget = "all";
      else if (wantsZ2 && wantsMc20) ndTarget = "zone2+mc20";
      else if (wantsMc20 && !wantsHub) ndTarget = "mc20";
      else if (wantsMain && !wantsZ2) ndTarget = "main";

      if (ndTarget === "mc20") {
        await safePost("/api/yamaha/subwave/stop", { zone: "mc20" });
        await safePost("/api/mc20/unlink", {});
        await safePost("/api/mc20/power", { on: true });
        await safePost("/api/mc20/input", { input: "server" });
      } else {
        if (lastSavedRoute && lastSavedRoute.source === "subwave") {
          await safePost("/api/yamaha/subwave/stop", { zone: "yamaha" });
        }
        if (wantsMain) {
          await safePost("/api/yamaha/power", { zone: "main", on: true });
          await safePost("/api/yamaha/input", { zone: "main", input: "server" });
        }
        if (wantsZ2) {
          await safePost("/api/yamaha/power", { zone: "zone2", on: true });
          await safePost("/api/yamaha/input", { zone: "zone2", input: "server" });
        }
        if (wantsMc20) await safePost("/api/mc20/link", { zone: (wantsZ2 && !wantsMain) ? "zone2" : "main" });
      }
      await safePost("/api/navidrome/target", { target: ndTarget });
    } else if (stagedSource === "subwave") {
      if (wantsMc20 && !wantsHub) {
        await safePost("/api/yamaha/subwave/play", { zone: "mc20" });
      } else {
        const zone = (wantsMain && wantsZ2) ? "both" : (wantsZ2 ? "zone2" : "main");
        await safePost("/api/yamaha/subwave/play", { zone });
        if (wantsMc20) await safePost("/api/mc20/link", { zone: (wantsZ2 && !wantsMain) ? "zone2" : "main" });
      }
    } else {
      if (wantsMain && srcObj.yamInput) {
        await safePost("/api/yamaha/power", { zone: "main", on: true });
        await safePost("/api/yamaha/input", { zone: "main", input: srcObj.yamInput });
      }
      if (wantsZ2 && srcObj.yamInput) {
        await safePost("/api/yamaha/power", { zone: "zone2", on: true });
        await safePost("/api/yamaha/input", { zone: "zone2", input: srcObj.yamInput });
      }
      if (wantsMc20) {
        if (wantsHub || !srcObj.mcInput) {
          await safePost("/api/mc20/link", { zone: (wantsZ2 && !wantsMain) ? "zone2" : "main" });
        } else {
          await safePost("/api/mc20/unlink", {});
          await safePost("/api/mc20/power", { on: true });
          await safePost("/api/mc20/input", { input: srcObj.mcInput });
        }
      }
    }

    lastSavedRoute = { source: stagedSource, targets: [...stagedTargets] };
    await safePost("/api/audio/route", { source: stagedSource, targets: [...stagedTargets] }).catch(() => {});
    patchSucceeded = true;
    stagedSource = null;
    stagedTargets.clear();
  } catch (err) {
    alert(`Patch failed: ${err.message}`);
  } finally {
    await Promise.allSettled([
      safePost("/api/yamaha/refresh", {}),
      safePost("/api/mc20/refresh", {}),
    ]);
    await pollAll();
    applyingPatch = false;
    patchGoBtn.textContent = "Go";
    if (routingOverlayEl) routingOverlayEl.hidden = true;
    if (patchSucceeded && (routedSource === "spotify" || routedSource === "navidrome" || routedSource === "net_radio")) showJukeboxPrompt(routedSource);
    updatePatchBar();
  }
}

function renderAlerts(model) {
  if (!model.alerts.length) {
    alertsEl.hidden = true;
    alertsEl.innerHTML = "";
    pillEl.textContent = "All Systems Healthy";
    pillEl.className = "bp-pill bp-pill-live";
    return;
  }

  alertsEl.hidden = false;
  alertsEl.innerHTML = "";
  for (const a of model.alerts) {
    const chip = document.createElement("span");
    chip.className = `bp-alert-chip ${a.level === "warn" ? "warn" : ""}`;
    chip.append(document.createTextNode(a.text));
    if (a.action) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "bp-alert-btn";
      btn.textContent = a.action.label;
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        btn.textContent = "Syncing…";
        try {
          await safePost("/api/broadlink/state", { device: "fosi_amp", power: a.action.fosiPower });
          await pollAll();
        } catch (err) {
          alert(`Resync failed: ${err.message}`);
          btn.disabled = false;
          btn.textContent = a.action.label;
        }
      });
      chip.append(btn);
    }
    alertsEl.append(chip);
  }
  pillEl.textContent = `${model.alerts.length} Warning${model.alerts.length > 1 ? "s" : ""}`;
  pillEl.className = "bp-pill bp-pill-warn";
}

let lastSvgKey = "";

function renderSvg(model) {
  const svgKey = JSON.stringify({
    sSrc: stagedSource,
    sTgt: [...stagedTargets].sort(),
    aSrc: [...model.activeSources].sort(),
    aHub: [...model.activeSrcToHub].sort(),
    aMc:  [...model.activeDirectMc20].sort(),
    mainOn: model.mainOn,
    z2On: model.z2On,
    mcOn: model.mcOn,
    mcLinked: model.mcLinked,
    yamOnline: model.yamOnline,
    mcOnline: model.mcOnline,
    fosiOn: model.fosiOn,
    fosiInput: model.fosiInput,
    mainIn: model.main?.input || "",
    z2In: model.z2?.input || "",
    mcIn: model.mc20?.input || "",
    navPb: model.nav?.playback || "",
    spotTrack: model.spot?.track || "",
  });
  if (svgKey === lastSvgKey) return;
  lastSvgKey = svgKey;

  pathsEl.innerHTML = "";
  nodesEl.innerHTML = "";

  // 1. Source -> Hub wires
  for (const s of SOURCES) {
    const active = model.activeSrcToHub.has(s.id);
    const isStagedToHub = stagedSource === s.id && (stagedTargets.has("main") || stagedTargets.has("zone2"));
    const d = curvePath(SRC_X + SRC_W, s.y, HUB.x, HUB.y + HUB.h / 2);
    pathsEl.appendChild(el("path", {
      d,
      class: isStagedToHub ? "bp-wire bp-wire-staged" : (active ? `bp-wire bp-wire-active bp-src-${s.id}` : "bp-wire"),
    }));

    const isStagedDirectMc = stagedSource === s.id && stagedTargets.has("mc20") && !stagedTargets.has("main") && !stagedTargets.has("zone2");
    if (isStagedDirectMc || model.activeDirectMc20.has(s.id)) {
      const bypass = `M ${SRC_X + SRC_W} ${s.y} C 580 615, 720 615, ${END_X} 495`;
      pathsEl.appendChild(el("path", {
        d: bypass,
        class: isStagedDirectMc ? "bp-wire bp-wire-staged" : `bp-wire bp-wire-direct bp-src-${s.id}`,
      }));
    }
  }

  // 2. Hub -> Endpoint wires
  const epWires = [
    { id: "main",  y: 145, active: model.mainOn, src: model.mainSrc, problem: model.mainOn && model.main.mute },
    { id: "zone2", y: 320, active: model.z2On,   src: model.z2Src,   problem: (model.z2On && !model.fosiOn) || (model.z2On && model.z2.mute) },
    { id: "mc20",  y: 495, active: model.mcOn && model.mcLinked, src: model.mcLinkedSrc, problem: model.mcLinked && !model.mcOnline },
  ];
  for (const w of epWires) {
    const isStaged = Boolean(stagedSource) && stagedTargets.has(w.id) &&
      !(w.id === "mc20" && !stagedTargets.has("main") && !stagedTargets.has("zone2"));
    const hy = HUB.y + HUB.h / 2;
    const ey = Math.abs(w.y - hy) < 1 ? w.y + 0.5 : w.y;
    const d = curvePath(HUB.x + HUB.w, hy, END_X, ey);
    let cls = "bp-wire";
    if (isStaged) cls = "bp-wire bp-wire-staged";
    else if (w.problem) cls = "bp-wire bp-wire-problem";
    else if (w.active) cls = w.src ? `bp-wire bp-wire-active bp-src-${w.src}` : "bp-wire bp-wire-active";
    pathsEl.appendChild(el("path", { d, class: cls }));
  }

  // 3. Source nodes (clickable)
  for (const s of SOURCES) {
    const active = model.activeSources.has(s.id);
    const staged = stagedSource === s.id;
    const cls = `bp-node-clickable ${staged ? "bp-node-staged" : (active ? "bp-node-active" : "")}`;
    const g = el("g", { class: cls });
    g.addEventListener("click", () => toggleSource(s.id));
    g.appendChild(el("rect", { x: SRC_X, y: s.y - SRC_H / 2, width: SRC_W, height: SRC_H, class: "bp-node-rect" }));
    g.appendChild(el("circle", { cx: SRC_X + 18, cy: s.y - 8, r: 5, class: staged ? "bp-dot-staged" : (active ? "bp-dot-on" : "bp-dot-idle") }));
    g.appendChild(el("text", { x: SRC_X + 32, y: s.y - 4, class: "bp-node-title" }, s.label));
    let sub = s.sub;
    if (s.id === "navidrome" && model.nav.current && model.nav.playback === "playing") {
      sub = `${model.nav.current.title || "Playing"} (${model.nav.target || "—"})`;
    }
    g.appendChild(el("text", { x: SRC_X + 32, y: s.y + 16, class: "bp-node-sub" }, sub.slice(0, 30)));
    nodesEl.appendChild(g);
  }

  // 4. Center Hub (Yamaha RX-V6A)
  const hubStateCls = !model.yamOnline ? "bp-node-offline" : (model.mainOn || model.z2On ? "bp-node-active" : "");
  const hg = el("g", { class: hubStateCls });
  hg.appendChild(el("rect", { x: HUB.x, y: HUB.y, width: HUB.w, height: HUB.h, class: "bp-node-rect" }));
  hg.appendChild(el("circle", {
    cx: HUB.x + 22, cy: HUB.y + 28, r: 6,
    class: !model.yamOnline ? "bp-dot-offline" : (model.mainOn || model.z2On ? "bp-dot-on" : "bp-dot-idle"),
  }));
  hg.appendChild(el("text", { x: HUB.x + 38, y: HUB.y + 33, class: "bp-node-title" }, HUB.label));
  hg.appendChild(el("text", { x: HUB.x + 22, y: HUB.y + 62, class: "bp-node-sub" }, `Status: ${model.yamOnline ? "Online (10.1.1.142)" : "OFFLINE"}`));
  hg.appendChild(el("text", { x: HUB.x + 22, y: HUB.y + 94, class: "bp-node-sub" }, `Main: ${model.mainOn ? (model.main.input || "ON") : "Standby"}`));
  hg.appendChild(el("text", { x: HUB.x + 22, y: HUB.y + 122, class: "bp-node-sub" }, `Zone 2: ${model.z2On ? (model.z2.input || "ON") : "Standby"}`));
  hg.appendChild(el("text", { x: HUB.x + 22, y: HUB.y + 150, class: "bp-node-sub" }, `MC Link: ${model.mcLinked ? "Active → MC20" : "Unlinked"}`));
  hg.appendChild(el("text", { x: HUB.x + 22, y: HUB.y + 184, class: "bp-node-badge", fill: "#a78bfa" }, "LIVE PATCHBAY"));
  nodesEl.appendChild(hg);

  // 5. Endpoint nodes (clickable)
  const epData = [
    {
      ...ENDPOINTS[0],
      cls: stagedTargets.has("main") ? "bp-node-staged" : (!model.yamOnline ? "bp-node-offline" : (model.mainOn && model.main.mute ? "bp-node-problem" : (model.mainOn ? "bp-node-active" : ""))),
      dot: stagedTargets.has("main") ? "bp-dot-staged" : (!model.yamOnline ? "bp-dot-offline" : (model.mainOn ? (model.main.mute ? "bp-dot-warn" : "bp-dot-on") : "bp-dot-idle")),
      line1: model.mainOn ? `ON · Vol ${model.main.volume ?? "—"}${model.main.mute ? " (MUTED)" : ""}` : "Standby",
      line2: model.mainOn ? `Input: ${model.main.input || "—"}` : "5.1.2 Dolby Atmos",
    },
    (() => {
      const fosiOptical = !model.z2On && model.fosiOn && model.fosiInput === "optical";
      const fosiMismatch = (model.z2On && !model.fosiOn) || (!model.z2On && model.fosiOn && model.fosiInput !== "optical");
      return {
        ...ENDPOINTS[1],
        cls: stagedTargets.has("zone2") ? "bp-node-staged" : (fosiMismatch || (model.z2On && model.z2.mute) ? "bp-node-problem" : ((model.z2On || fosiOptical) ? "bp-node-active" : "")),
        dot: stagedTargets.has("zone2") ? "bp-dot-staged" : (fosiMismatch ? "bp-dot-warn" : ((model.z2On || fosiOptical) ? "bp-dot-on" : "bp-dot-idle")),
        line1: model.z2On ? `Z2 ON · Vol ${model.z2.volume ?? "—"}${model.z2.mute ? " (MUTED)" : ""}` : (fosiOptical ? "Bar TV (Optical)" : "Z2 Standby"),
        line2: fosiOptical ? "Fosi HT4S Amp: ON (Optical)" : `Fosi HT4S Amp: ${model.fosiOn ? "ON" : "OFF"}`,
      };
    })(),
    {
      ...ENDPOINTS[2],
      cls: stagedTargets.has("mc20") ? "bp-node-staged" : (!model.mcOnline ? "bp-node-offline" : (model.mcOn && model.mc20.mute ? "bp-node-problem" : (model.mcOn ? "bp-node-active" : ""))),
      dot: stagedTargets.has("mc20") ? "bp-dot-staged" : (!model.mcOnline ? "bp-dot-offline" : (model.mcOn ? (model.mc20.mute ? "bp-dot-warn" : "bp-dot-on") : "bp-dot-idle")),
      line1: !model.mcOnline ? "OFFLINE" : (model.mcOn ? `ON · Vol ${model.mc20.volume ?? "—"}${model.mc20.mute ? " (MUTED)" : ""}` : "Standby"),
      line2: model.mcLinked ? "Linked to RX-V6A" : (model.mcOn ? `Standalone: ${model.mc20.input || "—"}` : "10.1.1.115"),
    },
  ];

  for (const ep of epData) {
    const g = el("g", { class: `bp-node-clickable ${ep.cls}` });
    g.addEventListener("click", () => toggleTarget(ep.id));
    g.appendChild(el("rect", { x: END_X, y: ep.y - END_H / 2, width: END_W, height: END_H, class: "bp-node-rect" }));
    g.appendChild(el("circle", { cx: END_X + 20, cy: ep.y - 22, r: 5.5, class: ep.dot }));
    g.appendChild(el("text", { x: END_X + 34, y: ep.y - 17, class: "bp-node-title" }, ep.label));
    g.appendChild(el("text", { x: END_X + 20, y: ep.y + 8, class: "bp-node-sub" }, ep.line1));
    g.appendChild(el("text", { x: END_X + 20, y: ep.y + 30, class: "bp-node-sub" }, ep.line2));
    nodesEl.appendChild(g);
  }
}

function renderMixer(model) {
  if (slidingZone) return; // Don't clobber slider while user is dragging
  const zones = [
    {
      id: "main", name: "Media Room (Main)", on: model.mainOn, muted: Boolean(model.main.mute),
      vol: Number(model.main.volume ?? 0), max: Number(model.main.max_volume ?? 161), step: 4,
      powerFn: () => safePost("/api/yamaha/power", { zone: "main", on: !model.mainOn }),
      muteFn:  () => safePost("/api/yamaha/mute",  { zone: "main", muted: !model.main.mute }),
      volFn:   (v) => safePost("/api/yamaha/volume", { zone: "main", level: v }),
    },
    {
      id: "zone2", name: "Bar (Zone 2)", on: model.z2On, muted: Boolean(model.z2.mute),
      vol: Number(model.z2.volume ?? 0), max: Number(model.z2.max_volume ?? 161), step: 4,
      powerFn: () => safePost("/api/yamaha/power", { zone: "zone2", on: !model.z2On }),
      muteFn:  () => safePost("/api/yamaha/mute",  { zone: "zone2", muted: !model.z2.mute }),
      volFn:   (v) => safePost("/api/yamaha/volume", { zone: "zone2", level: v }),
    },
    {
      id: "mc20", name: "Office (MC20)", on: model.mcOn, muted: Boolean(model.mc20.mute),
      vol: Number(model.mc20.volume ?? 0), max: Number(model.mc20.max_volume ?? 60), step: 2,
      powerFn: () => safePost("/api/mc20/power", { on: !model.mcOn }),
      muteFn:  () => safePost("/api/mc20/mute",  { muted: !model.mc20.mute }),
      volFn:   (v) => safePost("/api/mc20/volume", { level: v }),
    },
  ];

  mixerEl.innerHTML = "";
  for (const z of zones) {
    const card = document.createElement("div");
    card.className = `bp-mix-card ${z.on ? "is-on" : ""}`;

    const head = document.createElement("div");
    head.className = "bp-mix-head";
    const name = document.createElement("span");
    name.className = "bp-mix-name";
    name.textContent = z.name;

    const btns = document.createElement("div");
    btns.className = "bp-mix-btns";

    const pwrBtn = document.createElement("button");
    pwrBtn.type = "button";
    pwrBtn.className = `bp-mix-btn ${z.on ? "on" : ""}`;
    pwrBtn.textContent = z.on ? "ON" : "OFF";
    pwrBtn.addEventListener("click", async () => {
      pwrBtn.disabled = true;
      try { await z.powerFn(); await pollAll(); } catch (e) { alert(e.message); pwrBtn.disabled = false; }
    });

    const muteBtn = document.createElement("button");
    muteBtn.type = "button";
    muteBtn.className = `bp-mix-btn ${z.muted ? "muted" : ""}`;
    muteBtn.textContent = z.muted ? "Muted" : "Mute";
    muteBtn.addEventListener("click", async () => {
      muteBtn.disabled = true;
      try { await z.muteFn(); await pollAll(); } catch (e) { alert(e.message); muteBtn.disabled = false; }
    });

    btns.append(pwrBtn, muteBtn);
    head.append(name, btns);

    const row = document.createElement("div");
    row.className = "bp-mix-vol-row";

    const downBtn = document.createElement("button");
    downBtn.type = "button";
    downBtn.className = "bp-vol-btn";
    downBtn.setAttribute("aria-label", `${z.name} volume down`);
    downBtn.textContent = "−";

    const volLabel = document.createElement("span");
    volLabel.className = "bp-mix-vol";
    volLabel.textContent = String(z.vol);

    const upBtn = document.createElement("button");
    upBtn.type = "button";
    upBtn.className = "bp-vol-btn";
    upBtn.setAttribute("aria-label", `${z.name} volume up`);
    upBtn.textContent = "+";

    const stepVol = async (delta) => {
      const next = Math.max(0, Math.min(z.max, Number(volLabel.textContent) + delta));
      volLabel.textContent = String(next);
      downBtn.disabled = true;
      upBtn.disabled = true;
      try {
        await z.volFn(next);
        await pollAll();
      } catch (e) {
        alert(e.message);
        downBtn.disabled = false;
        upBtn.disabled = false;
      }
    };

    downBtn.addEventListener("click", () => stepVol(-z.step));
    upBtn.addEventListener("click", () => stepVol(z.step));

    row.append(downBtn, volLabel, upBtn);
    card.append(head, row);
    mixerEl.append(card);
  }
}

async function pollAll() {
  try {
    const rr = await fetch("/api/audio/route", { credentials: "same-origin", cache: "no-store" });
    if (rr.ok) {
      const rd = await rr.json();
      if (rd && rd.route) lastSavedRoute = rd.route;
    }
  } catch {}
  const [yamaha, mc20, navidrome, spotify, broadlink] = await Promise.all([
    safeGet("/api/yamaha"),
    safeGet("/api/mc20"),
    safeGet("/api/navidrome/state"),
    Promise.resolve({}), // Never poll Spotify Web API from /audio
    safeGet("/api/broadlink/state"),
  ]);
  lastModel = deriveModel({ yamaha, mc20, navidrome, spotify, broadlink });
  renderAlerts(lastModel);
  renderSvg(lastModel);
  renderMixer(lastModel);
  updatedEl.textContent = `Updated: ${new Date().toLocaleTimeString()}`;
}

patchGoBtn.addEventListener("click", applyStagedPatch);
patchCancelBtn.addEventListener("click", () => {
  stagedSource = null;
  stagedTargets.clear();
  updatePatchBar();
  if (lastModel) renderSvg(lastModel);
});
refreshBtn.addEventListener("click", pollAll);
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") pollAll();
});
window.addEventListener("online", pollAll);

pollAll();
window.setInterval(pollAll, 5000);
