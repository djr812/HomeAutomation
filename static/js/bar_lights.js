// Bar Downlights card: master/target power, white & colour controls, and 4+3 L-shaped slot map.

import {
  createEl,
  debounce,
} from "./api.js?v=1";

const WHITE_PRESETS = [
  { label: "Warm", brightness: 450, colour_temp: 200 },
  { label: "Neutral", brightness: 800, colour_temp: 460 },
  { label: "Crisp", brightness: 1000, colour_temp: 820 },
  { label: "Dim", brightness: 140, colour_temp: 120 },
];

const COLOUR_SWATCHES = [
  { label: "Storm Blue", hue: 228, sat: 1000, val: 850 },
  { label: "Cyan", hue: 192, sat: 950, val: 900 },
  { label: "Emerald", hue: 145, sat: 950, val: 850 },
  { label: "Gold", hue: 42, sat: 1000, val: 900 },
  { label: "Amber", hue: 24, sat: 1000, val: 900 },
  { label: "Red", hue: 0, sat: 1000, val: 900 },
  { label: "Maroon", hue: 342, sat: 950, val: 800 },
  { label: "Purple", hue: 276, sat: 900, val: 900 },
];

const SYNC_HOLD_MS = 500;

function clampInt(value, min, max) {
  const num = Math.round(Number(value));
  if (!Number.isFinite(num)) {
    return min;
  }
  return Math.max(min, Math.min(max, num));
}

function pctFrom1000(value) {
  return clampInt((Number(value) / 1000) * 100, 0, 100);
}

function describeColourTemp(ct) {
  const n = Number(ct) || 0;
  if (n < 250) {
    return "Warm";
  }
  if (n < 480) {
    return "Soft warm";
  }
  if (n < 720) {
    return "Neutral";
  }
  return "Cool";
}

function lerpChannel(a, b, t) {
  return Math.round(a + (b - a) * t);
}

function colourTempToCss(ct1000) {
  const t = clampInt(ct1000, 0, 1000) / 1000;
  const warm = [255, 190, 115];
  const neutral = [255, 242, 214];
  const cool = [214, 235, 255];
  let rgb;
  if (t <= 0.45) {
    const k = t / 0.45;
    rgb = warm.map((c, i) => lerpChannel(c, neutral[i], k));
  } else {
    const k = (t - 0.45) / 0.55;
    rgb = neutral.map((c, i) => lerpChannel(c, cool[i], k));
  }
  return `rgb(${rgb[0]}, ${rgb[1]}, ${rgb[2]})`;
}

function hsvToCss(hue, sat1000, val1000, minDisplayV = 0) {
  const h = ((Number(hue) % 360) + 360) % 360;
  const s = clampInt(sat1000, 0, 1000) / 1000;
  const rawV = clampInt(val1000, 0, 1000) / 1000;
  const v = minDisplayV > 0 ? minDisplayV + (1 - minDisplayV) * rawV : rawV;

  const c = v * s;
  const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
  const m = v - c;

  let r = 0;
  let g = 0;
  let b = 0;
  if (h < 60) {
    [r, g, b] = [c, x, 0];
  } else if (h < 120) {
    [r, g, b] = [x, c, 0];
  } else if (h < 180) {
    [r, g, b] = [0, c, x];
  } else if (h < 240) {
    [r, g, b] = [0, x, c];
  } else if (h < 300) {
    [r, g, b] = [x, 0, c];
  } else {
    [r, g, b] = [c, 0, x];
  }

  return `rgb(${Math.round((r + m) * 255)}, ${Math.round((g + m) * 255)}, ${Math.round((b + m) * 255)})`;
}

function getBulbSwatchCss(bulb) {
  if (!bulb.online || !bulb.on) {
    return null;
  }
  if (bulb.mode === "colour" && bulb.hsv) {
    return hsvToCss(bulb.hsv.h ?? 0, bulb.hsv.s ?? 1000, bulb.hsv.v ?? 1000, 0.38);
  }
  if (bulb.mode === "scene") {
    return "linear-gradient(135deg, #38bdf8, #a78bfa, #fbbf24)";
  }
  return colourTempToCss(bulb.colour_temp ?? 300);
}

