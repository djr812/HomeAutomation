// Living/Media Room A/C card driven dynamically by aircon.options and scenes.ac_presets.

import {
  createEl,
  debounce,
  formatBrisbaneTime,
  formatDuration,
  showToast,
} from "./api.js?v=1";

const SETPOINT_DEBOUNCE_MS = 350;
const SETPOINT_HOLD_MS = 900;

const PRESET_END_KEYS = [
  "ends_at",
  "step_back_at",
  "expires_at",
  "finish_at",
  "scheduled_at",
  "end_at",
];

const PRESET_REM_KEYS = [
  "remaining_s",
  "remaining_seconds",
  "seconds_remaining",
];

const PRESET_RESULT_LABELS = {
  completed: "Completed",
  stepped_back: "Stepped back",
  cancelled: "Cancelled",
  cancelled_power_off: "Cancelled (A/C off)",
  skipped_ac_off: "Skipped (A/C turned off)",
  powered_off: "Turned off",
  error: "Failed",
};

function clampTemp(value, min, max, step) {
  const safeMin = Number.isFinite(Number(min)) ? Number(min) : 16;
  const safeMax = Number.isFinite(Number(max)) ? Number(max) : 31;
  const safeStep = Number(step) > 0 ? Number(step) : 1;
  const num = Number(value);
  if (!Number.isFinite(num)) {
    return safeMin;
  }
  const snapped = safeMin + Math.round((num - safeMin) / safeStep) * safeStep;
  return Math.max(safeMin, Math.min(safeMax, Math.round(snapped)));
}

function formatTemp(value) {
  if (value === null || value === undefined || value === "") {
    return "\u2014";
  }
  const num = Number(value);
  if (!Number.isFinite(num)) {
    return "\u2014";
  }
  return `${Number.isInteger(num) ? num : num.toFixed(1)}\u00b0C`;
}

function formatCountdown(totalSeconds) {
  const secs = Math.max(0, Math.ceil(Number(totalSeconds) || 0));
  const hours = Math.floor(secs / 3600);
  const minutes = Math.floor((secs % 3600) / 60);
  const seconds = secs % 60;
  const mm = String(minutes).padStart(2, "0");
  const ss = String(seconds).padStart(2, "0");
  return hours > 0 ? `${hours}:${mm}:${ss}` : `${mm}:${ss}`;
}

function formatFaultCode(faultCode) {
  if (faultCode === null || faultCode === undefined || faultCode === "") {
    return "";
  }
  if (typeof faultCode === "string" || typeof faultCode === "number") {
    return String(faultCode);
  }
  if (typeof faultCode === "object") {
    const cls = faultCode["fault classification"] ?? faultCode.classification ?? faultCode.type;
    const code = faultCode["error code"] ?? faultCode.code;
    if (cls && code !== undefined && code !== null) {
      return `${cls} (code ${code})`;
    }
    return Object.entries(faultCode)
      .filter(([, v]) => v !== null && v !== undefined && v !== "")
      .map(([k, v]) => `${k}: ${v}`)
      .join(" \u00b7 ");
  }
  return String(faultCode);
}

function formatPresetResult(result) {
  if (!result) {
    return "";
  }
  return PRESET_RESULT_LABELS[result] || String(result).replaceAll("_", " ");
}

function makePowerIcon() {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "2.2");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("class", "ha-icon ac-power-icon");

  const stem = document.createElementNS(ns, "line");
  stem.setAttribute("x1", "12");
  stem.setAttribute("y1", "2.5");
  stem.setAttribute("x2", "12");
  stem.setAttribute("y2", "12");

  const arc = document.createElementNS(ns, "path");
  arc.setAttribute("d", "M18.36 6.64a9 9 0 1 1-12.73 0");

  svg.append(stem, arc);
  return svg;
}

function resolveVerticalKey(ac) {
  if (typeof ac.vertical_vane_key === "string" && ac.vertical_vane_key.length > 0) {
    return ac.vertical_vane_key;
  }
  if (ac.vertical_swing) {
    return "swing";
  }
  if (ac.auto_direction === "auto-vert") {
    return "auto";
  }
  const match = (ac.options?.vertical_vanes || []).find((opt) => opt.value === ac.vertical_vane);
  return match ? match.key : null;
}

