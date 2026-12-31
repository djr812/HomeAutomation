// Scene Studio — Full Widescreen CRUD + All Devices + Live Logic Tester
const $ = (sel) => document.querySelector(sel);
const escHtml = (s) =>
  String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function apiJson(method, url, body = undefined) {
  const opts = { method, headers: { "Content-Type": "application/json" } };
  if (body !== undefined) opts.body = JSON.stringify(body);
  const res = await fetch(url, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok && !data.error) data.error = `HTTP ${res.status}`;
  return data;
}

let toastTimer = null;
function showToast(msg) {
  const el = $("#ss-toast");
  if (!el) return;
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, 3200);
}

let allScenes = [];
let acPresets = [];
let allPlugs = []; // [{ slug, label }]
let dtvChannels = [];
let libFilter = "all";
let editingSlug = null;
let isReadOnly = false;
let plugStates = {}; // slug -> "unchanged" | "on" | "off"

function slugify(label) {
  return String(label || "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .slice(0, 48) || "custom_scene";
}

function hsvToCss(h, s1000, v1000) {
  const s = s1000 / 1000;
  const v = v1000 / 1000;
  const c = v * s;
  const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
  const m = v - c;
  let r = 0, g = 0, b = 0;
  if (h < 60) [r, g, b] = [c, x, 0];
  else if (h < 120) [r, g, b] = [x, c, 0];
  else if (h < 180) [r, g, b] = [0, c, x];
  else if (h < 240) [r, g, b] = [0, x, c];
  else if (h < 300) [r, g, b] = [x, 0, c];
  else [r, g, b] = [c, 0, x];
  return `rgb(${Math.round((r + m) * 255)}, ${Math.round((g + m) * 255)}, ${Math.round((b + m) * 255)})`;
}

function readFormPayload() {
  const plugs_on = [];
  const plugs_off = [];
  for (const [slug, st] of Object.entries(plugStates)) {
    if (st === "on") plugs_on.push(slug);
    else if (st === "off") plugs_off.push(slug);
  }
  const bartv_action = $("#f-bartv-action").value || null;
  const ac_action = $("#f-ac-action").value || "unchanged";
  return {
    label: $("#f-label").value.trim(),
    description: $("#f-description").value.trim(),
    category: $("#f-category").value || "custom",
    pinned: $("#f-pinned").checked,
    mutes_lightning: $("#f-mutes-lightning").checked,
    google_enabled: $("#f-google-enabled").checked,
    bar_mode: $("#f-bar-mode").value,
    brightness: Number($("#f-bar-bri").value),
    colour_temp: Number($("#f-bar-temp").value),
    bar_hue: Number($("#f-bar-hue").value),
    bar_sat: Number($("#f-bar-sat").value),
    bar_val: Number($("#f-bar-val").value),
    pool_table_mode: $("#f-pt-mode").value,
    pool_table_brightness: Number($("#f-pt-bri").value),
    pool_table_temp: Number($("#f-pt-temp").value),
    front_door_mode: $("#f-front-door").value,
    plugs_on,
    plugs_off,
    bartv_action,
    bartv_channel: bartv_action === "dtv" ? ($("#f-bartv-channel").value || null) : null,
    yamaha_action: $("#f-yamaha-action").value || null,
    yamaha_zone: $("#f-yamaha-zone").value || "zone2",
    fosi_action: $("#f-fosi-action").value,
    undercounter_led: $("#f-undercounter-led").value,
    bar_fans_action: $("#f-bar-fans").value,
    bar_floor_fans_action: $("#f-bar-floor-fans").value,
    media_fans_action: $("#f-media-fans").value,
    ac_action,
    ac_preset: ac_action === "preset" ? ($("#f-ac-preset").value || null) : null,
    ac_mode: ac_action === "manual" ? $("#f-ac-mode").value : null,
    ac_temp: ac_action === "manual" ? Number($("#f-ac-temp").value) : null,
  };
}

function runLogicTester() {
  const cfg = readFormPayload();
  const errors = [];
  const warnings = [];
  const plan = [];

  if (!isReadOnly && !cfg.label) {
    errors.push("Scene Name is required before saving.");
  }

  // Build execution plan
  if (cfg.bar_mode === "off") plan.push("Bar Downlights → Off");
  else if (cfg.bar_mode === "white") plan.push(`Bar Downlights → White (${Math.round(cfg.brightness / 10)}%, temp ${cfg.colour_temp})`);
  else if (cfg.bar_mode === "colour") plan.push(`Bar Downlights → Colour (H:${cfg.bar_hue}° B:${Math.round(cfg.bar_val / 10)}%)`);

  if (cfg.pool_table_mode === "off") plan.push("Pool Table Lights → Off");
  else if (cfg.pool_table_mode === "white") plan.push(`Pool Table Lights → White (${Math.round(cfg.pool_table_brightness / 10)}%)`);

  if (cfg.front_door_mode !== "unchanged") plan.push(`Front Door Light → ${cfg.front_door_mode.toUpperCase()}`);
  if (cfg.plugs_on.length) plan.push(`Plugs ON → ${cfg.plugs_on.join(", ")}`);
  if (cfg.plugs_off.length) plan.push(`Plugs OFF → ${cfg.plugs_off.join(", ")}`);

  if (cfg.bartv_action) {
    plan.push(cfg.bartv_action === "dtv" && cfg.bartv_channel ? `Bar TV → DTV Ch ${cfg.bartv_channel}` : `Bar TV → ${cfg.bartv_action}`);
  }
  if (cfg.yamaha_action) plan.push(`Yamaha (${cfg.yamaha_zone}) → ${cfg.yamaha_action}`);
  if (cfg.fosi_action !== "unchanged") plan.push(`Fosi HT4S Amp → ${cfg.fosi_action.toUpperCase()}`);
  if (cfg.undercounter_led !== "unchanged") plan.push(`Undercounter LED → ${cfg.undercounter_led.toUpperCase()}`);
  if (cfg.bar_fans_action !== "unchanged") plan.push(`Bar Ceiling Fans → ${cfg.bar_fans_action.toUpperCase()}`);
  if (cfg.bar_floor_fans_action !== "unchanged") plan.push(`Bar Floor Fans → ${cfg.bar_floor_fans_action.toUpperCase()}`);
  if (cfg.media_fans_action !== "unchanged") plan.push(`Media Ceiling Fans → ${cfg.media_fans_action.toUpperCase()}`);

  if (cfg.ac_action === "off") plan.push("Media Room A/C → Off");
  else if (cfg.ac_action === "preset") plan.push(`Media Room A/C → Preset (${cfg.ac_preset || "none"})`);
  else if (cfg.ac_action === "manual") plan.push(`Media Room A/C → ${cfg.ac_mode?.toUpperCase()} ${cfg.ac_temp}°C`);

  if (cfg.mutes_lightning) plan.push("Lightning Chaser → Muted");

  // Contradiction & feasibility checks
  if (plan.length === 0) {
    errors.push("No device actions configured — change at least one device from 'Leave Unchanged'.");
  }
  if (cfg.bartv_action === "dtv" && !cfg.bartv_channel) {
    warnings.push("Bar TV is set to DTV, but no channel is selected (it will just switch to the last DTV channel).");
  }
  if (cfg.ac_action === "preset" && !cfg.ac_preset) {
    errors.push("Media Room A/C is set to 'Run Saved Preset', but no preset is selected.");
  }
  if (
    (cfg.yamaha_action === "play_subwave" || cfg.yamaha_action === "play_spotify_liked") &&
    (cfg.yamaha_zone === "zone2" || cfg.yamaha_zone === "both") &&
    cfg.fosi_action === "off"
  ) {
    errors.push("Contradiction: Yamaha is playing to Zone 2 (Bar), but Fosi HT4S Amp is set to Power Off.");
  }
  if (
    (cfg.yamaha_action === "play_subwave" || cfg.yamaha_action === "play_spotify_liked") &&
    (cfg.yamaha_zone === "zone2" || cfg.yamaha_zone === "both") &&
    cfg.fosi_action === "opt"
  ) {
    warnings.push("Audio mismatch: Yamaha Zone 2 feeds Fosi RCA, but Fosi HT4S is set to Optical (Bar TV).");
  }
  if (cfg.bartv_action === "off" && cfg.fosi_action === "opt") {
    warnings.push("Bar TV is set to Off, while Fosi HT4S is set to Optical (Bar TV audio).");
  }
  if (cfg.plugs_off.some((s) => s === "plug_01" || s === "plug_02" || /xmas|christmas/i.test(s))) {
    warnings.push("Heads up: This scene turns off a Christmas lights smart plug.");
  }

  // Render Logic Tester UI
  const badge = $("#ss-logic-badge");
  const issuesEl = $("#ss-logic-issues");
  const planEl = $("#ss-plan-list");

  if (errors.length) {
    badge.className = "ss-badge ss-badge-err";
    badge.textContent = `${errors.length} Error${errors.length > 1 ? "s" : ""}`;
  } else if (warnings.length) {
    badge.className = "ss-badge ss-badge-warn";
    badge.textContent = `${warnings.length} Warning${warnings.length > 1 ? "s" : ""}`;
  } else {
    badge.className = "ss-badge ss-badge-ok";
    badge.textContent = "All Clear";
  }

  const issueHtml = [
    ...errors.map((e) => `<div class="ss-issue ss-issue-err">⛔ ${escHtml(e)}</div>`),
    ...warnings.map((w) => `<div class="ss-issue ss-issue-warn">⚠️ ${escHtml(w)}</div>`),
  ];
  if (!issueHtml.length) {
    issueHtml.push(`<div class="ss-issue ss-issue-ok">✅ Scene logic looks valid and ready to test.</div>`);
  }
  issuesEl.innerHTML = issueHtml.join("");

  planEl.innerHTML = plan.length
    ? plan.map((item) => `<li>${escHtml(item)}</li>`).join("")
    : `<li class="muted">No actions selected yet.</li>`;

  // Update webhook URL preview
  const whBox = $("#ss-webhook-box");
  const whUrl = $("#ss-webhook-url");
  if (cfg.google_enabled) {
    const slug = editingSlug || slugify(cfg.label);
    whBox.hidden = false;
    whUrl.textContent = `${window.location.origin}/api/webhook/scene/${slug}`;
  } else {
    whBox.hidden = true;
  }

  $("#ss-btn-preview").disabled = errors.length > 0 && !(errors.length === 1 && !cfg.label);
  $("#ss-btn-save").disabled = isReadOnly || errors.length > 0;
}

function syncDynamicVisibility() {
  const barMode = $("#f-bar-mode").value;
  $("#f-bar-white-wrap").hidden = barMode !== "white";
  $("#f-bar-colour-wrap").hidden = barMode !== "colour";
  $("#v-bar-bri").textContent = `${Math.round(Number($("#f-bar-bri").value) / 10)}%`;
  $("#v-bar-temp").textContent = $("#f-bar-temp").value;
  $("#v-bar-hue").textContent = `${$("#f-bar-hue").value}°`;
  $("#v-bar-sat").textContent = `${Math.round(Number($("#f-bar-sat").value) / 10)}%`;
  $("#v-bar-val").textContent = `${Math.round(Number($("#f-bar-val").value) / 10)}%`;
  $("#f-bar-swatch").style.background = hsvToCss(
    Number($("#f-bar-hue").value),
    Number($("#f-bar-sat").value),
    Number($("#f-bar-val").value)
  );

  $("#f-pt-white-wrap").hidden = $("#f-pt-mode").value !== "white";
  $("#v-pt-bri").textContent = `${Math.round(Number($("#f-pt-bri").value) / 10)}%`;
  $("#v-pt-temp").textContent = $("#f-pt-temp").value;

  $("#f-dtv-ch-wrap").hidden = $("#f-bartv-action").value !== "dtv";

  const acAct = $("#f-ac-action").value;
  $("#f-ac-preset-wrap").hidden = acAct !== "preset";
  $("#f-ac-manual-wrap").hidden = acAct !== "manual";
  $("#v-ac-temp").textContent = `${$("#f-ac-temp").value}°C`;

  runLogicTester();
}

function renderPlugPills() {
  const grid = $("#f-plugs-grid");
  if (!allPlugs.length) {
    grid.innerHTML = `<span class="small muted">No smart plugs detected.</span>`;
    return;
  }
  grid.innerHTML = allPlugs.map((p) => {
    const st = plugStates[p.slug] || "unchanged";
    const cls = st === "on" ? "is-on" : st === "off" ? "is-off" : "";
    const prefix = st === "on" ? "● ON · " : st === "off" ? "○ OFF · " : "";
    return `<button type="button" class="ss-plug-pill ${cls}" data-plug-slug="${escHtml(p.slug)}" ${isReadOnly ? "disabled" : ""}>${prefix}${escHtml(p.label)}</button>`;
  }).join("");
}

function setFormReadOnly(ro) {
  isReadOnly = ro;
  $("#ss-readonly-banner").hidden = !ro;
  $("#ss-editor-form").querySelectorAll("input, select").forEach((el) => {
    el.disabled = ro;
  });
  renderPlugPills();
}

function resetForm() {
  editingSlug = null;
  setFormReadOnly(false);
  $("#ss-mode-pill").textContent = "New Custom Scene";
  $("#ss-btn-save").textContent = "💾 Save Custom Scene";
  $("#ss-btn-delete").hidden = true;

  $("#f-label").value = "";
  $("#f-description").value = "";
  $("#f-category").value = "custom";
  $("#f-pinned").checked = false;
  $("#f-mutes-lightning").checked = false;
  $("#f-google-enabled").checked = false;

  $("#f-bar-mode").value = "unchanged";
  $("#f-bar-bri").value = 500;
  $("#f-bar-temp").value = 300;
  $("#f-bar-hue").value = 0;
  $("#f-bar-sat").value = 1000;
  $("#f-bar-val").value = 1000;

  $("#f-pt-mode").value = "unchanged";
  $("#f-pt-bri").value = 500;
  $("#f-pt-temp").value = 300;
  $("#f-front-door").value = "unchanged";

  plugStates = {};
  renderPlugPills();

  $("#f-bartv-action").value = "";
  $("#f-bartv-channel").value = "";
  $("#f-yamaha-action").value = "";
  $("#f-yamaha-zone").value = "zone2";
  $("#f-fosi-action").value = "unchanged";
  $("#f-undercounter-led").value = "unchanged";
  $("#f-bar-fans").value = "unchanged";
  $("#f-bar-floor-fans").value = "unchanged";
  $("#f-media-fans").value = "unchanged";
  $("#f-ac-action").value = "unchanged";
  $("#f-ac-preset").value = "";
  $("#f-ac-mode").value = "cool";
  $("#f-ac-temp").value = 23;

  renderLibrary();
  syncDynamicVisibility();
}

function loadSceneIntoEditor(scene, { duplicate = false } = {}) {
  const cfg = scene.config || {};
  const ro = !duplicate && !scene.custom;
  editingSlug = duplicate || !scene.custom ? null : scene.slug;
  setFormReadOnly(ro);

  $("#ss-mode-pill").textContent = duplicate
    ? `Duplicating: ${scene.label}`
    : ro
      ? `Built-in (Read-Only): ${scene.label}`
      : `Editing: ${scene.label}`;
  $("#ss-btn-save").textContent = editingSlug ? "💾 Update Custom Scene" : "💾 Save Custom Scene";
  $("#ss-btn-delete").hidden = !editingSlug;

  $("#f-label").value = duplicate ? `${scene.label} (Copy)` : (scene.label || "");
  $("#f-description").value = scene.description || "";
  $("#f-category").value = duplicate ? "custom" : (scene.category || "custom");
  $("#f-pinned").checked = Boolean(scene.pinned);
  $("#f-mutes-lightning").checked = Boolean(scene.mutes_lightning);
  $("#f-google-enabled").checked = duplicate ? false : Boolean(scene.google_enabled);

  $("#f-bar-mode").value = cfg.bar_mode || "unchanged";
  $("#f-bar-bri").value = cfg.brightness ?? 500;
  $("#f-bar-temp").value = cfg.colour_temp ?? 300;
  $("#f-bar-hue").value = cfg.bar_hue ?? 0;
  $("#f-bar-sat").value = cfg.bar_sat ?? 1000;
  $("#f-bar-val").value = cfg.bar_val ?? 1000;

  $("#f-pt-mode").value = cfg.pool_table_mode || "unchanged";
  $("#f-pt-bri").value = cfg.pool_table_brightness ?? 500;
  $("#f-pt-temp").value = cfg.pool_table_temp ?? 300;
  $("#f-front-door").value = cfg.front_door_mode || "unchanged";

  plugStates = {};
  (cfg.plugs_on || []).forEach((s) => { plugStates[s] = "on"; });
  (cfg.plugs_off || []).forEach((s) => { plugStates[s] = "off"; });
  renderPlugPills();

  $("#f-bartv-action").value = cfg.bartv_action || "";
  $("#f-bartv-channel").value = cfg.bartv_channel || "";
  $("#f-yamaha-action").value = cfg.yamaha_action || "";
  $("#f-yamaha-zone").value = cfg.yamaha_zone || "zone2";
  $("#f-fosi-action").value = cfg.fosi_action || "unchanged";
  $("#f-undercounter-led").value = cfg.undercounter_led || "unchanged";
  $("#f-bar-fans").value = cfg.bar_fans_action || "unchanged";
  $("#f-bar-floor-fans").value = cfg.bar_floor_fans_action || "unchanged";
  $("#f-media-fans").value = cfg.media_fans_action || "unchanged";
  $("#f-ac-action").value = cfg.ac_action || "unchanged";
  $("#f-ac-preset").value = cfg.ac_preset || "";
  $("#f-ac-mode").value = cfg.ac_mode || "cool";
  $("#f-ac-temp").value = cfg.ac_temp ?? 23;

  renderLibrary();
  syncDynamicVisibility();
}

function renderLibrary() {
  const q = ($("#ss-lib-search").value || "").trim().toLowerCase();
  const filtered = allScenes.filter((s) => {
    if (libFilter === "custom" && !s.custom) return false;
    if (libFilter === "builtin" && s.custom) return false;
    if (libFilter === "google" && !s.google_enabled) return false;
    if (q && !`${s.label} ${s.slug} ${s.description}`.toLowerCase().includes(q)) return false;
    return true;
  });

  $("#ss-lib-count").textContent = `${filtered.length} / ${allScenes.length}`;
  const list = $("#ss-lib-list");
  if (!filtered.length) {
    list.innerHTML = `<div class="small muted" style="padding:10px;">No matching scenes.</div>`;
    return;
  }

  list.innerHTML = filtered.map((s) => {
    const selected = editingSlug === s.slug;
    return `
      <div class="ss-lib-item${selected ? " is-selected" : ""}" data-scene-slug="${escHtml(s.slug)}">
        <div class="ss-lib-item-top">
          <span class="ss-lib-name">${escHtml(s.label)}</span>
          <div class="ss-lib-badges">
            <span class="ss-tag ${s.custom ? "ss-tag-custom" : "ss-tag-builtin"}">${s.custom ? "Custom" : "Built-in"}</span>
            ${s.google_enabled ? `<span class="ss-tag ss-tag-google">🎙️</span>` : ""}
          </div>
        </div>
        <div class="small muted" style="font-size:0.74rem; line-height:1.25;">${escHtml(s.description || s.slug)}</div>
        <div class="ss-lib-actions">
          <button type="button" class="ha-btn ha-btn-ghost" data-act="run" data-slug="${escHtml(s.slug)}">▶ Run</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-act="edit" data-slug="${escHtml(s.slug)}">${s.custom ? "✏️ Edit" : "👁 Inspect"}</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-act="dup" data-slug="${escHtml(s.slug)}">📋 Dup</button>
          ${s.custom ? `<button type="button" class="ha-btn ha-btn-ghost ss-btn-danger" data-act="del" data-slug="${escHtml(s.slug)}">🗑</button>` : ""}
        </div>
      </div>
    `;
  }).join("");
}

async function loadAllData() {
  try {
    const [scenesRes, stateRes, dtvRes] = await Promise.all([
      apiJson("GET", "/api/scenes"),
      apiJson("GET", "/api/state").catch(() => ({})),
      apiJson("GET", "/api/bartv/dtv/guide").catch(() => ({})),
    ]);

    const scenesSlice = Array.isArray(scenesRes?.scenes)
      ? scenesRes
      : (scenesRes?.scenes && typeof scenesRes.scenes === "object" ? scenesRes.scenes : scenesRes);
    allScenes = Array.isArray(scenesSlice?.scenes) ? scenesSlice.scenes : [];
    acPresets = Array.isArray(scenesSlice?.ac_presets) ? scenesSlice.ac_presets : [];

    // Populate A/C presets dropdown
    const acSel = $("#f-ac-preset");
    const curAc = acSel.value;
    acSel.innerHTML = `<option value="">— Select preset —</option>` +
      acPresets.map((p) => `<option value="${escHtml(p.slug)}">${escHtml(p.label)}</option>`).join("");
    acSel.value = curAc;

    // Populate DTV channels dropdown
    dtvChannels = dtvRes.channels || [];
    const dtvSel = $("#f-bartv-channel");
    const curCh = dtvSel.value;
    dtvSel.innerHTML = `<option value="">— Pick a channel —</option>` +
      dtvChannels.map((c) => `<option value="${escHtml(c.channel)}">${escHtml(c.channel)} · ${escHtml(c.name)}</option>`).join("");
    dtvSel.value = curCh;

    // Populate smart plugs list
    const stateSlice = stateRes?.state && typeof stateRes.state === "object" ? stateRes.state : stateRes;
    const plugsRaw = stateSlice?.plugs?.plugs || stateSlice?.plugs || [];
    if (Array.isArray(plugsRaw)) {
      allPlugs = plugsRaw.map((p) => ({ slug: p.slug || p.id, label: p.label || p.name || p.slug })).filter((p) => p.slug);
    } else if (typeof plugsRaw === "object" && plugsRaw !== null) {
      allPlugs = Object.entries(plugsRaw).map(([slug, p]) => ({ slug, label: (p && (p.label || p.name)) || slug }));
    }

    renderPlugPills();
    renderLibrary();
    syncDynamicVisibility();
  } catch (err) {
    showToast(`Failed to load data: ${err.message}`);
  }
}

// --- Event Wiring ---
$("#ss-editor-form").addEventListener("input", syncDynamicVisibility);
$("#ss-editor-form").addEventListener("change", syncDynamicVisibility);

$("#f-plugs-grid").addEventListener("click", (e) => {
  if (isReadOnly) return;
  const btn = e.target.closest("[data-plug-slug]");
  if (!btn) return;
  const slug = btn.getAttribute("data-plug-slug");
  const cur = plugStates[slug] || "unchanged";
  plugStates[slug] = cur === "unchanged" ? "on" : cur === "on" ? "off" : "unchanged";
  renderPlugPills();
  runLogicTester();
});

$("#ss-lib-search").addEventListener("input", renderLibrary);
$("#ss-lib-tabs").addEventListener("click", (e) => {
  const tab = e.target.closest("[data-lib-filter]");
  if (!tab) return;
  libFilter = tab.getAttribute("data-lib-filter");
  $("#ss-lib-tabs").querySelectorAll(".ss-tab").forEach((t) => t.classList.toggle("is-active", t === tab));
  renderLibrary();
});

$("#ss-lib-list").addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-act]");
  if (!btn) return;
  const act = btn.getAttribute("data-act");
  const slug = btn.getAttribute("data-slug");
  const scene = allScenes.find((s) => s.slug === slug);
  if (!scene) return;

  if (act === "run") {
    showToast(`Running ${scene.label}…`);
    const res = await apiJson("POST", `/api/scenes/${encodeURIComponent(slug)}`, {});
    showToast(res.ok ? `Ran ${scene.label}` : `Error: ${res.error || "Failed"}`);
  } else if (act === "edit") {
    loadSceneIntoEditor(scene, { duplicate: false });
  } else if (act === "dup") {
    loadSceneIntoEditor(scene, { duplicate: true });
    showToast(`Duplicated "${scene.label}" — edit and save as a new custom scene.`);
  } else if (act === "del") {
    if (!confirm(`Delete custom scene "${scene.label}"?`)) return;
    const res = await apiJson("DELETE", `/api/scenes/custom/${encodeURIComponent(slug)}`);
    if (res.ok) {
      showToast(`Deleted "${scene.label}"`);
      if (editingSlug === slug) resetForm();
      await loadAllData();
    } else {
      showToast(`Delete failed: ${res.error || "Unknown error"}`);
    }
  }
});

