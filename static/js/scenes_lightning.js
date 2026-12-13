// Hybrid Scenes card (pinned everyday row + popup library modal) and Lightning Chaser sub-panel.

import {
  createEl,
  debounce,
  formatBrisbaneTime,
  showToast,
} from "./api.js?v=1";

const PROFILE_ORDER = ["close", "mid", "far"];
const CONFIGURABLE_MOODS = new Set(["servery_focus", "late_night", "match_night"]);

const SKIP_LABELS = {
  out_of_range: "Strike out of range",
  lights_off: "Bar lights are off",
  muted_in_darts: "Muted during Darts mode",
  cooldown: "Cooldown active",
  disabled: "Lightning chaser disabled",
  already_running: "Sweep already running",
  no_online_bulbs: "No online bar bulbs",
  effect_busy: "Bar scene effect is running",
};

const DEFAULT_SPEED_OPTIONS = [
  { value: "slow", label: "Slow" },
  { value: "med", label: "Med" },
  { value: "fast", label: "Fast" },
];

const DEFAULT_SERVERY_VARIANTS = [
  { value: "amber", label: "Warm amber" },
  { value: "blue", label: "Deep blue" },
];

const DEFAULT_LATE_NIGHT_VARIANTS = [
  { value: "amber", label: "Warm amber" },
  { value: "taper", label: "Corner taper" },
  { value: "indigo", label: "Deep indigo" },
];

const DEFAULT_MATCH_PALETTES = [
  { value: "maroon_blue_gold", label: "Maroon \u00b7 Blue \u00b7 Gold", supports_seasonal_plugs: false },
  { value: "maroon_gold", label: "Maroon & Gold", supports_seasonal_plugs: false },
  { value: "green_gold", label: "Green & Gold", supports_seasonal_plugs: false },
  { value: "festive", label: "Festive (Xmas)", supports_seasonal_plugs: true },
];

const DEFAULT_CELEBRATE_VARIANTS = [
  { value: "180", label: "180 Burst" },
  { value: "goal", label: "Goal / Try" },
];

const PALETTE_SWATCHES = {
  maroon_blue_gold: ["#881337", "#2563eb", "#f59e0b"],
  maroon_gold: ["#881337", "#f59e0b", "#881337"],
  green_gold: ["#16a34a", "#f59e0b", "#16a34a"],
  festive: ["#dc2626", "#f59e0b", "#16a34a"],
};

const SERVERY_SWATCHES = {
  amber: ["#fff1d6", "#fb923c", "#ea580c"],
  blue: ["#fff1d6", "#3b82f6", "#1d4ed8"],
};

const LATE_NIGHT_SWATCHES = {
  amber: ["#b45309", "#92400e", "#78350f"],
  taper: ["#78350f", "#d97706", "#78350f"],
  indigo: ["#4338ca", "#312e81", "#1e1b4b"],
};

const BG_V_MAX = 1000;

function formatProfileName(profile) {
  if (!profile) {
    return "Sweep";
  }
  return String(profile).charAt(0).toUpperCase() + String(profile).slice(1);
}

function formatSkipReason(reason) {
  if (!reason) {
    return "Skipped";
  }
  return SKIP_LABELS[reason] || String(reason).replaceAll("_", " ");
}

function formatBgValue(val) {
  const num = Math.max(0, Math.round(Number(val) || 0));
  const pct = Math.max(0, Math.min(100, Math.round((num / BG_V_MAX) * 100)));
  return `${num} (${pct}%)`;
}

function formatSweepDuration(ms) {
  const num = Number(ms);
  if (!Number.isFinite(num) || num <= 0) {
    return "";
  }
  return num >= 1000 ? `${(num / 1000).toFixed(1)}s` : `${Math.round(num)} ms`;
}

function formatErrorValue(value) {
  if (value === null || value === undefined) {
    return "";
  }
  if (typeof value === "object") {
    return Object.entries(value)
      .map(([k, v]) => `${k}: ${v}`)
      .join(", ");
  }
  return String(value);
}

function findOptionLabel(options, value, fallback) {
  const hit = (options || []).find((item) => item.value === value);
  return hit ? hit.label : fallback || value || "";
}

function buildSwatches(colours) {
  if (!Array.isArray(colours) || colours.length === 0) {
    return null;
  }
  return createEl(
    "span",
    { className: "scene-swatches", "aria-hidden": "true" },
    colours.map((hex) => {
      const dot = createEl("span", { className: "scene-swatch-dot" });
      dot.style.backgroundColor = hex;
      return dot;
    })
  );
}

function getSceneSwatches(slug, selections) {
  if (slug === "servery_focus") {
    return SERVERY_SWATCHES[selections.servery_focus] || SERVERY_SWATCHES.amber;
  }
  if (slug === "warm_chill") {
    return ["#fde68a", "#fbbf24", "#f59e0b"];
  }
  if (slug === "movie_dim") {
    return ["#9a5b25", "#7c4316", "#5e300d"];
  }
  if (slug === "late_night") {
    return LATE_NIGHT_SWATCHES[selections.late_night] || LATE_NIGHT_SWATCHES.amber;
  }
  if (slug === "match_night") {
    return PALETTE_SWATCHES[selections.match_night] || PALETTE_SWATCHES.maroon_blue_gold;
  }
  if (slug === "fireplace") {
    return ["#c2410c", "#ea580c", "#fbbf24"];
  }
  if (slug === "party") {
    return ["#ec4899", "#38bdf8", "#a855f7", "#22c55e"];
  }
  return null;
}

function buildPulseDot() {
  return createEl("span", { className: "scene-live-dot", "aria-hidden": "true" });
}