function resolveHorizontalKey(ac) {
  if (typeof ac.horizontal_vane_key === "string" && ac.horizontal_vane_key.length > 0) {
    return ac.horizontal_vane_key;
  }
  if (ac.horizontal_swing) {
    return "swing";
  }
  const match = (ac.options?.horizontal_vanes || []).find((opt) => opt.value === ac.horizontal_vane);
  return match ? match.key : null;
}

function getPresetRemainingSeconds(active, anchorMs) {
  if (!active || typeof active !== "object") {
    return null;
  }
  for (const key of PRESET_END_KEYS) {
    const raw = active[key];
    if (typeof raw === "string" && raw) {
      const targetMs = Date.parse(raw);
      if (Number.isFinite(targetMs)) {
        return Math.max(0, (targetMs - Date.now()) / 1000);
      }
    } else if (typeof raw === "number" && Number.isFinite(raw)) {
      const targetMs = raw > 1e12 ? raw : raw * 1000;
      return Math.max(0, (targetMs - Date.now()) / 1000);
    }
  }
  for (const key of PRESET_REM_KEYS) {
    const raw = active[key];
    if (raw !== null && raw !== undefined && Number.isFinite(Number(raw))) {
      const elapsed = (Date.now() - anchorMs) / 1000;
      return Math.max(0, Number(raw) - elapsed);
    }
  }
  return null;
}