$("#ss-btn-new").addEventListener("click", resetForm);
$("#ss-btn-reset").addEventListener("click", resetForm);
$("#ss-btn-refresh").addEventListener("click", loadAllData);

$("#ss-btn-clone-banner").addEventListener("click", () => {
  const curName = $("#f-label").value;
  const scene = allScenes.find((s) => s.label === curName);
  if (scene) loadSceneIntoEditor(scene, { duplicate: true });
});

$("#ss-btn-copy-webhook").addEventListener("click", async () => {
  const url = $("#ss-webhook-url").textContent;
  try {
    await navigator.clipboard.writeText(url);
    showToast("Webhook URL copied!");
  } catch (_) {
    showToast(url);
  }
});

$("#ss-btn-preview").addEventListener("click", async () => {
  const payload = readFormPayload();
  if (!payload.label) payload.label = "Preview";
  showToast("Running live preview…");
  const res = await apiJson("POST", "/api/scenes/custom/preview", payload);
  showToast(res.ok ? "Live preview complete!" : `Preview warnings: ${JSON.stringify(res.errors || res.error)}`);
});

$("#ss-btn-save").addEventListener("click", async () => {
  if (isReadOnly) return;
  const payload = readFormPayload();
  const res = editingSlug
    ? await apiJson("PUT", `/api/scenes/custom/${encodeURIComponent(editingSlug)}`, payload)
    : await apiJson("POST", "/api/scenes/custom", payload);
  if (res.ok) {
    showToast(editingSlug ? `Updated "${payload.label}"` : `Saved "${payload.label}"`);
    await loadAllData();
    const saved = allScenes.find((s) => s.slug === (res.scene?.slug || editingSlug));
    if (saved) loadSceneIntoEditor(saved, { duplicate: false });
  } else {
    showToast(`Save failed: ${res.error || "Unknown error"}`);
  }
});

$("#ss-btn-delete").addEventListener("click", async () => {
  if (!editingSlug) return;
  const label = $("#f-label").value || editingSlug;
  if (!confirm(`Delete custom scene "${label}"?`)) return;
  const res = await apiJson("DELETE", `/api/scenes/custom/${encodeURIComponent(editingSlug)}`);
  if (res.ok) {
    showToast(`Deleted "${label}"`);
    resetForm();
    await loadAllData();
  } else {
    showToast(`Delete failed: ${res.error || "Unknown error"}`);
  }
});

loadAllData();