export function mountScenesAndLightning(dashboard) {
  // ── Scenes state, pinned bar & popup modal ────────────────────────────────
  const scenesContainer = document.getElementById("scenes-body");
  let latestScenes = null;
  let includeAircon = false;
  let includeSeasonalPlugs = false;
  let activeSceneRequest = null;
  let focusedMoodSlug = null;
  let pendingLoopSpeed = null;

  let modalEl = null;
  let modalStatusPill = null;
  let modalBody = null;
  let modalStopBtn = null;
  let backdropPointerDown = false;

  function getSceneLabel(slice, slug) {
    const match = (slice?.scenes || []).find((item) => item.slug === slug);
    return match ? match.label : formatProfileName(slug);
  }

  function getOptions(slice) {
    const opts = slice?.options || {};
    return {
      speeds: Array.isArray(opts.speeds) && opts.speeds.length ? opts.speeds : DEFAULT_SPEED_OPTIONS,
      servery: Array.isArray(opts.servery_variants) && opts.servery_variants.length
        ? opts.servery_variants
        : DEFAULT_SERVERY_VARIANTS,
      lateNight: Array.isArray(opts.late_night_variants) && opts.late_night_variants.length
        ? opts.late_night_variants
        : DEFAULT_LATE_NIGHT_VARIANTS,
      palettes: Array.isArray(opts.match_night_palettes) && opts.match_night_palettes.length
        ? opts.match_night_palettes
        : DEFAULT_MATCH_PALETTES,
      celebrate: Array.isArray(opts.celebrate_variants) && opts.celebrate_variants.length
        ? opts.celebrate_variants
        : DEFAULT_CELEBRATE_VARIANTS,
    };
  }

  function getSelections(slice) {
    const sel = slice?.selections || {};
    return {
      servery_focus: sel.servery_focus || "amber",
      late_night: sel.late_night || "amber",
      match_night: sel.match_night || "maroon_blue_gold",
      celebrate: sel.celebrate || "180",
    };
  }

  function getActiveSubtitle(slice, slug) {
    const opts = getOptions(slice);
    const sel = getSelections(slice);
    if (slug === "servery_focus") {
      return findOptionLabel(opts.servery, sel.servery_focus, "Warm amber");
    }
    if (slug === "late_night") {
      return findOptionLabel(opts.lateNight, sel.late_night, "Warm amber");
    }
    if (slug === "match_night") {
      return findOptionLabel(opts.palettes, sel.match_night, "Maroon \u00b7 Blue \u00b7 Gold");
    }
    if (slice?.effect?.mode === "loop" && slice.effect.active_effect === slug) {
      return slice.effect.speed_label || formatProfileName(slice.effect.speed || "med");
    }
    return "";
  }

  function refreshSceneViews() {
    const full = dashboard.getState();
    const slice = full?.scenes || latestScenes;
    if (slice) {
      renderScenes(slice, full);
    }
  }

  function syncBusyDisabled() {
    const busy = activeSceneRequest !== null;
    if (scenesContainer) {
      for (const btn of scenesContainer.querySelectorAll("button[data-scene-action]")) {
        btn.disabled = busy;
      }
    }
    if (modalEl && modalEl.open) {
      for (const btn of modalEl.querySelectorAll("button[data-scene-action]")) {
        btn.disabled = busy;
      }
    }
  }

  function closeScenesModal() {
    if (!modalEl) {
      return;
    }
    if (typeof modalEl.close === "function" && modalEl.open) {
      modalEl.close();
    } else {
      modalEl.removeAttribute("open");
      document.body.classList.remove("ha-modal-open");
    }
  }

  function ensureModalDom() {
    if (modalEl) {
      return;
    }
    modalStatusPill = createEl("span", { className: "ha-pill ha-pill-muted", text: "Idle" });
    const closeIconBtn = createEl("button", {
      type: "button",
      className: "ha-btn scene-modal-close",
      "aria-label": "Close lighting scenes",
      text: "\u00d7",
    });
    closeIconBtn.addEventListener("click", closeScenesModal);

    const header = createEl(
      "div",
      { className: "scene-modal-head" },
      createEl(
        "div",
        { className: "scene-modal-title-wrap" },
        createEl("h2", { className: "scene-modal-title", id: "scene-modal-heading", text: "Lighting Scenes" }),
        modalStatusPill
      ),
      closeIconBtn
    );

    modalBody = createEl("div", { className: "scene-modal-body" });

    modalStopBtn = createEl("button", {
      type: "button",
      className: "ha-btn scene-btn-danger scene-modal-stop",
      text: "Stop & restore",
      hidden: true,
      dataset: { sceneAction: "stop" },
    });
    modalStopBtn.addEventListener("click", () => stopActiveEffect(modalStopBtn));

    const doneBtn = createEl("button", {
      type: "button",
      className: "ha-btn ha-btn-primary scene-modal-done",
      text: "Done",
    });
    doneBtn.addEventListener("click", closeScenesModal);

    const footer = createEl("div", { className: "scene-modal-foot" }, modalStopBtn, doneBtn);
    const shell = createEl("div", { className: "scene-modal-shell" }, header, modalBody, footer);

    modalEl = createEl(
      "dialog",
      {
        id: "scenes-library-modal",
        className: "scene-modal",
        "aria-labelledby": "scene-modal-heading",
      },
      shell
    );

    modalEl.addEventListener("pointerdown", (event) => {
      backdropPointerDown = event.target === modalEl;
    });
    modalEl.addEventListener("click", (event) => {
      if (backdropPointerDown && event.target === modalEl) {
        closeScenesModal();
      }
      backdropPointerDown = false;
    });
    modalEl.addEventListener("close", () => {
      backdropPointerDown = false;
      document.body.classList.remove("ha-modal-open");
    });

    document.body.append(modalEl);
  }

  function openScenesModal() {
    ensureModalDom();
    if (latestScenes) {
      if (!focusedMoodSlug && CONFIGURABLE_MOODS.has(latestScenes.active_scene)) {
        focusedMoodSlug = latestScenes.active_scene;
      }
      renderModal(latestScenes);
    }
    if (!modalEl.open) {
      if (typeof modalEl.showModal === "function") {
        modalEl.showModal();
      } else {
        modalEl.setAttribute("open", "");
      }
      document.body.classList.add("ha-modal-open");
    }
  }

  async function stopActiveEffect(button) {
    if (activeSceneRequest !== null) {
      return;
    }
    activeSceneRequest = "stop";
    syncBusyDisabled();
    try {
      const res = await dashboard.sendCommand(
        "/api/scenes/stop",
        { restore: true },
        { domain: "scenes", button }
      );
      if (!res) {
        return;
      }
      const label = res.effect ? getSceneLabel(latestScenes, res.effect) : "Effect";
      if (res.stopped && res.restored) {
        showToast(`Stopped ${label} and restored previous lights.`, "ok");
      } else if (res.stopped) {
        showToast(`Stopped ${label}.`, "info");
      } else {
        showToast("No animated lighting effect is running.", "info");
      }
    } finally {
      activeSceneRequest = null;
      refreshSceneViews();
    }
  }

  async function handleSpeedSelect(speedValue, button) {
    const effect = latestScenes?.effect;
    const isLoopRunning = effect?.mode === "loop" && Boolean(effect?.active_effect);
    if (!isLoopRunning) {
      pendingLoopSpeed = speedValue;
      refreshSceneViews();
      return;
    }
    if (effect.speed === speedValue || activeSceneRequest !== null) {
      return;
    }
    pendingLoopSpeed = speedValue;
    activeSceneRequest = `speed:${speedValue}`;
    syncBusyDisabled();
    try {
      const res = await dashboard.sendCommand(
        "/api/scenes/speed",
        { speed: speedValue, effect: effect.active_effect },
        { domain: "scenes", button }
      );
      if (!res) {
        return;
      }
      const speedLabel = findOptionLabel(getOptions(latestScenes).speeds, speedValue, speedValue);
      const effectLabel = getSceneLabel(latestScenes, effect.active_effect);
      showToast(`${effectLabel} speed set to ${speedLabel}.`, "ok");
    } finally {
      activeSceneRequest = null;
      refreshSceneViews();
    }
  }

  async function triggerScene(scene, button, extraBody = {}) {
    if (!scene || activeSceneRequest !== null) {
      return;
    }
    const isLoop = scene.kind === "loop";
    const isBurst = scene.kind === "burst";

    if (CONFIGURABLE_MOODS.has(scene.slug)) {
      focusedMoodSlug = scene.slug;
    }

    const withAircon = Boolean(scene.supports_include_aircon && includeAircon);
    const body = { ...extraBody };
    if (scene.supports_include_aircon) {
      body.include_aircon = withAircon;
    }
    if (isLoop && !body.speed && pendingLoopSpeed) {
      body.speed = pendingLoopSpeed;
    }
    if (
      scene.slug === "match_night" &&
      body.include_seasonal_plugs === undefined &&
      (body.palette || getSelections(latestScenes).match_night) === "festive"
    ) {
      body.include_seasonal_plugs = Boolean(includeSeasonalPlugs);
    }

    activeSceneRequest = scene.slug;
    syncBusyDisabled();
    try {
      if (isLoop || isBurst) {
        const result = await dashboard.sendCommand(
          `/api/scenes/${encodeURIComponent(scene.slug)}`,
          body,
          { domain: "scenes", button, allowStatuses: [409] }
        );
        if (!result) {
          return;
        }
        const data = result.data && typeof result.data === "object" ? result.data : result;
        if (!result.ok) {
          const msg = data.error || formatSkipReason(data.reason) || `Could not start ${scene.label}.`;
          showToast(msg, "warn");
          return;
        }
        if (isLoop) {
          pendingLoopSpeed = null;
          const speedLabel = findOptionLabel(getOptions(latestScenes).speeds, data.speed, data.speed || "Med");
          if (data.updated) {
            showToast(`${scene.label} speed set to ${speedLabel}.`, "ok");
          } else {
            showToast(`${scene.label} started (${speedLabel}). Tap again or Stop to restore.`, "ok");
          }
        } else {
          const variantLabel = findOptionLabel(getOptions(latestScenes).celebrate, data.variant, data.variant);
          if (data.queued_in_loop) {
            showToast(`Celebrate: ${variantLabel} — loop will resume after.`, "ok");
          } else {
            showToast(`Celebrate: ${variantLabel} triggered.`, "ok");
          }
        }
        return;
      }

      const res = await dashboard.sendCommand(
        `/api/scenes/${encodeURIComponent(scene.slug)}`,
        body,
        { domain: "scenes", button }
      );
      if (!res) {
        return;
      }
      if (withAircon) {
        includeAircon = false;
      }

      const errors = res.errors && typeof res.errors === "object" ? Object.keys(res.errors) : [];
      if (errors.length > 0) {
        showToast(`Scene "${scene.label}" completed with issues (${errors.join(", ")}).`, "warn");
      } else if (withAircon) {
        showToast(`${scene.label} activated (including Living/Media Room A/C).`, "ok");
      } else if (res.seasonal_group) {
        const palLabel = findOptionLabel(getOptions(latestScenes).palettes, res.palette, "Festive");
        showToast(`${palLabel} activated (seasonal plugs turned on).`, "ok");
      } else if (scene.slug === "match_night" && res.palette) {
        const palLabel = findOptionLabel(getOptions(latestScenes).palettes, res.palette, scene.label);
        showToast(`Match Night: ${palLabel} activated.`, "ok");
      } else if (scene.slug === "servery_focus" && res.variant) {
        const varLabel = findOptionLabel(getOptions(latestScenes).servery, res.variant, res.variant);
        showToast(`Servery Focus (${varLabel}) activated.`, "ok");
      } else if (scene.slug === "late_night" && res.variant) {
        const varLabel = findOptionLabel(getOptions(latestScenes).lateNight, res.variant, res.variant);
        showToast(`Late Night (${varLabel}) activated.`, "ok");
      } else {
        showToast(`Scene "${scene.label}" activated.`, "ok");
      }
    } finally {
      activeSceneRequest = null;
      refreshSceneViews();
    }
  }

  function buildSpeedChips(slice, compact = false) {
    const opts = getOptions(slice);
    const effect = slice?.effect || {};
    const loopRunning = effect.mode === "loop" && Boolean(effect.active_effect);
    const activeSpeed = loopRunning ? (effect.speed || "med") : (pendingLoopSpeed || effect.speed || "med");
    const busy = activeSceneRequest !== null;

    const group = createEl("div", {
      className: compact ? "scene-chip-row scene-chip-row-compact" : "scene-chip-row",
      role: "group",
      "aria-label": "Animation speed",
    });
    for (const opt of opts.speeds) {
      const selected = activeSpeed === opt.value;
      const chip = createEl("button", {
        type: "button",
        className: `ha-btn scene-chip${selected ? " is-selected" : ""}`,
        "aria-pressed": selected ? "true" : "false",
        disabled: busy,
        text: opt.label,
        dataset: { sceneAction: `speed-${opt.value}` },
      });
      chip.addEventListener("click", () => handleSpeedSelect(opt.value, chip));
      group.append(chip);
    }
    return group;
  }

  function buildMoodOptionsPanel(slice, moodScenes) {
    const targetSlug = CONFIGURABLE_MOODS.has(focusedMoodSlug)
      ? focusedMoodSlug
      : (CONFIGURABLE_MOODS.has(slice.active_scene) ? slice.active_scene : null);
    if (!targetSlug) {
      return null;
    }
    const scene = moodScenes.find((item) => item.slug === targetSlug);
    if (!scene) {
      return null;
    }
    const opts = getOptions(slice);
    const sel = getSelections(slice);
    const busy = activeSceneRequest !== null;

    let headingText = "";
    let items = [];
    let currentVal = "";
    let bodyKey = "variant";
    let swatchMap = null;

    if (targetSlug === "servery_focus") {
      headingText = "Bar 5\u20137 accent";
      items = opts.servery;
      currentVal = sel.servery_focus;
      bodyKey = "variant";
      swatchMap = SERVERY_SWATCHES;
    } else if (targetSlug === "late_night") {
      headingText = "Late Night look";
      items = opts.lateNight;
      currentVal = sel.late_night;
      bodyKey = "variant";
      swatchMap = LATE_NIGHT_SWATCHES;
    } else if (targetSlug === "match_night") {
      headingText = "Match Night palette";
      items = opts.palettes;
      currentVal = sel.match_night;
      bodyKey = "palette";
      swatchMap = PALETTE_SWATCHES;
    }

    const chips = createEl("div", { className: "scene-chip-row", role: "group", "aria-label": headingText });
    for (const item of items) {
      const selected = currentVal === item.value;
      const chip = createEl(
        "button",
        {
          type: "button",
          className: `ha-btn scene-chip${selected ? " is-selected" : ""}`,
          "aria-pressed": selected ? "true" : "false",
          disabled: busy,
          dataset: { sceneAction: `opt-${targetSlug}-${item.value}` },
        },
        swatchMap ? buildSwatches(swatchMap[item.value]) : null,
        createEl("span", { text: item.label })
      );
      chip.addEventListener("click", () => {
        const extra = { [bodyKey]: item.value };
        if (targetSlug === "match_night") {
          extra.include_seasonal_plugs = Boolean(item.supports_seasonal_plugs && includeSeasonalPlugs);
        }
        triggerScene(scene, chip, extra);
      });
      chips.append(chip);
    }

    const panelChildren = [
      createEl("div", { className: "scene-options-label", text: headingText }),
      chips,
    ];

    if (targetSlug === "match_night" && currentVal === "festive") {
      const seasonalCheck = createEl("input", {
        type: "checkbox",
        id: "scene-include-seasonal",
        checked: includeSeasonalPlugs,
        disabled: busy,
      });
      seasonalCheck.addEventListener("change", () => {
        includeSeasonalPlugs = seasonalCheck.checked;
        if (includeSeasonalPlugs && slice.active_scene === "match_night" && currentVal === "festive") {
          triggerScene(scene, null, { palette: "festive", include_seasonal_plugs: true });
        } else {
          refreshSceneViews();
        }
      });
      panelChildren.push(
        createEl(
          "div",
          { className: "scene-seasonal-row" },
          createEl(
            "label",
            { className: "ha-check-label scenes-ac-opt", for: "scene-include-seasonal" },
            seasonalCheck,
            createEl("span", { text: "Also turn on Outside Christmas Lights & Xmas Tree" })
          ),
          createEl("span", {
            className: "muted small scene-seasonal-hint",
            text: "Unchecking leaves plugs as they are.",
          })
        )
      );
    }

    return createEl("div", { className: "scene-options-box" }, panelChildren);
  }

  function renderModal(slice) {
    if (!modalEl || !modalBody || !slice) {
      return;
    }
    const prevScroll = modalBody.scrollTop;
    const list = Array.isArray(slice.scenes) ? slice.scenes : [];
    const opts = getOptions(slice);
    const sel = getSelections(slice);
    const effect = slice.effect || {};
    const loopRunning = effect.mode === "loop" && Boolean(effect.active_effect);
    const burstRunning = Boolean(effect.burst_active);
    const anyEffectRunning = loopRunning || burstRunning || Boolean(effect.running);
    const busy = activeSceneRequest !== null;

    if (burstRunning) {
      const vLabel = findOptionLabel(opts.celebrate, effect.burst_variant, "Burst");
      modalStatusPill.replaceChildren(buildPulseDot(), createEl("span", { text: `Celebrate \u00b7 ${vLabel}` }));
      modalStatusPill.className = "ha-pill ha-pill-accent scene-pill-live";
    } else if (loopRunning) {
      const eLabel = getSceneLabel(slice, effect.active_effect);
      const sLabel = effect.speed_label || formatProfileName(effect.speed || "med");
      modalStatusPill.replaceChildren(buildPulseDot(), createEl("span", { text: `${eLabel} \u00b7 ${sLabel}` }));
      modalStatusPill.className = "ha-pill ha-pill-accent scene-pill-live";
    } else if (slice.active_scene) {
      modalStatusPill.textContent = getSceneLabel(slice, slice.active_scene);
      modalStatusPill.className = "ha-pill ha-pill-accent";
    } else {
      modalStatusPill.textContent = "Custom / Idle";
      modalStatusPill.className = "ha-pill ha-pill-muted";
    }

    modalStopBtn.hidden = !anyEffectRunning;
    modalStopBtn.disabled = busy;

    const moodScenes = list.filter((s) => !s.pinned && s.kind === "static");
    const loopScenes = list.filter((s) => s.kind === "loop");
    const celebrateScene = list.find((s) => s.kind === "burst");

    const sections = [];

    if (moodScenes.length > 0) {
      const moodGrid = createEl("div", { className: "scene-modal-grid" });
      for (const scene of moodScenes) {
        const isActive = slice.active_scene === scene.slug;
        const isConfigurable = CONFIGURABLE_MOODS.has(scene.slug);
        const sub = isConfigurable ? getActiveSubtitle(slice, scene.slug) : "";
        const btn = createEl(
          "button",
          {
            type: "button",
            className: `ha-btn scene-btn scene-modal-tile${isActive ? " is-active" : ""}`,
            "aria-pressed": isActive ? "true" : "false",
            disabled: busy,
            dataset: { scene: scene.slug, sceneAction: scene.slug },
          },
          createEl(
            "span",
            { className: "scene-btn-top" },
            createEl("span", { className: "scene-btn-label", text: scene.label }),
            buildSwatches(getSceneSwatches(scene.slug, sel))
          ),
          createEl("span", {
            className: "scene-btn-desc",
            text: sub ? `${sub} \u2014 ${scene.description}` : (scene.description || ""),
          })
        );
        btn.addEventListener("click", () => triggerScene(scene, btn));
        moodGrid.append(btn);
      }

      const moodOptions = buildMoodOptionsPanel(slice, moodScenes);
      sections.push(
        createEl(
          "section",
          { className: "scene-modal-section", "aria-label": "Mood scenes" },
          createEl("h3", { className: "scene-modal-heading", text: "Moods" }),
          moodGrid,
          moodOptions
        )
      );
    }

    if (loopScenes.length > 0) {
      const loopGrid = createEl("div", { className: "scene-modal-grid scene-modal-grid-2" });
      for (const scene of loopScenes) {
        const isRunningThis = loopRunning && effect.active_effect === scene.slug;
        const badge = isRunningThis
          ? createEl(
              "span",
              { className: "scene-btn-badge scene-badge-live" },
              buildPulseDot(),
              createEl("span", { text: "Tap to stop" })
            )
          : buildSwatches(getSceneSwatches(scene.slug, sel));

        const btn = createEl(
          "button",
          {
            type: "button",
            className: `ha-btn scene-btn scene-modal-tile${isRunningThis ? " is-active" : ""}`,
            "aria-pressed": isRunningThis ? "true" : "false",
            disabled: busy,
            dataset: { scene: scene.slug, sceneAction: scene.slug },
          },
          createEl(
            "span",
            { className: "scene-btn-top" },
            createEl("span", { className: "scene-btn-label", text: scene.label }),
            badge
          ),
          createEl("span", { className: "scene-btn-desc", text: scene.description || "" })
        );
        btn.addEventListener("click", () => {
          if (isRunningThis) {
            stopActiveEffect(btn);
          } else {
            triggerScene(scene, btn);
          }
        });
        loopGrid.append(btn);
      }

      const speedBar = createEl(
        "div",
        { className: "scene-speed-bar" },
        createEl("span", { className: "scene-options-label", text: "Speed" }),
        buildSpeedChips(slice, false)
      );

      sections.push(
        createEl(
          "section",
          { className: "scene-modal-section", "aria-label": "Animated loops" },
          createEl("h3", { className: "scene-modal-heading", text: "Animated loops" }),
          loopGrid,
          speedBar,
          createEl("p", {
            className: "muted small scene-modal-note",
            text: "Automated lightning sweeps pause while a loop runs. Tap the active loop again or Stop & restore to return to previous lighting.",
          })
        )
      );
    }

    if (celebrateScene) {
      const activePalLabel = findOptionLabel(opts.palettes, sel.match_night, "Maroon \u00b7 Blue \u00b7 Gold");
      const burstRow = createEl("div", { className: "scene-modal-grid scene-modal-grid-2" });
      for (const variant of opts.celebrate) {
        const isThisBurst = burstRunning && effect.burst_variant === variant.value;
        const swatches =
          variant.value === "180"
            ? ["#fef3c7", "#f59e0b", "#b45309"]
            : (PALETTE_SWATCHES[sel.match_night] || PALETTE_SWATCHES.maroon_blue_gold);
        const desc =
          variant.value === "180"
            ? "Two gold-and-white ripples outward from Bar 4, then twinkle."
            : `Three fast comet sweeps in ${activePalLabel}.`;
        const btn = createEl(
          "button",
          {
            type: "button",
            className: `ha-btn scene-btn scene-modal-tile${isThisBurst ? " is-active" : ""}`,
            disabled: busy || burstRunning,
            dataset: { scene: "celebrate", sceneAction: `celebrate-${variant.value}` },
          },
          createEl(
            "span",
            { className: "scene-btn-top" },
            createEl("span", { className: "scene-btn-label", text: variant.label }),
            isThisBurst
              ? createEl("span", { className: "scene-btn-badge", text: "Playing\u2026" })
              : buildSwatches(swatches)
          ),
          createEl("span", { className: "scene-btn-desc", text: desc })
        );
        btn.addEventListener("click", () => {
          triggerScene(celebrateScene, btn, { variant: variant.value, palette: sel.match_night });
        });
        burstRow.append(btn);
      }

      sections.push(
        createEl(
          "section",
          { className: "scene-modal-section", "aria-label": "One-shot celebrations" },
          createEl("h3", { className: "scene-modal-heading", text: "One-shot bursts" }),
          burstRow
        )
      );
    }

    modalBody.replaceChildren(...sections);
    modalBody.scrollTop = prevScroll;
  }

  function renderScenes(slice, fullState) {
    if (!scenesContainer || !slice) {
      return;
    }
    latestScenes = slice;
    if (CONFIGURABLE_MOODS.has(slice.active_scene)) {
      focusedMoodSlug = slice.active_scene;
    }

    const list = Array.isArray(slice.scenes) ? slice.scenes : [];
    if (list.length === 0) {
      scenesContainer.replaceChildren(
        createEl("p", { className: "muted small dash-loading-note", text: "No scenes configured." })
      );
      return;
    }

    const pinnedList = list.filter((scene) => scene.pinned);
    const displayPinned = pinnedList.length > 0 ? pinnedList : list;
    const libraryList = list.filter((scene) => !scene.pinned);
    const celebrateScene = list.find((scene) => scene.kind === "burst");

    const effect = slice.effect || {};
    const loopRunning = effect.mode === "loop" && Boolean(effect.active_effect);
    const burstRunning = Boolean(effect.burst_active);
    const dartsActive = Boolean(slice.darts_mode || fullState?.lightning?.darts_mode);
    const muteInDarts = fullState?.lightning?.mute_in_darts !== false;
    const supportsAcOff = list.some((scene) => scene.supports_include_aircon);
    const busy = activeSceneRequest !== null;

    const grid = createEl("div", { className: "scenes-grid scenes-pinned-grid" });
    for (const scene of displayPinned) {
      const isActive = slice.active_scene === scene.slug;
      const isAllOff = Boolean(scene.supports_include_aircon);
      const isDarts = Boolean(scene.darts_mode);

      const classes = ["ha-btn", "scene-btn"];
      if (isActive) {
        classes.push("is-active");
      } else if (isAllOff) {
        classes.push("scene-btn-danger");
      }
      if (isAllOff && includeAircon) {
        classes.push("scene-btn-armed-ac");
      }

      let badge = null;
      if (isDarts && dartsActive) {
        badge = createEl("span", {
          className: "scene-btn-badge",
          text: muteInDarts ? "Muted" : "Active",
        });
      } else if (isAllOff && includeAircon) {
        badge = createEl("span", {
          className: "scene-btn-badge scene-btn-badge-danger",
          text: "+ A/C",
        });
      }

      const descText =
        isAllOff && includeAircon
          ? "Bar lights, unlocked plugs & A/C off."
          : scene.description || "";

      const btn = createEl(
        "button",
        {
          type: "button",
          className: classes.join(" "),
          "aria-pressed": isActive ? "true" : "false",
          disabled: busy,
          dataset: { scene: scene.slug, sceneAction: scene.slug },
        },
        createEl(
          "span",
          { className: "scene-btn-top" },
          createEl("span", { className: "scene-btn-label", text: scene.label || scene.slug }),
          badge
        ),
        descText ? createEl("span", { className: "scene-btn-desc", text: descText }) : null
      );

      btn.addEventListener("click", () => triggerScene(scene, btn));
      grid.append(btn);
    }

    if (libraryList.length > 0) {
      const activeLibraryScene = libraryList.find((item) => item.slug === slice.active_scene);
      const isLibActive = Boolean(activeLibraryScene || loopRunning);
      let libBadge;
      let libDesc;
      if (loopRunning) {
        const eLabel = getSceneLabel(slice, effect.active_effect);
        const sLabel = effect.speed_label || formatProfileName(effect.speed || "med");
        libBadge = createEl(
          "span",
          { className: "scene-btn-badge scene-badge-live" },
          buildPulseDot(),
          createEl("span", { text: `${eLabel} \u00b7 ${sLabel}` })
        );
        libDesc = "Tap to adjust speed or switch moods.";
      } else if (activeLibraryScene) {
        const sub = getActiveSubtitle(slice, activeLibraryScene.slug);
        libBadge = createEl("span", { className: "scene-btn-badge", text: activeLibraryScene.label });
        libDesc = sub ? `${sub} \u2014 tap to browse moods.` : "Tap to switch moods or loops.";
      } else {
        libBadge = createEl("span", { className: "scene-btn-badge scene-btn-badge-muted", text: `${libraryList.length}` });
        libDesc = "Moods, Match Night, Fireplace, Party\u2026";
      }

      const openBtn = createEl(
        "button",
        {
          type: "button",
          className: `ha-btn scene-btn scene-library-btn${isLibActive ? " is-active" : ""}`,
          "aria-haspopup": "dialog",
          "aria-expanded": modalEl?.open ? "true" : "false",
          dataset: { scene: "library" },
        },
        createEl(
          "span",
          { className: "scene-btn-top" },
          createEl("span", { className: "scene-btn-label", text: "Scenes \u25be" }),
          libBadge
        ),
        createEl("span", { className: "scene-btn-desc", text: libDesc })
      );
      openBtn.addEventListener("click", openScenesModal);
      grid.append(openBtn);
    }

    const children = [grid];

    // Slim contextual strip shown only when a loop/burst runs or a one-tap Celebrate shortcut fits
    if (loopRunning) {
      const eLabel = getSceneLabel(slice, effect.active_effect);
      const stopBtn = createEl("button", {
        type: "button",
        className: "ha-btn ha-btn-danger scene-inline-stop",
        text: "Stop",
        disabled: busy,
        dataset: { sceneAction: "stop-inline" },
      });
      stopBtn.addEventListener("click", () => stopActiveEffect(stopBtn));
      children.push(
        createEl(
          "div",
          { className: "scene-active-strip", role: "status" },
          createEl(
            "span",
            { className: "scene-active-label" },
            buildPulseDot(),
            createEl("span", { text: `${eLabel} running \u00b7 lightning muted` })
          ),
          createEl(
            "div",
            { className: "scene-active-controls" },
            buildSpeedChips(slice, true),
            stopBtn
          )
        )
      );
    } else if (burstRunning) {
      const vLabel = findOptionLabel(getOptions(slice).celebrate, effect.burst_variant, "Burst");
      const stopBtn = createEl("button", {
        type: "button",
        className: "ha-btn ha-btn-danger scene-inline-stop",
        text: "Stop",
        disabled: busy,
        dataset: { sceneAction: "stop-inline" },
      });
      stopBtn.addEventListener("click", () => stopActiveEffect(stopBtn));
      children.push(
        createEl(
          "div",
          { className: "scene-active-strip", role: "status" },
          createEl(
            "span",
            { className: "scene-active-label" },
            buildPulseDot(),
            createEl("span", { text: `Celebrate: ${vLabel} playing\u2026` })
          ),
          stopBtn
        )
      );
    } else if (celebrateScene && (dartsActive || slice.active_scene === "match_night")) {
      const sel = getSelections(slice);
      const isMatch = !dartsActive && slice.active_scene === "match_night";
      const variant = isMatch ? "goal" : "180";
      const labelText = isMatch
        ? `Celebrate \u00b7 Goal / Try (${findOptionLabel(getOptions(slice).palettes, sel.match_night, "Team")})`
        : "Celebrate \u00b7 180 Burst";
      const quickBtn = createEl("button", {
        type: "button",
        className: "ha-btn scene-quick-celebrate",
        text: labelText,
        disabled: busy,
        dataset: { sceneAction: `quick-celebrate-${variant}` },
      });
      quickBtn.addEventListener("click", () => {
        triggerScene(celebrateScene, quickBtn, { variant, palette: sel.match_night });
      });
      children.push(createEl("div", { className: "scene-quick-strip" }, quickBtn));
    }

    const footerItems = [];
    if (supportsAcOff) {
      const acCheck = createEl("input", {
        type: "checkbox",
        id: "scene-include-aircon",
        checked: includeAircon,
      });
      acCheck.addEventListener("change", () => {
        includeAircon = acCheck.checked;
        refreshSceneViews();
      });
      footerItems.push(
        createEl(
          "label",
          { className: "ha-check-label scenes-ac-opt", for: "scene-include-aircon" },
          acCheck,
          createEl("span", { text: "Also turn off Living/Media Room A/C with All Off" })
        )
      );
    }

    if (slice.last_scene_at) {
      const parts = [`Last: ${formatBrisbaneTime(slice.last_scene_at)}`];
      if (slice.last_scene_source) {
        parts.push(slice.last_scene_source);
      }
      footerItems.push(
        createEl("span", {
          className: "muted small scenes-meta",
          text: parts.join(" \u00b7 "),
          title: slice.last_scene_at,
        })
      );
    }

    if (footerItems.length > 0) {
      children.push(createEl("div", { className: "scenes-footer" }, footerItems));
    }

    const errEntries =
      slice.last_scene_errors && typeof slice.last_scene_errors === "object"
        ? Object.entries(slice.last_scene_errors)
        : [];
    if (errEntries.length > 0) {
      const msg = errEntries.map(([k, v]) => `${k}: ${formatErrorValue(v)}`).join(" | ");
      children.push(
        createEl("div", {
          className: "ha-alert ha-alert-warn scenes-errors",
          role: "alert",
          text: `Last scene warnings \u2014 ${msg}`,
        })
      );
    }

    scenesContainer.replaceChildren(...children);

    if (modalEl && modalEl.open) {
      renderModal(slice);
    }
    updateLightningStatusPill();
  }

  // ── Lightning Chaser state & in-place DOM wiring ─────────────────────────
  const ltContainer = document.getElementById("lightning-body");
  let ltBuilt = false;
  let latestLt = null;
  let triggerInFlight = false;
  let draggingBg = false;
  let cooldownBaseSec = 0;
  let cooldownAnchorMs = 0;
  let cooldownTimer = null;
  let profileSignature = "";

  const ui = {
    statusPill: null,
    runningBanner: null,
    runningText: null,
    cancelBtn: null,
    testRow: null,
    testButtons: [],
    statusLine: null,
    drawerHint: null,
    toggles: {},
    cooldownInput: null,
    bgSlider: null,
    bgValue: null,
  };

  function getCooldownRemaining() {
    if (cooldownBaseSec <= 0) {
      return 0;
    }
    const elapsed = (Date.now() - cooldownAnchorMs) / 1000;
    return Math.max(0, cooldownBaseSec - elapsed);
  }

  function stopCooldownTimer() {
    if (cooldownTimer !== null) {
      window.clearInterval(cooldownTimer);
      cooldownTimer = null;
    }
  }

  function updateLightningStatusPill() {
    if (!ltBuilt || !latestLt) {
      return;
    }
    const rem = getCooldownRemaining();
    if (rem <= 0) {
      stopCooldownTimer();
    }

    const activeLoop =
      latestScenes?.effect?.mode === "loop" && latestScenes.effect.active_effect
        ? getSceneLabel(latestScenes, latestScenes.effect.active_effect)
        : null;

    let text;
    let variant;
    if (latestLt.running) {
      const label = latestLt.active_profile ? formatProfileName(latestLt.active_profile) : "Active";
      text = `Sweeping \u00b7 ${label}`;
      variant = "ha-pill-accent";
    } else if (!latestLt.enabled) {
      text = "Disabled";
      variant = "ha-pill-muted";
    } else if (activeLoop) {
      text = `Muted \u00b7 ${activeLoop}`;
      variant = "ha-pill-accent";
    } else if (latestLt.darts_mode && latestLt.mute_in_darts) {
      text = "Muted \u00b7 Darts";
      variant = "ha-pill-accent";
    } else if (rem > 0) {
      text = `Cooldown ${Math.ceil(rem)}s`;
      variant = "ha-pill-warn";
    } else {
      text = "Armed";
      variant = "ha-pill-ok";
    }

    ui.statusPill.textContent = text;
    ui.statusPill.className = `ha-pill ${variant}`;
  }

  async function saveSetting(patch) {
    const res = await dashboard.sendCommand("/api/lightning/settings", patch, {
      domain: "lightning",
    });
    if (!res && latestLt) {
      syncLightningControls();
    }
    return res;
  }

  const debouncedSaveBg = debounce((value) => {
    saveSetting({ bg_v: value });
  }, 220);

  async function commitCooldown() {
    if (!latestLt || !ui.cooldownInput) {
      return;
    }
    const raw = ui.cooldownInput.value.trim();
    const parsed = Number.parseInt(raw, 10);
    if (!/^\d+$/.test(raw) || !Number.isFinite(parsed) || parsed < 0 || parsed > 3600) {
      showToast("Cooldown must be a whole number between 0 and 3600 seconds.", "warn");
      ui.cooldownInput.value = String(latestLt.cooldown_seconds ?? 45);
      return;
    }
    if (parsed === Number(latestLt.cooldown_seconds)) {
      return;
    }
    ui.cooldownInput.disabled = true;
    try {
      const res = await saveSetting({ cooldown_seconds: parsed });
      if (res) {
        showToast(`Lightning cooldown set to ${parsed}s.`, "ok");
      }
    } finally {
      ui.cooldownInput.disabled = false;
    }
  }

  async function handleTestStrike(profile, button) {
    triggerInFlight = true;
    syncTestButtons();
    try {
      const result = await dashboard.sendCommand(
        "/api/lightning/trigger",
        { profile, force: true },
        { domain: "lightning", button, allowStatuses: [409] }
      );
      if (!result) {
        return;
      }
      if (result.ok) {
        showToast(`Test strike started (${formatProfileName(profile)}).`, "ok");
      } else {
        const msg =
          result.data?.error ||
          formatSkipReason(result.data?.reason) ||
          "Lightning sweep skipped.";
        showToast(msg, "warn");
      }
    } finally {
      triggerInFlight = false;
      syncTestButtons();
    }
  }

  async function handleCancelSweep() {
    const res = await dashboard.sendCommand(
      "/api/lightning/cancel",
      {},
      { domain: "lightning", button: ui.cancelBtn }
    );
    if (res) {
      showToast("Lightning sweep cancelled.", "info");
    }
  }

  function rebuildTestButtons(profilesObj) {
    const map = profilesObj && typeof profilesObj === "object" ? profilesObj : {};
    const keys = [
      ...PROFILE_ORDER.filter((k) => Object.hasOwn(map, k)),
      ...Object.keys(map).filter((k) => !PROFILE_ORDER.includes(k)),
    ];
    const finalKeys = keys.length > 0 ? keys : PROFILE_ORDER;
    const sig = JSON.stringify(finalKeys.map((k) => [k, map[k]?.max_km ?? null, Boolean(map[k]?.bounce)]));
    if (sig === profileSignature) {
      return;
    }
    profileSignature = sig;
    ui.testButtons = [];

    const nodes = finalKeys.map((profile) => {
      const info = map[profile] || {};
      const metaParts = [];
      if (info.max_km !== undefined && info.max_km !== null) {
        metaParts.push(`\u2264${Number(info.max_km)} km`);
      }
      if (info.bounce) {
        metaParts.push("bounce");
      }
      const btn = createEl(
        "button",
        {
          type: "button",
          className: "ha-btn lt-test-btn",
          dataset: { profile },
          title: info.step_ms ? `${info.step_ms} ms per step` : undefined,
        },
        createEl("span", { className: "lt-test-label", text: `Test ${formatProfileName(profile)}` }),
        metaParts.length > 0
          ? createEl("span", { className: "lt-test-meta", text: metaParts.join(" \u00b7 ") })
          : null
      );
      btn.addEventListener("click", () => handleTestStrike(profile, btn));
      ui.testButtons.push(btn);
      return btn;
    });

    ui.testRow.replaceChildren(...nodes);
  }

  function syncTestButtons() {
    const disabled = Boolean(triggerInFlight || latestLt?.running);
    for (const btn of ui.testButtons) {
      btn.disabled = disabled;
    }
  }

  function buildStatusText(slice) {
    const parts = [];
    const strikeTs = slice.last_completed_at || slice.last_triggered_at;
    if (strikeTs) {
      const detail = [];
      if (slice.last_profile) {
        detail.push(formatProfileName(slice.last_profile));
      }
      if (slice.last_distance_km !== null && slice.last_distance_km !== undefined) {
        detail.push(`${Number(slice.last_distance_km).toFixed(1)} km`);
      }
      const dur = formatSweepDuration(slice.last_duration_ms);
      if (dur) {
        detail.push(dur);
      }
      const prefix = detail.length > 0 ? `Last sweep: ${detail.join(" \u00b7 ")}` : "Last sweep";
      const suffix = [slice.last_result, formatBrisbaneTime(strikeTs), slice.last_source]
        .filter(Boolean)
        .join(" \u00b7 ");
      parts.push(suffix ? `${prefix} (${suffix})` : prefix);
    }

    if (slice.last_skip_at && slice.last_skip_reason) {
      parts.push(
        `Last skip: ${formatSkipReason(slice.last_skip_reason)} (${formatBrisbaneTime(slice.last_skip_at)})`
      );
    }

    if (parts.length === 0) {
      return "No lightning strikes or test sweeps recorded yet.";
    }
    return parts.join(" \u2014 ");
  }

  function makeToggle(key, labelText) {
    const input = createEl("input", {
      type: "checkbox",
      id: `lt-opt-${key}`,
    });
    input.addEventListener("change", async () => {
      input.disabled = true;
      try {
        await saveSetting({ [key]: input.checked });
      } finally {
        input.disabled = false;
      }
    });
    ui.toggles[key] = input;
    return createEl(
      "label",
      { className: "ha-check-label", for: `lt-opt-${key}` },
      input,
      createEl("span", { text: labelText })
    );
  }

  function buildLightningDom() {
    if (!ltContainer || ltBuilt) {
      return;
    }
    ui.statusPill = createEl("span", { className: "ha-pill ha-pill-muted", text: "Loading\u2026" });

    const head = createEl(
      "div",
      { className: "lt-head" },
      createEl("h3", { className: "lt-title", text: "Lightning Chaser" }),
      ui.statusPill
    );

    ui.runningText = createEl("span", { className: "lt-running-text", text: "Sweep running\u2026" });
    ui.cancelBtn = createEl("button", {
      type: "button",
      className: "ha-btn ha-btn-danger",
      text: "Cancel",
      onClick: handleCancelSweep,
    });
    ui.runningBanner = createEl(
      "div",
      { className: "lt-running-banner", role: "status", hidden: true },
      ui.runningText,
      ui.cancelBtn
    );

    ui.testRow = createEl("div", { className: "lt-test-row", role: "group", "aria-label": "Manual test strikes" });
    ui.statusLine = createEl("p", { className: "muted small lt-status-line" });

    ui.drawerHint = createEl("span", { className: "muted small lt-drawer-summary-hint" });
    const summary = createEl(
      "summary",
      {},
      createEl("span", { text: "Chaser settings" }),
      createEl(
        "span",
        { className: "lt-summary-right" },
        ui.drawerHint,
        createEl("span", { className: "lt-chevron", "aria-hidden": "true", text: "\u25be" })
      )
    );

    const toggleGrid = createEl(
      "div",
      { className: "lt-toggle-grid" },
      makeToggle("enabled", "Auto sweeps enabled"),
      makeToggle("only_when_on", "Only when bar lights are on"),
      makeToggle("mute_in_darts", "Mute in Darts mode"),
      makeToggle("reverse", "Reverse sweep direction")
    );

    ui.cooldownInput = createEl("input", {
      type: "number",
      id: "lt-opt-cooldown",
      className: "lt-number-input",
      min: "0",
      max: "3600",
      step: "1",
      inputmode: "numeric",
    });
    ui.cooldownInput.addEventListener("change", commitCooldown);
    ui.cooldownInput.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        commitCooldown();
      }
    });

    const cooldownRow = createEl(
      "div",
      { className: "lt-number-row" },
      createEl("label", { className: "lt-number-label", for: "lt-opt-cooldown", text: "Cooldown (seconds)" }),
      ui.cooldownInput
    );

    ui.bgValue = createEl("span", { className: "muted small", text: "40 (4%)" });
    ui.bgSlider = createEl("input", {
      type: "range",
      id: "lt-opt-bg-v",
      className: "ha-range",
      min: "10",
      max: String(BG_V_MAX),
      step: "5",
      value: "40",
    });

    const releaseDrag = () => {
      draggingBg = false;
    };
    ui.bgSlider.addEventListener("pointerdown", () => {
      draggingBg = true;
      window.addEventListener("pointerup", releaseDrag, { once: true });
      window.addEventListener("pointercancel", releaseDrag, { once: true });
    });
    ui.bgSlider.addEventListener("input", () => {
      const value = Number.parseInt(ui.bgSlider.value, 10);
      ui.bgValue.textContent = formatBgValue(value);
      debouncedSaveBg(value);
    });
    ui.bgSlider.addEventListener("change", () => {
      draggingBg = false;
      debouncedSaveBg.flush();
    });

    const bgRow = createEl(
      "div",
      { className: "ha-slider-row" },
      createEl(
        "div",
        { className: "ha-slider-head" },
        createEl("label", { for: "lt-opt-bg-v", text: "Storm backdrop brightness" }),
        ui.bgValue
      ),
      ui.bgSlider
    );

    const note = createEl("p", {
      className: "muted small lt-note",
      text: "Changes apply immediately in memory (reset to config.yaml on server restart).",
    });

    const drawer = createEl(
      "details",
      { className: "ha-drawer", id: "lightning-settings-drawer" },
      summary,
      createEl("div", { className: "ha-drawer-body" }, toggleGrid, cooldownRow, bgRow, note)
    );

    ltContainer.replaceChildren(head, ui.runningBanner, ui.testRow, ui.statusLine, drawer);
    ltBuilt = true;
  }

  function syncLightningControls() {
    if (!ltBuilt || !latestLt) {
      return;
    }
    const slice = latestLt;

    updateLightningStatusPill();

    ui.runningBanner.hidden = !slice.running;
    if (slice.running) {
      const label = slice.active_profile ? formatProfileName(slice.active_profile) : "active";
      ui.runningText.textContent = `Lightning sweep running (${label})\u2026`;
    }

    rebuildTestButtons(slice.profiles);
    syncTestButtons();

    ui.statusLine.textContent = buildStatusText(slice);
    ui.drawerHint.textContent = `${slice.cooldown_seconds ?? 45}s cooldown \u00b7 bg ${slice.bg_v ?? 40}`;

    for (const key of ["enabled", "only_when_on", "mute_in_darts", "reverse"]) {
      const input = ui.toggles[key];
      if (input && !input.disabled) {
        input.checked = Boolean(slice[key]);
      }
    }

    if (
      ui.cooldownInput &&
      !ui.cooldownInput.disabled &&
      document.activeElement !== ui.cooldownInput
    ) {
      ui.cooldownInput.value = String(slice.cooldown_seconds ?? 45);
    }

    if (ui.bgSlider && !draggingBg) {
      const bgVal = Number(slice.bg_v ?? 40);
      ui.bgSlider.min = bgVal < 10 ? "0" : "10";
      ui.bgSlider.value = String(bgVal);
      ui.bgValue.textContent = formatBgValue(bgVal);
    }
  }

  function renderLightning(slice) {
    if (!ltContainer || !slice) {
      return;
    }
    latestLt = slice;
    buildLightningDom();

    cooldownBaseSec = Math.max(0, Number(slice.cooldown_remaining_s || 0));
    cooldownAnchorMs = Date.now();
    if (cooldownBaseSec > 0 && cooldownTimer === null) {
      cooldownTimer = window.setInterval(updateLightningStatusPill, 1000);
    } else if (cooldownBaseSec <= 0) {
      stopCooldownTimer();
    }

    syncLightningControls();
  }

  dashboard.onRender("scenes", renderScenes);
  dashboard.onRender("lightning", (slice, fullState) => {
    renderLightning(slice);
    if (fullState.scenes) {
      renderScenes(fullState.scenes, fullState);
    }
  });
}