function isStandardLShape(bulbs) {
  if (bulbs.length !== 7) {
    return false;
  }
  return bulbs.every((bulb, index) => Number(bulb.slot) === index + 1);
}

export function mountBarLights(dashboard) {
  const container = document.getElementById("bar-lights-body");
  let built = false;
  let latestSlice = null;
  let latestBulbs = [];
  let slotSignature = "";

  const selectedSlots = new Set();
  let tapMode = "select"; // "select" | "toggle"
  let activeTab = "white"; // "white" | "colour"
  let lastServerMode = null;
  let dragging = false;
  let syncHoldUntil = 0;

  const draft = {
    whiteBrightness: 800,
    colourTemp: 300,
    hue: 228,
    sat: 1000,
    val: 850,
  };

  const ui = {
    disabledNote: null,
    controlsWrap: null,
    effectBanner: null,
    btnOn: null,
    btnOff: null,
    tabWhite: null,
    tabColour: null,
    panelWhite: null,
    panelColour: null,
    whiteBrightInput: null,
    whiteBrightVal: null,
    ctInput: null,
    ctVal: null,
    hueInput: null,
    hueVal: null,
    satInput: null,
    satVal: null,
    colValInput: null,
    colValText: null,
    colourPreview: null,
    tapSelectBtn: null,
    tapToggleBtn: null,
    slotGrid: null,
    nook: null,
    nookTarget: null,
    nookHint: null,
    clearBtn: null,
    fallbackTargetBar: null,
    slotNodes: new Map(),
  };

  function getTargetSlotsArray() {
    if (selectedSlots.size === 0 || selectedSlots.size >= latestBulbs.length) {
      return null;
    }
    return [...selectedSlots].sort((a, b) => a - b);
  }

  function withTargetSlots(payload) {
    const slots = getTargetSlotsArray();
    return slots ? { ...payload, slots } : payload;
  }

  function getTargetBulbs() {
    const slots = getTargetSlotsArray();
    if (!slots) {
      return latestBulbs;
    }
    const set = new Set(slots);
    return latestBulbs.filter((b) => set.has(Number(b.slot)));
  }

  function getReferenceBulb() {
    const targets = getTargetBulbs();
    return (
      targets.find((b) => b.online && b.on) ||
      targets.find((b) => b.online) ||
      targets[0] ||
      null
    );
  }

  function canUseBrightnessOnly(expectedMode) {
    const onlineTargets = getTargetBulbs().filter((b) => b.online);
    return (
      onlineTargets.length > 0 &&
      onlineTargets.every((b) => b.on && b.mode === expectedMode)
    );
  }

  function formatTargetSummary() {
    const slots = getTargetSlotsArray();
    if (!slots) {
      return `All ${latestBulbs.length} downlights`;
    }
    const bySlot = new Map(latestBulbs.map((b) => [Number(b.slot), b.name || `Bar ${b.slot}`]));
    if (slots.length <= 3) {
      return slots.map((s) => bySlot.get(s)).join(", ");
    }
    return `${slots.length} of ${latestBulbs.length} selected`;
  }

  const sendWhiteDebounced = debounce((brightness, colourTemp, allowBrightnessOnly) => {
    syncHoldUntil = Date.now() + SYNC_HOLD_MS;
    if (allowBrightnessOnly && canUseBrightnessOnly("white")) {
      dashboard.sendCommand(
        "/api/bar-lights/brightness",
        withTargetSlots({ brightness }),
        { domain: "bar_lights" }
      );
      return;
    }
    dashboard.sendCommand(
      "/api/bar-lights/white",
      withTargetSlots({ brightness, colour_temp: colourTemp, turn_on: true }),
      { domain: "bar_lights" }
    );
  }, 200);

  const sendColourDebounced = debounce((hue, sat, val, allowBrightnessOnly) => {
    syncHoldUntil = Date.now() + SYNC_HOLD_MS;
    if (allowBrightnessOnly && canUseBrightnessOnly("colour")) {
      dashboard.sendCommand(
        "/api/bar-lights/brightness",
        withTargetSlots({ brightness: val }),
        { domain: "bar_lights" }
      );
      return;
    }
    dashboard.sendCommand(
      "/api/bar-lights/colour",
      withTargetSlots({ hue, sat, val, turn_on: true }),
      { domain: "bar_lights" }
    );
  }, 200);

  function cancelPendingSliders() {
    sendWhiteDebounced.cancel();
    sendColourDebounced.cancel();
  }

  function bindRangeLifecycle(input, onFlush) {
    const release = () => {
      dragging = false;
      syncHoldUntil = Date.now() + SYNC_HOLD_MS;
    };
    input.addEventListener("pointerdown", () => {
      dragging = true;
      window.addEventListener("pointerup", release, { once: true });
      window.addEventListener("pointercancel", release, { once: true });
    });
    input.addEventListener("change", () => {
      dragging = false;
      syncHoldUntil = Date.now() + SYNC_HOLD_MS;
      onFlush();
    });
  }

  function setActiveTab(tab) {
    activeTab = tab === "colour" ? "colour" : "white";
    const isWhite = activeTab === "white";
    ui.tabWhite.classList.toggle("is-active", isWhite);
    ui.tabWhite.setAttribute("aria-selected", isWhite ? "true" : "false");
    ui.tabColour.classList.toggle("is-active", !isWhite);
    ui.tabColour.setAttribute("aria-selected", !isWhite ? "true" : "false");
    ui.panelWhite.hidden = !isWhite;
    ui.panelColour.hidden = isWhite;
  }

  function setTapMode(mode) {
    tapMode = mode === "toggle" ? "toggle" : "select";
    const isSelect = tapMode === "select";
    ui.tapSelectBtn.classList.toggle("is-active", isSelect);
    ui.tapSelectBtn.setAttribute("aria-pressed", isSelect ? "true" : "false");
    ui.tapToggleBtn.classList.toggle("is-active", !isSelect);
    ui.tapToggleBtn.setAttribute("aria-pressed", !isSelect ? "true" : "false");
    syncSlotGrid();
  }

  function syncDraftReadouts() {
    ui.whiteBrightInput.value = String(draft.whiteBrightness);
    ui.whiteBrightVal.textContent = `${pctFrom1000(draft.whiteBrightness)}%`;
    ui.whiteBrightVal.title = `Raw brightness: ${draft.whiteBrightness}/1000`;

    ui.ctInput.value = String(draft.colourTemp);
    ui.ctVal.textContent = `${describeColourTemp(draft.colourTemp)} (${draft.colourTemp})`;

    ui.hueInput.value = String(draft.hue);
    ui.hueVal.textContent = `${draft.hue}\u00b0`;

    ui.satInput.value = String(draft.sat);
    ui.satVal.textContent = `${pctFrom1000(draft.sat)}%`;

    ui.colValInput.value = String(draft.val);
    ui.colValText.textContent = `${pctFrom1000(draft.val)}%`;
    ui.colValText.title = `Raw value: ${draft.val}/1000`;

    const pureHue = hsvToCss(draft.hue, 1000, 1000);
    const fullVal = hsvToCss(draft.hue, draft.sat, 1000);
    const preview = hsvToCss(draft.hue, draft.sat, draft.val, 0.25);

    ui.panelColour.style.setProperty("--bar-pure-hue", pureHue);
    ui.panelColour.style.setProperty("--bar-full-val", fullVal);
    ui.colourPreview.style.background = preview;
  }

  function syncDraftFromServer(forceModeSync = false) {
    const ref = getReferenceBulb();
    if (!ref) {
      return;
    }

    const serverMode = ref.mode === "white" || ref.mode === "colour" ? ref.mode : null;
    if (serverMode && (forceModeSync || lastServerMode === null || serverMode !== lastServerMode)) {
      activeTab = serverMode;
    }
    lastServerMode = serverMode;

    if (!dragging && Date.now() >= syncHoldUntil) {
      draft.whiteBrightness = clampInt(ref.brightness ?? 800, 10, 1000);
      draft.colourTemp = clampInt(ref.colour_temp ?? 300, 0, 1000);
      if (ref.hsv && typeof ref.hsv === "object") {
        draft.hue = clampInt(ref.hsv.h ?? draft.hue, 0, 360);
        draft.sat = clampInt(ref.hsv.s ?? draft.sat, 0, 1000);
        draft.val = clampInt(ref.hsv.v ?? draft.val, 10, 1000);
      }
      syncDraftReadouts();
    }
  }

  async function handlePower(turnOn, button) {
    cancelPendingSliders();
    syncHoldUntil = Date.now() + SYNC_HOLD_MS;
    await dashboard.sendCommand(
      "/api/bar-lights/power",
      withTargetSlots({ on: turnOn }),
      { domain: "bar_lights", button }
    );
  }

  async function handleWhitePreset(preset, button) {
    cancelPendingSliders();
    draft.whiteBrightness = preset.brightness;
    draft.colourTemp = preset.colour_temp;
    activeTab = "white";
    setActiveTab("white");
    syncDraftReadouts();
    syncHoldUntil = Date.now() + SYNC_HOLD_MS;
    await dashboard.sendCommand(
      "/api/bar-lights/white",
      withTargetSlots({
        brightness: preset.brightness,
        colour_temp: preset.colour_temp,
        turn_on: true,
      }),
      { domain: "bar_lights", button }
    );
  }

  async function handleColourSwatch(swatch, button) {
    cancelPendingSliders();
    draft.hue = swatch.hue;
    draft.sat = swatch.sat;
    draft.val = swatch.val;
    activeTab = "colour";
    setActiveTab("colour");
    syncDraftReadouts();
    syncHoldUntil = Date.now() + SYNC_HOLD_MS;
    await dashboard.sendCommand(
      "/api/bar-lights/colour",
      withTargetSlots({
        hue: swatch.hue,
        sat: swatch.sat,
        val: swatch.val,
        turn_on: true,
      }),
      { domain: "bar_lights", button }
    );
  }

  async function handleSlotClick(slotNum, button) {
    const bulb = latestBulbs.find((b) => Number(b.slot) === slotNum);
    if (!bulb) {
      return;
    }

    if (tapMode === "toggle") {
      if (!bulb.online) {
        return;
      }
      cancelPendingSliders();
      syncHoldUntil = Date.now() + SYNC_HOLD_MS;
      await dashboard.sendCommand(
        "/api/bar-lights/power",
        { on: !bulb.on, slots: [slotNum] },
        { domain: "bar_lights", button }
      );
      return;
    }

    if (selectedSlots.has(slotNum)) {
      selectedSlots.delete(slotNum);
    } else {
      selectedSlots.add(slotNum);
      if (latestBulbs.length > 0 && selectedSlots.size >= latestBulbs.length) {
        selectedSlots.clear();
      }
    }
    syncHoldUntil = 0;
    syncDraftFromServer(true);
    setActiveTab(activeTab);
    syncPowerBar();
    syncSlotGrid();
  }

  function clearSelection() {
    if (selectedSlots.size === 0) {
      return;
    }
    selectedSlots.clear();
    syncHoldUntil = 0;
    syncDraftFromServer(true);
    setActiveTab(activeTab);
    syncPowerBar();
    syncSlotGrid();
  }

  function ensureSlotNodes() {
    const sig = JSON.stringify(latestBulbs.map((b) => Number(b.slot)));
    if (sig === slotSignature) {
      return;
    }
    slotSignature = sig;
    ui.slotNodes.clear();

    const lShape = isStandardLShape(latestBulbs);
    ui.slotGrid.className = lShape ? "bar-l-grid" : "bar-flat-grid";

    const nodes = [];
    for (const bulb of latestBulbs) {
      const slotNum = Number(bulb.slot);
      const dot = createEl("span", { className: "bar-slot-dot", "aria-hidden": "true" });
      const nameEl = createEl("span", { className: "bar-slot-name", text: bulb.name || `Bar ${slotNum}` });
      const stateEl = createEl("span", { className: "bar-slot-state", text: "Off" });

      const btn = createEl(
        "button",
        {
          type: "button",
          className: "ha-btn bar-slot",
          dataset: { slot: String(slotNum) },
        },
        dot,
        nameEl,
        stateEl
      );
      btn.addEventListener("click", () => handleSlotClick(slotNum, btn));
      ui.slotNodes.set(slotNum, { btn, dot, nameEl, stateEl });
      nodes.push(btn);
    }

    if (lShape) {
      ui.nook.hidden = false;
      ui.fallbackTargetBar.hidden = true;
      nodes.push(ui.nook);
      ui.slotGrid.replaceChildren(...nodes);
    } else {
      ui.nook.hidden = false;
      ui.fallbackTargetBar.hidden = false;
      ui.fallbackTargetBar.replaceChildren(ui.nook);
      ui.slotGrid.replaceChildren(...nodes);
    }
  }

  function syncPowerBar() {
    const targets = getTargetBulbs();
    const onlineCount = targets.filter((b) => b.online).length;
    const anyOn = targets.some((b) => b.online && b.on);
    const allOnlineOn = onlineCount > 0 && targets.filter((b) => b.online).every((b) => b.on);
    const slots = getTargetSlotsArray();

    ui.btnOn.textContent = slots ? `Turn On (${slots.length})` : "All On";
    ui.btnOff.textContent = slots ? `Turn Off (${slots.length})` : "All Off";
    ui.btnOn.disabled = onlineCount === 0;
    ui.btnOff.disabled = onlineCount === 0;
    ui.btnOn.classList.toggle("ha-btn-on", allOnlineOn);
    ui.btnOff.classList.toggle("is-dimmed", !anyOn && onlineCount > 0);
  }

  function syncSlotGrid() {
    ensureSlotNodes();
    const slots = getTargetSlotsArray();
    const isSelect = tapMode === "select";

    ui.nookTarget.textContent = formatTargetSummary();
    ui.nookHint.textContent = isSelect
      ? slots
        ? "Controls above apply only to highlighted bulbs."
        : "Tap bulbs to target a subset, or leave clear for all."
      : "Quick toggle active: tap any online bulb to flip power.";
    ui.clearBtn.hidden = !slots;

    for (const bulb of latestBulbs) {
      const slotNum = Number(bulb.slot);
      const entry = ui.slotNodes.get(slotNum);
      if (!entry) {
        continue;
      }
      const isSelected = selectedSlots.has(slotNum);
      const swatchCss = getBulbSwatchCss(bulb);

      entry.nameEl.textContent = bulb.name || `Bar ${slotNum}`;

      let statusText = "Off";
      if (!bulb.online) {
        statusText = "Offline";
      } else if (bulb.on) {
        if (bulb.mode === "colour" && bulb.hsv) {
          statusText = `${pctFrom1000(bulb.hsv.v ?? 1000)}%`;
        } else if (bulb.mode === "scene") {
          statusText = "Scene";
        } else {
          statusText = `${pctFrom1000(bulb.brightness ?? 800)}%`;
        }
      }
      entry.stateEl.textContent = statusText;

      if (swatchCss) {
        entry.dot.style.background = swatchCss;
        entry.dot.style.boxShadow = swatchCss.startsWith("rgb")
          ? `0 0 10px ${swatchCss}`
          : "0 0 10px rgba(56, 189, 248, 0.7)";
      } else {
        entry.dot.style.background = "";
        entry.dot.style.boxShadow = "";
      }

      entry.btn.classList.toggle("is-on", Boolean(bulb.online && bulb.on));
      entry.btn.classList.toggle("is-offline", !bulb.online);
      entry.btn.classList.toggle("is-selected", isSelected);
      entry.btn.disabled = !isSelect && !bulb.online;
      entry.btn.setAttribute(
        "aria-pressed",
        isSelect ? (isSelected ? "true" : "false") : bulb.on ? "true" : "false"
      );

      const tipParts = [`${entry.nameEl.textContent} (slot ${slotNum})`, statusText];
      if (bulb.online && bulb.on) {
        tipParts.push(bulb.mode || "white");
      }
      if (bulb.last_error) {
        tipParts.push(`Error: ${bulb.last_error}`);
      }
      entry.btn.title = tipParts.join(" \u00b7 ");
    }
  }

  function buildDom() {
    if (!container || built) {
      return;
    }

    ui.disabledNote = createEl("p", {
      className: "muted small dash-loading-note",
      text: "Bar downlights are disabled in config.yaml.",
      hidden: true,
    });

    ui.effectBanner = createEl("div", {
      className: "ha-alert bar-effect-banner",
      role: "status",
      hidden: true,
      text: "Lightning sweep running \u2014 manual light changes will cancel it.",
    });

    ui.btnOn = createEl("button", {
      type: "button",
      className: "ha-btn bar-power-btn",
      text: "All On",
    });
    ui.btnOn.addEventListener("click", () => handlePower(true, ui.btnOn));

    ui.btnOff = createEl("button", {
      type: "button",
      className: "ha-btn bar-power-btn",
      text: "All Off",
    });
    ui.btnOff.addEventListener("click", () => handlePower(false, ui.btnOff));

    const powerRow = createEl("div", { className: "bar-power-row" }, ui.btnOn, ui.btnOff);

    // Mode tab switcher
    ui.tabWhite = createEl("button", {
      type: "button",
      role: "tab",
      id: "bar-tab-white",
      className: "ha-btn bar-seg-btn is-active",
      "aria-selected": "true",
      "aria-controls": "bar-panel-white",
      text: "White",
      onClick: () => setActiveTab("white"),
    });
    ui.tabColour = createEl("button", {
      type: "button",
      role: "tab",
      id: "bar-tab-colour",
      className: "ha-btn bar-seg-btn",
      "aria-selected": "false",
      "aria-controls": "bar-panel-colour",
      text: "Colour",
      onClick: () => setActiveTab("colour"),
    });
    const tabBar = createEl(
      "div",
      { className: "bar-segmented", role: "tablist", "aria-label": "Bar downlight mode" },
      ui.tabWhite,
      ui.tabColour
    );

    // White mode panel
    const whitePresetRow = createEl(
      "div",
      { className: "bar-preset-row", role: "group", "aria-label": "White presets" },
      WHITE_PRESETS.map((preset) => {
        const dot = createEl("span", {
          className: "bar-swatch-dot",
          "aria-hidden": "true",
          style: { background: colourTempToCss(preset.colour_temp) },
        });
        const btn = createEl(
          "button",
          { type: "button", className: "ha-btn bar-preset-btn" },
          dot,
          createEl("span", { text: preset.label })
        );
        btn.addEventListener("click", () => handleWhitePreset(preset, btn));
        return btn;
      })
    );

    ui.whiteBrightVal = createEl("span", { className: "muted small", text: "80%" });
    ui.whiteBrightInput = createEl("input", {
      type: "range",
      id: "bar-white-brightness",
      className: "ha-range bar-range-white-bright",
      min: "10",
      max: "1000",
      step: "10",
      value: "800",
    });
    ui.whiteBrightInput.addEventListener("input", () => {
      draft.whiteBrightness = clampInt(ui.whiteBrightInput.value, 10, 1000);
      syncDraftReadouts();
      sendColourDebounced.cancel();
      sendWhiteDebounced(draft.whiteBrightness, draft.colourTemp, true);
    });
    bindRangeLifecycle(ui.whiteBrightInput, () => sendWhiteDebounced.flush());

    ui.ctVal = createEl("span", { className: "muted small", text: "Soft warm (300)" });
    ui.ctInput = createEl("input", {
      type: "range",
      id: "bar-colour-temp",
      className: "ha-range bar-range-ct",
      min: "0",
      max: "1000",
      step: "10",
      value: "300",
    });
    ui.ctInput.addEventListener("input", () => {
      draft.colourTemp = clampInt(ui.ctInput.value, 0, 1000);
      syncDraftReadouts();
      sendColourDebounced.cancel();
      sendWhiteDebounced(draft.whiteBrightness, draft.colourTemp, false);
    });
    bindRangeLifecycle(ui.ctInput, () => sendWhiteDebounced.flush());

    ui.panelWhite = createEl(
      "div",
      {
        id: "bar-panel-white",
        className: "bar-mode-panel",
        role: "tabpanel",
        "aria-labelledby": "bar-tab-white",
      },
      whitePresetRow,
      createEl(
        "div",
        { className: "ha-slider-row" },
        createEl(
          "div",
          { className: "ha-slider-head" },
          createEl("label", { for: "bar-white-brightness", text: "Brightness" }),
          ui.whiteBrightVal
        ),
        ui.whiteBrightInput
      ),
      createEl(
        "div",
        { className: "ha-slider-row" },
        createEl(
          "div",
          { className: "ha-slider-head" },
          createEl("label", { for: "bar-colour-temp", text: "Warmth" }),
          ui.ctVal
        ),
        ui.ctInput
      )
    );

    // Colour mode panel
    const swatchGrid = createEl(
      "div",
      { className: "bar-swatch-grid", role: "group", "aria-label": "Quick colours" },
      COLOUR_SWATCHES.map((swatch) => {
        const dot = createEl("span", {
          className: "bar-swatch-dot",
          "aria-hidden": "true",
          style: { background: hsvToCss(swatch.hue, swatch.sat, swatch.val) },
        });
        const btn = createEl(
          "button",
          { type: "button", className: "ha-btn bar-swatch-btn" },
          dot,
          createEl("span", { text: swatch.label })
        );
        btn.addEventListener("click", () => handleColourSwatch(swatch, btn));
        return btn;
      })
    );

    ui.colourPreview = createEl("span", { className: "bar-colour-preview", "aria-hidden": "true" });
    ui.hueVal = createEl("span", { className: "muted small", text: "228\u00b0" });
    ui.hueInput = createEl("input", {
      type: "range",
      id: "bar-colour-hue",
      className: "ha-range bar-range-hue",
      min: "0",
      max: "360",
      step: "1",
      value: "228",
    });
    ui.hueInput.addEventListener("input", () => {
      draft.hue = clampInt(ui.hueInput.value, 0, 360);
      syncDraftReadouts();
      sendWhiteDebounced.cancel();
      sendColourDebounced(draft.hue, draft.sat, draft.val, false);
    });
    bindRangeLifecycle(ui.hueInput, () => sendColourDebounced.flush());

    ui.satVal = createEl("span", { className: "muted small", text: "100%" });
    ui.satInput = createEl("input", {
      type: "range",
      id: "bar-colour-sat",
      className: "ha-range bar-range-sat",
      min: "0",
      max: "1000",
      step: "10",
      value: "1000",
    });
    ui.satInput.addEventListener("input", () => {
      draft.sat = clampInt(ui.satInput.value, 0, 1000);
      syncDraftReadouts();
      sendWhiteDebounced.cancel();
      sendColourDebounced(draft.hue, draft.sat, draft.val, false);
    });
    bindRangeLifecycle(ui.satInput, () => sendColourDebounced.flush());

    ui.colValText = createEl("span", { className: "muted small", text: "85%" });
    ui.colValInput = createEl("input", {
      type: "range",
      id: "bar-colour-val",
      className: "ha-range bar-range-val",
      min: "10",
      max: "1000",
      step: "10",
      value: "850",
    });
    ui.colValInput.addEventListener("input", () => {
      draft.val = clampInt(ui.colValInput.value, 10, 1000);
      syncDraftReadouts();
      sendWhiteDebounced.cancel();
      sendColourDebounced(draft.hue, draft.sat, draft.val, true);
    });
    bindRangeLifecycle(ui.colValInput, () => sendColourDebounced.flush());

    ui.panelColour = createEl(
      "div",
      {
        id: "bar-panel-colour",
        className: "bar-mode-panel",
        role: "tabpanel",
        "aria-labelledby": "bar-tab-colour",
        hidden: true,
      },
      swatchGrid,
      createEl(
        "div",
        { className: "ha-slider-row" },
        createEl(
          "div",
          { className: "ha-slider-head" },
          createEl("label", { className: "bar-hue-label", for: "bar-colour-hue" }, ui.colourPreview, "Hue"),
          ui.hueVal
        ),
        ui.hueInput
      ),
      createEl(
        "div",
        { className: "ha-slider-row" },
        createEl(
          "div",
          { className: "ha-slider-head" },
          createEl("label", { for: "bar-colour-sat", text: "Saturation" }),
          ui.satVal
        ),
        ui.satInput
      ),
      createEl(
        "div",
        { className: "ha-slider-row" },
        createEl(
          "div",
          { className: "ha-slider-head" },
          createEl("label", { for: "bar-colour-val", text: "Brightness" }),
          ui.colValText
        ),
        ui.colValInput
      )
    );

    // Ceiling layout header & tap-mode switcher
    ui.tapSelectBtn = createEl("button", {
      type: "button",
      className: "ha-btn bar-tap-btn is-active",
      "aria-pressed": "true",
      text: "Select",
      onClick: () => setTapMode("select"),
    });
    ui.tapToggleBtn = createEl("button", {
      type: "button",
      className: "ha-btn bar-tap-btn",
      "aria-pressed": "false",
      text: "Toggle",
      onClick: () => setTapMode("toggle"),
    });

    const layoutHead = createEl(
      "div",
      { className: "bar-layout-head" },
      createEl("span", { className: "ha-field-label bar-layout-label", text: "Ceiling layout" }),
      createEl(
        "div",
        { className: "bar-tap-switch", role: "group", "aria-label": "Bulb tap action" },
        ui.tapSelectBtn,
        ui.tapToggleBtn
      )
    );

    ui.nookTarget = createEl("div", { className: "bar-nook-target", text: "All downlights" });
    ui.nookHint = createEl("p", { className: "muted small bar-nook-hint" });
    ui.clearBtn = createEl("button", {
      type: "button",
      className: "ha-btn ha-btn-ghost bar-clear-btn",
      text: "Target all",
      hidden: true,
      onClick: clearSelection,
    });
    ui.nook = createEl(
      "div",
      { className: "bar-l-nook" },
      createEl("span", { className: "ha-field-label bar-nook-kicker", text: "Target" }),
      ui.nookTarget,
      ui.nookHint,
      ui.clearBtn
    );

    ui.fallbackTargetBar = createEl("div", { hidden: true });
    ui.slotGrid = createEl("div", { className: "bar-l-grid", role: "group", "aria-label": "Individual bar downlights" });

    ui.controlsWrap = createEl(
      "div",
      { className: "bar-controls-wrap" },
      ui.effectBanner,
      powerRow,
      tabBar,
      ui.panelWhite,
      ui.panelColour,
      createEl("div", { className: "bar-layout-section" }, layoutHead, ui.fallbackTargetBar, ui.slotGrid)
    );

    container.replaceChildren(ui.disabledNote, ui.controlsWrap);
    built = true;
    syncDraftReadouts();
  }

  function render(slice) {
    if (!container || !slice) {
      return;
    }
    latestSlice = slice;
    latestBulbs = Array.isArray(slice.bulbs)
      ? [...slice.bulbs].sort((a, b) => Number(a.slot) - Number(b.slot))
      : [];

    const validSlots = new Set(latestBulbs.map((b) => Number(b.slot)));
    for (const s of [...selectedSlots]) {
      if (!validSlots.has(s)) {
        selectedSlots.delete(s);
      }
    }

    buildDom();

    const enabled = slice.enabled !== false;
    ui.disabledNote.hidden = enabled;
    ui.controlsWrap.hidden = !enabled;
    if (!enabled) {
      return;
    }

    ui.effectBanner.hidden = !slice.effect_active;
    syncDraftFromServer(false);
    setActiveTab(activeTab);
    syncPowerBar();
    syncSlotGrid();
  }

  dashboard.onRender("bar_lights", render);
}