export function mountAircon(dashboard) {
  const container = document.getElementById("aircon-body");
  let built = false;
  let latestAc = null;
  let latestScenes = null;

  let optionsSig = "";
  let presetsSig = "";

  let draftSetpoint = null;
  let setpointPending = false;
  let setpointHoldUntil = 0;
  let setpointReqSeq = 0;
  let modeInFlight = false;

  let presetAnchorMs = 0;
  let presetTimer = null;

  const ui = {
    disabledNote: null,
    controlsWrap: null,
    faultBanner: null,
    offlineBanner: null,
    powerBtn: null,
    powerStateText: null,
    powerSubText: null,
    indoorVal: null,
    outdoorVal: null,
    btnTempDown: null,
    btnTempUp: null,
    setpointVal: null,
    setpointHint: null,
    modeGroup: null,
    modeButtons: new Map(),
    fanGroup: null,
    fanButtons: new Map(),
    ecoBtn: null,
    ecoStatus: null,
    vanesDrawer: null,
    vanesSummary: null,
    vVaneGroup: null,
    vVaneButtons: new Map(),
    hVaneGroup: null,
    hVaneButtons: new Map(),
    presetsSection: null,
    activePresetBanner: null,
    activePresetTitle: null,
    activePresetDetail: null,
    activePresetTimer: null,
    cancelPresetBtn: null,
    presetsList: null,
    presetButtons: new Map(),
    lastPresetLine: null,
    energyVal: null,
    runtimeVal: null,
    modelVal: null,
  };

  function getUnitLabel() {
    return latestAc?.name || "Living/Media Room A/C";
  }

  function getModeLabel(value) {
    const match = (latestAc?.options?.modes || []).find((m) => m.value === value);
    return match ? match.label : value || "";
  }

  function getFanLabel(value) {
    const match = (latestAc?.options?.fan_speeds || []).find((f) => f.value === value);
    return match ? match.label : value || "";
  }

  function getPresetList() {
    if (Array.isArray(latestScenes?.ac_presets)) {
      return latestScenes.ac_presets;
    }
    const fallback = latestAc?.options?.presets;
    if (fallback && typeof fallback === "object") {
      return Object.entries(fallback).map(([slug, cfg]) => ({ slug, ...cfg }));
    }
    return [];
  }

  function stopPresetTimer() {
    if (presetTimer !== null) {
      window.clearInterval(presetTimer);
      presetTimer = null;
    }
  }

  const sendSetpointDebounced = debounce(async (value) => {
    setpointPending = false;
    setpointHoldUntil = Date.now() + SETPOINT_HOLD_MS;
    syncSetpoint();
    const seq = ++setpointReqSeq;

    const res = await dashboard.sendCommand(
      "/api/aircon",
      { setpoint: value },
      { domain: "aircon" }
    );

    if (seq !== setpointReqSeq) {
      return;
    }
    if (!res || res.aircon?.setpoint === value) {
      draftSetpoint = null;
      setpointHoldUntil = 0;
      syncSetpoint();
    }
  }, SETPOINT_DEBOUNCE_MS);

  function cancelPendingSetpoint() {
    sendSetpointDebounced.cancel();
    setpointReqSeq += 1;
    setpointPending = false;
    draftSetpoint = null;
    setpointHoldUntil = 0;
  }

  async function sendAcPatch(patch, button = null) {
    if (!latestAc || !latestAc.online) {
      return null;
    }
    return dashboard.sendCommand("/api/aircon", patch, { domain: "aircon", button });
  }

  async function handlePowerToggle() {
    if (!latestAc || !latestAc.online) {
      return;
    }
    cancelPendingSetpoint();
    const turnOn = !latestAc.on;
    await sendAcPatch({ power: turnOn }, ui.powerBtn);
  }

  function handleStepTemp(direction) {
    if (!latestAc || !latestAc.online || latestAc.mode === "fan_only") {
      return;
    }
    const min = Number(latestAc.min_temp ?? 16);
    const max = Number(latestAc.max_temp ?? 31);
    const step = Number(latestAc.temp_step ?? 1);
    const current =
      draftSetpoint !== null
        ? draftSetpoint
        : clampTemp(latestAc.setpoint ?? 24, min, max, step);
    const next = clampTemp(current + direction * step, min, max, step);
    if (next === current && draftSetpoint !== null) {
      return;
    }
    if (next === latestAc.setpoint && !setpointPending) {
      return;
    }

    draftSetpoint = next;
    setpointPending = true;
    setpointHoldUntil = Date.now() + SETPOINT_HOLD_MS;
    syncSetpoint();
    sendSetpointDebounced(next);
  }

  async function handleModeSelect(modeValue, button) {
    if (!latestAc || !latestAc.online || modeInFlight || modeValue === latestAc.mode) {
      return;
    }
    cancelPendingSetpoint();
    modeInFlight = true;
    syncModeAndFan();
    try {
      await sendAcPatch({ mode: modeValue }, button);
    } finally {
      modeInFlight = false;
      syncModeAndFan();
    }
  }

  async function handleFanSelect(fanValue, button) {
    if (!latestAc || !latestAc.online || fanValue === latestAc.fan_speed) {
      return;
    }
    await sendAcPatch({ fan_speed: fanValue }, button);
  }

  async function handleEcoToggle() {
    if (!latestAc || !latestAc.online) {
      return;
    }
    await sendAcPatch({ power_saving: !latestAc.power_saving }, ui.ecoBtn);
  }

  async function handleVaneSelect(field, key, button) {
    if (!latestAc || !latestAc.online) {
      return;
    }
    await sendAcPatch({ [field]: key }, button);
  }

  async function handleStartPreset(preset, button) {
    if (!latestAc || !latestAc.online) {
      return;
    }
    cancelPendingSetpoint();
    const res = await dashboard.sendCommand(
      `/api/aircon/presets/${encodeURIComponent(preset.slug)}`,
      {},
      { domain: "scenes", button }
    );
    if (res) {
      const label = preset.label || preset.slug;
      const mins = preset.duration_minutes ? ` (${preset.duration_minutes}m)` : "";
      showToast(`${label} started on ${getUnitLabel()}${mins}.`, "ok");
    }
  }

  async function handleCancelPreset() {
    const res = await dashboard.sendCommand(
      "/api/aircon/presets/cancel",
      {},
      { domain: "scenes", button: ui.cancelPresetBtn }
    );
    if (res) {
      showToast("Timed A/C preset cancelled.", "info");
    }
  }

  function describePresetPlan(preset) {
    const startParts = [];
    if (preset.mode && preset.mode !== "cool") {
      startParts.push(getModeLabel(preset.mode));
    }
    if (preset.setpoint !== null && preset.setpoint !== undefined) {
      startParts.push(`${preset.setpoint}\u00b0C`);
    }
    if (preset.fan_speed) {
      startParts.push(getFanLabel(preset.fan_speed));
    }
    if (preset.duration_minutes) {
      startParts.push(`${preset.duration_minutes}m`);
    }

    let endText = "";
    if (preset.power_off_on_end) {
      endText = "Off";
    } else {
      const endParts = [];
      if (preset.step_back_mode) {
        endParts.push(getModeLabel(preset.step_back_mode));
      }
      if (preset.step_back_setpoint !== null && preset.step_back_setpoint !== undefined) {
        endParts.push(`${preset.step_back_setpoint}\u00b0C`);
      }
      if (preset.step_back_fan_speed) {
        endParts.push(getFanLabel(preset.step_back_fan_speed));
      }
      endText = endParts.join(" ");
    }

    const left = startParts.join(" \u00b7 ");
    return endText ? `${left} \u2192 ${endText}` : left;
  }

  function rebuildOptionButtons(options) {
    const modes = Array.isArray(options?.modes) ? options.modes : [];
    const fans = Array.isArray(options?.fan_speeds) ? options.fan_speeds : [];
    const vVanes = Array.isArray(options?.vertical_vanes) ? options.vertical_vanes : [];
    const hVanes = Array.isArray(options?.horizontal_vanes) ? options.horizontal_vanes : [];

    const sig = JSON.stringify({ modes, fans, vVanes, hVanes });
    if (sig === optionsSig) {
      return;
    }
    optionsSig = sig;

    ui.modeButtons.clear();
    ui.modeGroup.replaceChildren(
      ...modes.map((opt) => {
        const btn = createEl("button", {
          type: "button",
          className: "ha-btn ac-chip-btn",
          text: opt.label || opt.value,
          dataset: { mode: opt.value },
        });
        btn.addEventListener("click", () => handleModeSelect(opt.value, btn));
        ui.modeButtons.set(opt.value, btn);
        return btn;
      })
    );

    ui.fanButtons.clear();
    ui.fanGroup.replaceChildren(
      ...fans.map((opt) => {
        const btn = createEl("button", {
          type: "button",
          className: "ha-btn ac-chip-btn",
          text: opt.label || opt.value,
          dataset: { fan: opt.value },
        });
        btn.addEventListener("click", () => handleFanSelect(opt.value, btn));
        ui.fanButtons.set(opt.value, btn);
        return btn;
      })
    );

    ui.vVaneButtons.clear();
    ui.vVaneGroup.replaceChildren(
      ...vVanes.map((opt) => {
        const btn = createEl("button", {
          type: "button",
          className: "ha-btn ac-chip-btn",
          text: opt.label || opt.key,
          dataset: { verticalVane: opt.key },
        });
        btn.addEventListener("click", () => handleVaneSelect("vertical_vane", opt.key, btn));
        ui.vVaneButtons.set(opt.key, { btn, label: opt.label || opt.key });
        return btn;
      })
    );

    ui.hVaneButtons.clear();
    ui.hVaneGroup.replaceChildren(
      ...hVanes.map((opt) => {
        const btn = createEl("button", {
          type: "button",
          className: "ha-btn ac-chip-btn",
          text: opt.label || opt.key,
          dataset: { horizontalVane: opt.key },
        });
        btn.addEventListener("click", () => handleVaneSelect("horizontal_vane", opt.key, btn));
        ui.hVaneButtons.set(opt.key, { btn, label: opt.label || opt.key });
        return btn;
      })
    );

    ui.vanesDrawer.hidden = vVanes.length === 0 && hVanes.length === 0;
  }

  function rebuildPresetButtons() {
    const presets = getPresetList();
    const sig = JSON.stringify({
      presets,
      modes: latestAc?.options?.modes || [],
      fans: latestAc?.options?.fan_speeds || [],
    });
    if (sig === presetsSig) {
      return;
    }
    presetsSig = sig;
    ui.presetButtons.clear();

    const nodes = presets.map((preset) => {
      const plan = describePresetPlan(preset);
      const btn = createEl(
        "button",
        {
          type: "button",
          className: "ha-btn ac-preset-btn",
          dataset: { preset: preset.slug },
        },
        createEl("span", { className: "ac-preset-label", text: preset.label || preset.slug }),
        plan ? createEl("span", { className: "ac-preset-meta", text: plan }) : null
      );
      btn.addEventListener("click", () => handleStartPreset(preset, btn));
      ui.presetButtons.set(preset.slug, btn);
      return btn;
    });

    ui.presetsList.replaceChildren(...nodes);
  }

  function syncSetpoint() {
    if (!built || !latestAc) {
      return;
    }
    const min = Number(latestAc.min_temp ?? 16);
    const max = Number(latestAc.max_temp ?? 31);
    const isFanOnly = latestAc.mode === "fan_only";
    const online = Boolean(latestAc.online);

    const displayed =
      draftSetpoint !== null
        ? draftSetpoint
        : latestAc.setpoint !== null && latestAc.setpoint !== undefined
          ? Number(latestAc.setpoint)
          : null;

    ui.setpointVal.textContent = isFanOnly ? "\u2014" : formatTemp(displayed);
    ui.setpointVal.classList.toggle("is-pending", setpointPending && !isFanOnly);
    ui.setpointVal.classList.toggle("is-muted", isFanOnly || !latestAc.on);

    if (isFanOnly) {
      ui.setpointHint.textContent = "Target temperature is disabled in Fan mode";
    } else if (setpointPending) {
      ui.setpointHint.textContent = "Sending target\u2026";
    } else {
      ui.setpointHint.textContent = `Target (${min}\u2013${max}\u00b0C)`;
    }

    ui.btnTempDown.disabled = !online || isFanOnly || (displayed !== null && displayed <= min);
    ui.btnTempUp.disabled = !online || isFanOnly || (displayed !== null && displayed >= max);
  }

  function syncModeAndFan() {
    if (!built || !latestAc) {
      return;
    }
    const online = Boolean(latestAc.online);

    for (const [value, btn] of ui.modeButtons.entries()) {
      const active = latestAc.mode === value;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-pressed", active ? "true" : "false");
      btn.disabled = !online || (modeInFlight && !btn.classList.contains("is-busy"));
    }

    for (const [value, btn] of ui.fanButtons.entries()) {
      const active = latestAc.fan_speed === value;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-pressed", active ? "true" : "false");
      btn.disabled = !online;
    }

    const ecoOn = Boolean(latestAc.power_saving);
    ui.ecoBtn.disabled = !online;
    ui.ecoBtn.classList.toggle("ha-btn-on", ecoOn);
    ui.ecoBtn.setAttribute("aria-pressed", ecoOn ? "true" : "false");
    ui.ecoStatus.textContent = ecoOn ? "On" : "Off";
  }

  function syncVanes() {
    if (!built || !latestAc) {
      return;
    }
    const online = Boolean(latestAc.online);
    const vKey = resolveVerticalKey(latestAc);
    const hKey = resolveHorizontalKey(latestAc);

    let vLabel = "";
    for (const [key, entry] of ui.vVaneButtons.entries()) {
      const active = key === vKey;
      entry.btn.classList.toggle("is-active", active);
      entry.btn.setAttribute("aria-pressed", active ? "true" : "false");
      entry.btn.disabled = !online;
      if (active) {
        vLabel = entry.label;
      }
    }

    let hLabel = "";
    for (const [key, entry] of ui.hVaneButtons.entries()) {
      const active = key === hKey;
      entry.btn.classList.toggle("is-active", active);
      entry.btn.setAttribute("aria-pressed", active ? "true" : "false");
      entry.btn.disabled = !online;
      if (active) {
        hLabel = entry.label;
      }
    }

    const summaryParts = [vLabel, hLabel].filter(Boolean);
    ui.vanesSummary.textContent = summaryParts.length > 0 ? summaryParts.join(" \u00b7 ") : "Adjust";
  }

  function updatePresetCountdown() {
    const active = latestScenes?.active_ac_preset;
    if (!built || !active) {
      stopPresetTimer();
      return;
    }
    const rem = getPresetRemainingSeconds(active, presetAnchorMs);
    if (rem === null) {
      ui.activePresetTimer.textContent = "Active";
      stopPresetTimer();
      return;
    }
    ui.activePresetTimer.textContent = formatCountdown(rem);
    if (rem <= 0) {
      stopPresetTimer();
    }
  }

  function syncPresets() {
    if (!built) {
      return;
    }
    rebuildPresetButtons();
    const presets = getPresetList();
    const active = latestScenes?.active_ac_preset || null;
    const online = Boolean(latestAc?.online);

    ui.presetsSection.hidden = presets.length === 0 && !active;
    if (ui.presetsSection.hidden) {
      stopPresetTimer();
      return;
    }

    const activeSlug =
      typeof active === "string"
        ? active
        : active && typeof active === "object"
          ? active.slug || active.preset || null
          : null;

    if (active) {
      const matched = presets.find((p) => p.slug === activeSlug);
      const label =
        (typeof active === "object" && active.label) ||
        matched?.label ||
        activeSlug ||
        "Timed preset";
      const plan =
        (typeof active === "object" && (active.step_back_setpoint || active.power_off_on_end))
          ? describePresetPlan(active)
          : matched
            ? describePresetPlan(matched)
            : "";

      ui.activePresetTitle.textContent = `${label} running`;
      ui.activePresetDetail.textContent = plan || "Scheduled step-back armed.";
      ui.activePresetDetail.hidden = !ui.activePresetDetail.textContent;
      ui.activePresetBanner.hidden = false;

      const rem = getPresetRemainingSeconds(active, presetAnchorMs);
      if (rem !== null && rem > 0) {
        ui.activePresetTimer.textContent = formatCountdown(rem);
        if (presetTimer === null) {
          presetTimer = window.setInterval(updatePresetCountdown, 1000);
        }
      } else {
        ui.activePresetTimer.textContent = rem === 0 ? "00:00" : "Active";
        stopPresetTimer();
      }
    } else {
      ui.activePresetBanner.hidden = true;
      stopPresetTimer();
    }

    for (const [slug, btn] of ui.presetButtons.entries()) {
      const isCurrent = activeSlug === slug;
      btn.classList.toggle("is-active", isCurrent);
      btn.setAttribute("aria-pressed", isCurrent ? "true" : "false");
      btn.disabled = !online;
    }

    const lastAt = latestScenes?.last_preset_completed_at || latestScenes?.last_preset_at;
    if (!active && lastAt && latestScenes?.last_preset) {
      const matched = presets.find((p) => p.slug === latestScenes.last_preset);
      const name = matched ? matched.label : latestScenes.last_preset;
      const bits = [formatPresetResult(latestScenes.last_preset_result), formatBrisbaneTime(lastAt)]
        .filter(Boolean)
        .join(" \u00b7 ");
      ui.lastPresetLine.textContent = bits ? `Last preset: ${name} (${bits})` : `Last preset: ${name}`;
      ui.lastPresetLine.title = lastAt;
      ui.lastPresetLine.hidden = false;
    } else {
      ui.lastPresetLine.hidden = true;
    }
  }

  function buildDom() {
    if (!container || built) {
      return;
    }

    ui.disabledNote = createEl("p", {
      className: "muted small dash-loading-note",
      text: "Living/Media Room A/C is disabled in config.yaml.",
      hidden: true,
    });

    ui.faultBanner = createEl("div", {
      className: "ha-alert ha-alert-danger ac-banner",
      role: "alert",
      hidden: true,
    });

    ui.offlineBanner = createEl("div", {
      className: "ha-alert ha-alert-warn ac-banner",
      role: "status",
      hidden: true,
    });

    ui.powerStateText = createEl("span", { className: "ac-power-state", text: "Off" });
    ui.powerSubText = createEl("span", { className: "ac-power-sub", text: "Tap to start" });
    ui.powerBtn = createEl(
      "button",
      {
        type: "button",
        className: "ha-btn ac-power-btn",
        "aria-pressed": "false",
        onClick: handlePowerToggle,
      },
      makePowerIcon(),
      createEl("span", { className: "ac-power-copy" }, ui.powerStateText, ui.powerSubText)
    );

    ui.indoorVal = createEl("span", { className: "ac-reading-val", text: "\u2014" });
    ui.outdoorVal = createEl("span", { className: "ac-reading-val", text: "\u2014" });

    const heroRow = createEl(
      "div",
      { className: "ac-hero" },
      ui.powerBtn,
      createEl(
        "div",
        { className: "ac-reading" },
        createEl("span", { className: "ha-field-label ac-reading-label", text: "Indoor" }),
        ui.indoorVal
      ),
      createEl(
        "div",
        { className: "ac-reading" },
        createEl("span", { className: "ha-field-label ac-reading-label", text: "Outdoor" }),
        ui.outdoorVal
      )
    );

    // Debounced target temperature stepper
    ui.btnTempDown = createEl("button", {
      type: "button",
      className: "ha-btn ac-step-btn",
      "aria-label": "Decrease target temperature by 1 degree",
      text: "\u2212",
      onClick: () => handleStepTemp(-1),
    });
    ui.btnTempUp = createEl("button", {
      type: "button",
      className: "ha-btn ac-step-btn",
      "aria-label": "Increase target temperature by 1 degree",
      text: "+",
      onClick: () => handleStepTemp(1),
    });
    ui.setpointVal = createEl("div", {
      className: "ac-setpoint-val",
      "aria-live": "polite",
      text: "24\u00b0C",
    });
    ui.setpointHint = createEl("div", {
      className: "muted small ac-setpoint-hint",
      text: "Target (16\u201331\u00b0C)",
    });

    const stepperRow = createEl(
      "div",
      { className: "ac-stepper" },
      ui.btnTempDown,
      createEl("div", { className: "ac-setpoint-readout" }, ui.setpointVal, ui.setpointHint),
      ui.btnTempUp
    );

    // Dynamic timed presets (e.g. Quick Cool)
    ui.activePresetTitle = createEl("div", { className: "ac-preset-banner-title" });
    ui.activePresetDetail = createEl("div", { className: "muted small ac-preset-banner-detail" });
    ui.activePresetTimer = createEl("span", { className: "ha-pill ha-pill-accent ac-preset-countdown", text: "Active" });
    ui.cancelPresetBtn = createEl("button", {
      type: "button",
      className: "ha-btn ha-btn-danger",
      text: "Cancel",
      onClick: handleCancelPreset,
    });
    ui.activePresetBanner = createEl(
      "div",
      { className: "ac-preset-banner", role: "status", hidden: true },
      createEl("div", { className: "ac-preset-banner-copy" }, ui.activePresetTitle, ui.activePresetDetail),
      createEl("div", { className: "ac-preset-banner-actions" }, ui.activePresetTimer, ui.cancelPresetBtn)
    );
    ui.presetsList = createEl("div", { className: "ac-presets-list" });
    ui.lastPresetLine = createEl("p", { className: "muted small ac-last-preset", hidden: true });
    ui.presetsSection = createEl(
      "div",
      { className: "ac-section", hidden: true },
      createEl("span", { className: "ha-field-label", text: "Timed presets" }),
      ui.activePresetBanner,
      ui.presetsList,
      ui.lastPresetLine
    );

    // Mode, fan speed, and power saving
    ui.modeGroup = createEl("div", {
      className: "ha-chip-group ac-chip-grid",
      role: "group",
      "aria-label": "Operating mode",
    });
    const modeSection = createEl(
      "div",
      { className: "ac-section" },
      createEl("span", { className: "ha-field-label", text: "Mode" }),
      ui.modeGroup
    );

    ui.fanGroup = createEl("div", {
      className: "ha-chip-group ac-chip-grid",
      role: "group",
      "aria-label": "Fan speed",
    });
    const fanSection = createEl(
      "div",
      { className: "ac-section" },
      createEl("span", { className: "ha-field-label", text: "Fan speed" }),
      ui.fanGroup
    );

    ui.ecoStatus = createEl("span", { className: "ac-eco-status", text: "Off" });
    ui.ecoBtn = createEl(
      "button",
      {
        type: "button",
        className: "ha-btn ac-eco-btn",
        "aria-pressed": "false",
        onClick: handleEcoToggle,
      },
      createEl("span", { text: "Power saving mode" }),
      ui.ecoStatus
    );

    // Collapsible vanes drawer
    ui.vanesSummary = createEl("span", { className: "muted small ac-vanes-summary-text", text: "Adjust" });
    ui.vVaneGroup = createEl("div", {
      className: "ha-chip-group ac-vane-grid",
      role: "group",
      "aria-label": "Vertical vane position",
    });
    ui.hVaneGroup = createEl("div", {
      className: "ha-chip-group ac-vane-grid",
      role: "group",
      "aria-label": "Horizontal vane position",
    });
    ui.vanesDrawer = createEl(
      "details",
      { className: "ha-drawer", id: "aircon-vanes-drawer" },
      createEl(
        "summary",
        {},
        createEl("span", { text: "Airflow & vanes" }),
        createEl(
          "span",
          { className: "ac-summary-right" },
          ui.vanesSummary,
          createEl("span", { className: "ac-chevron", "aria-hidden": "true", text: "\u25be" })
        )
      ),
      createEl(
        "div",
        { className: "ha-drawer-body" },
        createEl("div", {}, createEl("span", { className: "ha-field-label", text: "Vertical vane" }), ui.vVaneGroup),
        createEl("div", {}, createEl("span", { className: "ha-field-label", text: "Horizontal vane" }), ui.hVaneGroup)
      )
    );

    // Cumulative telemetry footer
    ui.energyVal = createEl("span", { className: "ac-stat-val", text: "\u2014" });
    ui.runtimeVal = createEl("span", { className: "ac-stat-val", text: "\u2014" });
    ui.modelVal = createEl("span", { className: "muted small ac-model-val" });

    const telemetry = createEl(
      "div",
      { className: "ac-telemetry" },
      createEl(
        "div",
        { className: "ac-stat" },
        createEl("span", { className: "muted small", text: "Energy" }),
        ui.energyVal
      ),
      createEl(
        "div",
        { className: "ac-stat" },
        createEl("span", { className: "muted small", text: "Runtime" }),
        ui.runtimeVal
      ),
      ui.modelVal
    );

    ui.controlsWrap = createEl(
      "div",
      { className: "ac-controls-wrap" },
      ui.faultBanner,
      ui.offlineBanner,
      heroRow,
      stepperRow,
      ui.presetsSection,
      modeSection,
      fanSection,
      ui.ecoBtn,
      ui.vanesDrawer,
      telemetry
    );

    container.replaceChildren(ui.disabledNote, ui.controlsWrap);
    built = true;
  }

  function renderAircon(slice, fullState) {
    if (!container || !slice) {
      return;
    }
    latestAc = slice;
    if (fullState?.scenes) {
      latestScenes = fullState.scenes;
    }

    buildDom();

    const enabled = slice.enabled !== false;
    ui.disabledNote.hidden = enabled;
    ui.controlsWrap.hidden = !enabled;
    if (!enabled) {
      stopPresetTimer();
      return;
    }

    if (!setpointPending && (Date.now() >= setpointHoldUntil || slice.setpoint === draftSetpoint)) {
      draftSetpoint = null;
      setpointHoldUntil = 0;
    }

    // Fault & offline banners
    if (slice.fault) {
      const detail = formatFaultCode(slice.fault_code);
      ui.faultBanner.textContent = detail
        ? `${getUnitLabel()} fault reported: ${detail}`
        : `${getUnitLabel()} reported a hardware fault.`;
      ui.faultBanner.hidden = false;
    } else {
      ui.faultBanner.hidden = true;
    }

    if (!slice.online) {
      ui.offlineBanner.textContent = slice.last_error
        ? `${getUnitLabel()} is offline (${slice.last_error}).`
        : `${getUnitLabel()} is currently offline.`;
      ui.offlineBanner.hidden = false;
    } else {
      ui.offlineBanner.hidden = true;
    }

    // Hero power toggle & room/ambient readouts
    const isOn = Boolean(slice.on);
    const online = Boolean(slice.online);
    ui.powerBtn.disabled = !online;
    ui.powerBtn.classList.toggle("ha-btn-on", isOn && online);
    ui.powerBtn.setAttribute("aria-pressed", isOn ? "true" : "false");
    ui.powerBtn.setAttribute(
      "aria-label",
      isOn ? `Turn ${getUnitLabel()} off` : `Turn ${getUnitLabel()} on`
    );
    ui.powerStateText.textContent = isOn ? "On" : "Off";
    ui.powerSubText.textContent = !online ? "Offline" : isOn ? "Tap to stop" : "Tap to start";

    ui.indoorVal.textContent = formatTemp(slice.indoor_temp);
    ui.outdoorVal.textContent = formatTemp(slice.outdoor_temp);

    rebuildOptionButtons(slice.options);
    syncSetpoint();
    syncModeAndFan();
    syncVanes();
    syncPresets();

    // Telemetry
    ui.energyVal.textContent =
      slice.energy_kwh !== null && slice.energy_kwh !== undefined && Number.isFinite(Number(slice.energy_kwh))
        ? `${Number(slice.energy_kwh).toFixed(1)} kWh`
        : "\u2014";
    ui.runtimeVal.textContent =
      slice.runtime_sec !== null && slice.runtime_sec !== undefined && Number.isFinite(Number(slice.runtime_sec))
        ? formatDuration(slice.runtime_sec)
        : "\u2014";
    ui.modelVal.textContent = slice.model || "";
    ui.modelVal.hidden = !slice.model;
  }

  function renderScenesForAircon(slice) {
    latestScenes = slice;
    presetAnchorMs = Date.now();
    if (built) {
      syncPresets();
    }
  }

  dashboard.onRender("aircon", renderAircon);
  dashboard.onRender("scenes", renderScenesForAircon);
}
