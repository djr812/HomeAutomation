// Scenes card and Lightning Chaser sub-panel.

import {
  createEl,
  debounce,
  formatBrisbaneTime,
  showToast,
} from "./api.js?v=1";

const PROFILE_ORDER = ["close", "mid", "far"];

const SKIP_LABELS = {
  out_of_range: "Strike out of range",
  lights_off: "Bar lights are off",
  muted_in_darts: "Muted during Darts mode",
  cooldown: "Cooldown active",
  disabled: "Lightning chaser disabled",
  already_running: "Sweep already running",
  no_online_bulbs: "No online bar bulbs",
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

export function mountScenesAndLightning(dashboard) {
  // ── Scenes state & rendering ─────────────────────────────────────────────
  const scenesContainer = document.getElementById("scenes-body");
  let includeAircon = false;
  let activeSceneRequest = null;

  async function triggerScene(scene, button) {
    const withAircon = Boolean(scene.supports_include_aircon && includeAircon);
    const body = scene.supports_include_aircon ? { include_aircon: withAircon } : {};

    activeSceneRequest = scene.slug;
    const res = await dashboard.sendCommand(
      `/api/scenes/${encodeURIComponent(scene.slug)}`,
      body,
      { domain: "scenes", button }
    );
    activeSceneRequest = null;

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
    } else {
      showToast(`Scene "${scene.label}" activated.`, "ok");
    }

    const current = dashboard.getState().scenes;
    if (current) {
      renderScenes(current, dashboard.getState());
    }
  }

  function renderScenes(slice, fullState) {
    if (!scenesContainer || !slice) {
      return;
    }
    const list = Array.isArray(slice.scenes) ? slice.scenes : [];
    if (list.length === 0) {
      scenesContainer.replaceChildren(
        createEl("p", { className: "muted small dash-loading-note", text: "No scenes configured." })
      );
      return;
    }

    const dartsActive = Boolean(slice.darts_mode || fullState?.lightning?.darts_mode);
    const muteInDarts = fullState?.lightning?.mute_in_darts !== false;
    const supportsAcOff = list.some((scene) => scene.supports_include_aircon);

    const grid = createEl("div", { className: "scenes-grid" });
    for (const scene of list) {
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
          text: muteInDarts ? "Lightning muted" : "Active",
        });
      } else if (isAllOff && includeAircon) {
        badge = createEl("span", {
          className: "scene-btn-badge scene-btn-badge-danger",
          text: "+ A/C",
        });
      }

      const descText =
        isAllOff && includeAircon
          ? "Turns off bar downlights, unlocked plugs, and Living/Media Room A/C."
          : scene.description || "";

      const btn = createEl(
        "button",
        {
          type: "button",
          className: classes.join(" "),
          "aria-pressed": isActive ? "true" : "false",
          disabled: activeSceneRequest !== null && activeSceneRequest !== scene.slug,
          dataset: { scene: scene.slug },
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

    const children = [grid];

    const footerItems = [];
    if (supportsAcOff) {
      const acCheck = createEl("input", {
        type: "checkbox",
        id: "scene-include-aircon",
        checked: includeAircon,
      });
      acCheck.addEventListener("change", () => {
        includeAircon = acCheck.checked;
        const current = dashboard.getState().scenes;
        if (current) {
          renderScenes(current, dashboard.getState());
        }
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
      const msg = errEntries.map(([k, v]) => `${k}: ${v}`).join(" | ");
      children.push(
        createEl("div", {
          className: "ha-alert ha-alert-warn scenes-errors",
          role: "alert",
          text: `Last scene warnings \u2014 ${msg}`,
        })
      );
    }

    scenesContainer.replaceChildren(...children);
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

    let text;
    let variant;
    if (latestLt.running) {
      const label = latestLt.active_profile ? formatProfileName(latestLt.active_profile) : "Active";
      text = `Sweeping \u00b7 ${label}`;
      variant = "ha-pill-accent";
    } else if (!latestLt.enabled) {
      text = "Disabled";
      variant = "ha-pill-muted";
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

  // Register live listeners (lightning also refreshes the Darts mute badge on Scenes)
  dashboard.onRender("scenes", renderScenes);
  dashboard.onRender("lightning", (slice, fullState) => {
    renderLightning(slice);
    if (fullState.scenes) {
      renderScenes(fullState.scenes, fullState);
    }
  });
}
