// Smart Plugs card: dynamic tiles, group actions, All Off, lock guard, countdown (DP 9), and relay recovery (DP 38).

import {
  apiPost,
  createEl,
  showToast,
} from "./api.js?v=1";

const COUNTDOWN_PRESETS_MIN = [
  { label: "15m", minutes: 15 },
  { label: "30m", minutes: 30 },
  { label: "1h", minutes: 60 },
  { label: "2h", minutes: 120 },
  { label: "4h", minutes: 240 },
];

const GUARDED_OFF_PLUGS = {
  pool_table_lights: "⚠ Keep On — Smart Bulbs",
};

const RELAY_MODES = [
  { value: "off", label: "Stay off" },
  { value: "on", label: "Turn on" },
  { value: "memory", label: "Last state" },
];

const SVG_NS = "http://www.w3.org/2000/svg";

function makeSvg(className, childrenSpec) {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "2.1");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("class", className);
  for (const [tag, attrs] of childrenSpec) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) {
      node.setAttribute(k, v);
    }
    svg.append(node);
  }
  return svg;
}

function makePowerIcon() {
  return makeSvg("ha-icon plug-power-icon", [
    ["line", { x1: "12", y1: "2.5", x2: "12", y2: "12" }],
    ["path", { d: "M18.36 6.64a9 9 0 1 1-12.73 0" }],
  ]);
}

function makeLockIcon() {
  return makeSvg("plug-lock-icon", [
    ["rect", { x: "4", y: "11", width: "16", height: "10", rx: "2" }],
    ["path", { d: "M8 11V7a4 4 0 0 1 8 0v4" }],
  ]);
}

function makeRefreshIcon() {
  return makeSvg("ha-icon", [
    ["path", { d: "M21 12a9 9 0 1 1-2.64-6.36" }],
    ["polyline", { points: "21 3 21 9 15 9" }],
  ]);
}

function formatGroupName(slug) {
  return String(slug || "")
    .replace(/[_-]+/g, " ")
    .replace(/\b\w/g, (ch) => ch.toUpperCase());
}

function getPlugDisplayName(plug) {
  return plug.name || plug.label || plug.slug;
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

function formatNumber(value, decimals, unit) {
  if (value === null || value === undefined || value === "") {
    return "\u2014";
  }
  const num = Number(value);
  if (!Number.isFinite(num)) {
    return "\u2014";
  }
  const text = decimals > 0 ? num.toFixed(decimals) : String(Math.round(num));
  return `${text} ${unit}`;
}

function relayLabelFor(mode) {
  const match = RELAY_MODES.find((item) => item.value === mode);
  return match ? match.label : "";
}

function isBusy(btn) {
  return Boolean(btn && btn.classList.contains("is-busy"));
}

export function mountPlugs(dashboard) {
  const container = document.getElementById("plugs-body");
  let built = false;
  let latestSlice = null;
  let latestPlugs = [];
  const latestBySlug = new Map();
  const confirmOffTimers = new Map();

  function clearConfirmOff(slug) {
    const entry = confirmOffTimers.get(slug);
    if (!entry) return;
    window.clearTimeout(entry.timer);
    confirmOffTimers.delete(slug);
    if (entry.button) {
      entry.button.classList.remove("is-confirm-off");
      const stateEl = entry.button.querySelector(".plug-power-state");
      const subEl = entry.button.querySelector(".plug-power-sub");
      const plug = latestBySlug.get(slug);
      if (plug && stateEl && subEl) {
        stateEl.textContent = plug.on ? "On" : "Off";
        subEl.textContent = plug.on ? "Tap to turn off" : "Tap to turn on";
      }
    }
  }

  let groupSig = "";
  let plugOrderSig = "";
  let countdownAnchorMs = 0;
  let countdownTimer = null;

  const ui = {
    disabledNote: null,
    emptyNote: null,
    wrap: null,
    toolbar: null,
    groupsWrap: null,
    groupNodes: new Map(),
    allOffBtn: null,
    grid: null,
    cardNodes: new Map(),
    footer: null,
  };

  function stopCountdownTimer() {
    if (countdownTimer !== null) {
      window.clearInterval(countdownTimer);
      countdownTimer = null;
    }
  }

  function getRemainingSeconds(plug) {
    const base = Number(plug?.countdown || 0);
    if (!Number.isFinite(base) || base <= 0) {
      return 0;
    }
    const elapsed = (Date.now() - countdownAnchorMs) / 1000;
    return Math.max(0, base - elapsed);
  }

  function syncAfterCommand(slug = null) {
    if (!built || !latestSlice) {
      return;
    }
    syncToolbar();
    if (slug) {
      const plug = latestBySlug.get(slug);
      if (plug) {
        syncPlugCard(plug);
      }
      return;
    }
    for (const plug of latestPlugs) {
      syncPlugCard(plug);
    }
  }

  async function handleAllOff() {
    const res = await dashboard.sendCommand(
      "/api/plugs/all-off",
      {},
      { domain: "plugs", button: ui.allOffBtn }
    );
    syncAfterCommand();
    if (!res) {
      return;
    }
    const skipped = Array.isArray(res.skipped_locked) ? res.skipped_locked.length : 0;
    if (skipped === 0) {
      showToast("All smart plugs turned off.", "ok");
    }
  }

  async function handleGroupPower(group, turnOn, button) {
    const res = await dashboard.sendCommand(
      `/api/plugs/groups/${encodeURIComponent(group)}/power`,
      { on: turnOn },
      { domain: "plugs", button }
    );
    syncAfterCommand();
    if (!res) {
      return;
    }
    const skipped = Array.isArray(res.skipped_locked) ? res.skipped_locked.length : 0;
    if (skipped === 0) {
      showToast(`${formatGroupName(group)} turned ${turnOn ? "on" : "off"}.`, "ok");
    }
  }

  async function handlePlugPower(slug, button) {
    const plug = latestBySlug.get(slug);
    if (!plug || !plug.online || plug.locked) {
      return;
    }
    if (plug.on && GUARDED_OFF_PLUGS[slug]) {
      if (!confirmOffTimers.has(slug)) {
        button.classList.add("is-confirm-off");
        const stateEl = button.querySelector(".plug-power-state");
        const subEl = button.querySelector(".plug-power-sub");
        if (stateEl) stateEl.textContent = "Confirm Off?";
        if (subEl) subEl.textContent = "Tap again to cut power";
        showToast("Tap again within 3.5s to cut mains power to smart bulbs.", "warn");
        const timer = window.setTimeout(() => clearConfirmOff(slug), 3500);
        confirmOffTimers.set(slug, { timer, button });
        return;
      }
      clearConfirmOff(slug);
    }
    await dashboard.sendCommand(
      `/api/plugs/${encodeURIComponent(slug)}/power`,
      { on: !plug.on },
      { domain: "plugs", button }
    );
    syncAfterCommand(slug);
  }

  async function handlePlugRefresh(slug, button) {
    const plug = latestBySlug.get(slug);
    const label = plug ? getPlugDisplayName(plug) : slug;
    await dashboard.sendCommand(
      `/api/plugs/${encodeURIComponent(slug)}/refresh`,
      {},
      { domain: "plugs", button, successMessage: `${label} refreshed.` }
    );
    syncAfterCommand(slug);
  }

  async function handleSetCountdown(slug, seconds, button, onSuccess = null) {
    const plug = latestBySlug.get(slug);
    if (!plug || !plug.online || plug.locked) {
      return;
    }
    const clamped = Math.max(0, Math.min(86400, Math.round(Number(seconds))));
    const res = await dashboard.sendCommand(
      `/api/plugs/${encodeURIComponent(slug)}/countdown`,
      { seconds: clamped },
      { domain: "plugs", button }
    );
    syncAfterCommand(slug);
    if (!res) {
      return;
    }
    if (typeof onSuccess === "function") {
      onSuccess();
    }
    const name = getPlugDisplayName(latestBySlug.get(slug) || plug);
    if (clamped === 0) {
      showToast(`${name} countdown cancelled.`, "info");
    } else {
      const action = (latestBySlug.get(slug) || plug).on ? "off" : "on";
      showToast(`${name} will turn ${action} in ${formatCountdown(clamped)}.`, "ok");
    }
  }

  function handleCustomCountdown(slug, entry) {
    const plug = latestBySlug.get(slug);
    if (!plug || !plug.online || plug.locked) {
      return;
    }
    const raw = entry.cdInput.value.trim();
    const mins = Number.parseInt(raw, 10);
    if (!/^\d+$/.test(raw) || !Number.isFinite(mins) || mins < 1 || mins > 1440) {
      showToast("Enter a whole number of minutes between 1 and 1440 (24 hours).", "warn");
      entry.cdInput.focus();
      return;
    }
    handleSetCountdown(slug, mins * 60, entry.cdSetBtn, () => {
      entry.cdInput.value = "";
    });
  }

  async function handleRelayStatus(slug, mode, button) {
    const plug = latestBySlug.get(slug);
    if (!plug || !plug.online || plug.locked || plug.relay_status === mode) {
      return;
    }
    const res = await dashboard.sendCommand(
      `/api/plugs/${encodeURIComponent(slug)}/relay-status`,
      { mode },
      { domain: "plugs", button }
    );
    syncAfterCommand(slug);
    if (res) {
      const name = getPlugDisplayName(latestBySlug.get(slug) || plug);
      showToast(`${name} power recovery set to ${relayLabelFor(mode) || mode}.`, "ok");
    }
  }

  function ensureGroups(groups) {
    const sig = JSON.stringify(groups);
    if (sig === groupSig) {
      return;
    }
    groupSig = sig;
    ui.groupNodes.clear();

    const nodes = groups.map((group) => {
      const pretty = formatGroupName(group);
      const btnOn = createEl("button", {
        type: "button",
        className: "ha-btn plugs-group-btn",
        text: "On",
        "aria-label": `Turn ${pretty} plugs on`,
        dataset: { group, action: "on" },
      });
      const btnOff = createEl("button", {
        type: "button",
        className: "ha-btn plugs-group-btn",
        text: "Off",
        "aria-label": `Turn ${pretty} plugs off`,
        dataset: { group, action: "off" },
      });
      btnOn.addEventListener("click", () => handleGroupPower(group, true, btnOn));
      btnOff.addEventListener("click", () => handleGroupPower(group, false, btnOff));

      ui.groupNodes.set(group, { btnOn, btnOff });
      return createEl(
        "div",
        { className: "plugs-group-ctrl", role: "group", "aria-label": `${pretty} plug group` },
        createEl("span", { className: "plugs-group-name", text: pretty }),
        btnOn,
        btnOff
      );
    });

    ui.groupsWrap.replaceChildren(...nodes);
    ui.groupsWrap.hidden = groups.length === 0;
  }

  function syncToolbar() {
    const groups = Array.isArray(latestSlice?.groups) ? latestSlice.groups : [];
    ensureGroups(groups);

    for (const [group, entry] of ui.groupNodes.entries()) {
      const members = latestPlugs.filter(
        (p) => Array.isArray(p.groups) && p.groups.includes(group)
      );
      const actionable = members.filter((p) => p.online && !p.locked);
      const allOn = actionable.length > 0 && actionable.every((p) => p.on);
      const anyOn = actionable.some((p) => p.on);

      if (!isBusy(entry.btnOn)) {
        entry.btnOn.disabled = actionable.length === 0;
      }
      if (!isBusy(entry.btnOff)) {
        entry.btnOff.disabled = actionable.length === 0;
      }
      entry.btnOn.classList.toggle("ha-btn-on", allOn);
      entry.btnOff.classList.toggle("is-dimmed", !anyOn && actionable.length > 0);
    }

    const unlockedOnline = latestPlugs.filter((p) => p.online && !p.locked);
    const anyUnlockedOn = unlockedOnline.some((p) => p.on);
    if (!isBusy(ui.allOffBtn)) {
      ui.allOffBtn.disabled = unlockedOnline.length === 0;
    }
    ui.allOffBtn.classList.toggle("ha-btn-danger", anyUnlockedOn);
  }

  function buildPlugCard(plug) {
    const slug = plug.slug;
    const safeId = String(slug).replace(/[^a-zA-Z0-9_-]/g, "_");

    const nameEl = createEl("h3", { className: "plug-name", text: getPlugDisplayName(plug) });
    const subEl = createEl("div", { className: "muted small plug-sub" });

    const lockPill = createEl(
      "span",
      { className: "ha-pill ha-pill-warn plug-lock-pill", hidden: true },
      makeLockIcon(),
      createEl("span", { text: "Locked" })
    );
    const offlinePill = createEl("span", {
      className: "ha-pill ha-pill-offline",
      text: "Offline",
      hidden: true,
    });
    const cdPill = createEl("span", {
      className: "ha-pill ha-pill-accent plug-cd-pill",
      hidden: true,
    });

    const refreshBtn = createEl(
      "button",
      {
        type: "button",
        className: "ha-btn ha-btn-ghost ha-btn-icon",
        "aria-label": `Refresh ${getPlugDisplayName(plug)}`,
        title: "Refresh plug",
      },
      makeRefreshIcon()
    );
    refreshBtn.addEventListener("click", () => handlePlugRefresh(slug, refreshBtn));

    const head = createEl(
      "div",
      { className: "plug-head" },
      createEl("div", { className: "plug-title-wrap" }, nameEl, subEl),
      createEl("div", { className: "plug-head-right" }, cdPill, lockPill, offlinePill, refreshBtn)
    );

    const guardMsg = GUARDED_OFF_PLUGS[slug];
    const guardWarnEl = guardMsg
      ? createEl("div", { className: "plug-guard-warn", role: "note", text: guardMsg })
      : null;

    const errorEl = createEl("div", {
      className: "ha-alert ha-alert-warn plug-error",
      role: "status",
      hidden: true,
    });

    const powerState = createEl("span", { className: "plug-power-state", text: "Off" });
    const powerSub = createEl("span", { className: "plug-power-sub", text: "Tap to turn on" });
    const powerBtn = createEl(
      "button",
      {
        type: "button",
        className: "ha-btn plug-power-btn",
        "aria-pressed": "false",
      },
      makePowerIcon(),
      createEl("span", { className: "plug-power-copy" }, powerState, powerSub)
    );
    powerBtn.addEventListener("click", () => handlePlugPower(slug, powerBtn));

    const powerVal = createEl("span", { className: "plug-metric-val", text: "0.0 W" });
    const voltVal = createEl("span", { className: "plug-metric-val", text: "\u2014" });
    const currVal = createEl("span", { className: "plug-metric-val", text: "\u2014" });
    const metricsRow = createEl(
      "div",
      { className: "plug-metrics" },
      createEl(
        "div",
        { className: "plug-metric" },
        createEl("span", { className: "ha-field-label plug-metric-label", text: "Power" }),
        powerVal
      ),
      createEl(
        "div",
        { className: "plug-metric" },
        createEl("span", { className: "ha-field-label plug-metric-label", text: "Voltage" }),
        voltVal
      ),
      createEl(
        "div",
        { className: "plug-metric" },
        createEl("span", { className: "ha-field-label plug-metric-label", text: "Current" }),
        currVal
      )
    );

    // Collapsible hardware countdown (DP 9) & relay power recovery (DP 38)
    const drawerHint = createEl("span", { className: "muted small plug-drawer-hint" });
    const lockedNote = createEl("p", {
      className: "muted small plug-locked-note",
      text: "This plug is locked in config.yaml. Power, timer, and recovery writes are blocked.",
      hidden: true,
    });

    const cdActiveText = createEl("span", { className: "plug-cd-active-text" });
    const cdClearBtn = createEl("button", {
      type: "button",
      className: "ha-btn ha-btn-danger",
      text: "Clear",
    });
    cdClearBtn.addEventListener("click", () => handleSetCountdown(slug, 0, cdClearBtn));
    const cdActiveRow = createEl(
      "div",
      { className: "plug-cd-active", role: "status", hidden: true },
      cdActiveText,
      cdClearBtn
    );

    const cdPresetButtons = COUNTDOWN_PRESETS_MIN.map((preset) => {
      const btn = createEl("button", {
        type: "button",
        className: "ha-btn plug-cd-chip",
        text: preset.label,
      });
      btn.addEventListener("click", () => handleSetCountdown(slug, preset.minutes * 60, btn));
      return btn;
    });

    const cdInput = createEl("input", {
      type: "number",
      id: `plug-cd-${safeId}`,
      className: "plug-cd-input",
      min: "1",
      max: "1440",
      step: "1",
      inputmode: "numeric",
      placeholder: "Minutes (1\u20131440)",
      "aria-label": `Custom countdown minutes for ${getPlugDisplayName(plug)}`,
    });
    const cdSetBtn = createEl("button", {
      type: "button",
      className: "ha-btn",
      text: "Set timer",
    });

    const relayButtons = new Map();
    const relayRow = createEl(
      "div",
      { className: "plug-relay-grid", role: "group", "aria-label": "After power outage" },
      RELAY_MODES.map((opt) => {
        const btn = createEl("button", {
          type: "button",
          className: "ha-btn plug-relay-btn",
          text: opt.label,
          dataset: { relayMode: opt.value },
        });
        btn.addEventListener("click", () => handleRelayStatus(slug, opt.value, btn));
        relayButtons.set(opt.value, btn);
        return btn;
      })
    );

    const drawer = createEl(
      "details",
      { className: "ha-drawer plug-drawer", id: `plug-drawer-${safeId}` },
      createEl(
        "summary",
        {},
        createEl("span", { text: "Timer & power recovery" }),
        createEl(
          "span",
          { className: "plug-summary-right" },
          drawerHint,
          createEl("span", { className: "plug-chevron", "aria-hidden": "true", text: "\u25be" })
        )
      ),
      createEl(
        "div",
        { className: "ha-drawer-body" },
        lockedNote,
        createEl(
          "div",
          {},
          createEl("label", {
            className: "ha-field-label",
            for: `plug-cd-${safeId}`,
            text: "Hardware countdown timer",
          }),
          cdActiveRow,
          createEl("div", { className: "plug-cd-presets" }, cdPresetButtons),
          createEl("div", { className: "plug-cd-custom" }, cdInput, cdSetBtn)
        ),
        createEl(
          "div",
          {},
          createEl("span", { className: "ha-field-label", text: "After power outage" }),
          relayRow
        )
      )
    );

    const tile = createEl(
      "section",
      { className: "plug-tile", dataset: { slug }, "aria-label": getPlugDisplayName(plug) },
      head,
      ...(guardWarnEl ? [guardWarnEl] : []),
      errorEl,
      powerBtn,
      metricsRow,
      drawer
    );

    const entry = {
      tile,
      nameEl,
      subEl,
      lockPill,
      offlinePill,
      cdPill,
      refreshBtn,
      errorEl,
      powerBtn,
      powerState,
      powerSub,
      metricsRow,
      powerVal,
      voltVal,
      currVal,
      drawerHint,
      lockedNote,
      cdActiveRow,
      cdActiveText,
      cdClearBtn,
      cdPresetButtons,
      cdInput,
      cdSetBtn,
      relayButtons,
    };

    cdSetBtn.addEventListener("click", () => handleCustomCountdown(slug, entry));
    cdInput.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        handleCustomCountdown(slug, entry);
      }
    });

    return entry;
  }

  function ensurePlugCards() {
    const sig = JSON.stringify(latestPlugs.map((p) => p.slug));
    if (sig === plugOrderSig) {
      return;
    }
    plugOrderSig = sig;
    const activeSlugs = new Set(latestPlugs.map((p) => p.slug));

    for (const slug of [...ui.cardNodes.keys()]) {
      if (!activeSlugs.has(slug)) {
        ui.cardNodes.delete(slug);
      }
    }

    const orderedTiles = latestPlugs.map((plug) => {
      let entry = ui.cardNodes.get(plug.slug);
      if (!entry) {
        entry = buildPlugCard(plug);
        ui.cardNodes.set(plug.slug, entry);
      }
      return entry.tile;
    });

    ui.grid.replaceChildren(...orderedTiles);
  }

  function updatePlugCountdownDisplay(plug, entry) {
    const hasServerCountdown = Number(plug.countdown || 0) > 0;
    const rem = getRemainingSeconds(plug);
    const show = hasServerCountdown && rem >= 0;
    const nextAction = plug.on ? "Off" : "On";
    const formatted = formatCountdown(rem);

    if (show) {
      entry.cdPill.textContent = `${nextAction} ${formatted}`;
      entry.cdPill.hidden = false;
      entry.cdActiveText.textContent = `Scheduled to turn ${nextAction.toLowerCase()} in ${formatted}`;
      entry.cdActiveRow.hidden = false;
    } else {
      entry.cdPill.hidden = true;
      entry.cdActiveRow.hidden = true;
    }

    const hintParts = [];
    if (show) {
      hintParts.push(`${nextAction} ${formatted}`);
    }
    const relayText = relayLabelFor(plug.relay_status);
    if (relayText) {
      hintParts.push(relayText);
    }
    entry.drawerHint.textContent = hintParts.join(" \u00b7 ") || "Configure";

    return rem;
  }

  function tickCountdowns() {
    let anyRemaining = false;
    for (const plug of latestPlugs) {
      const entry = ui.cardNodes.get(plug.slug);
      if (!entry) {
        continue;
      }
      if (updatePlugCountdownDisplay(plug, entry) > 0) {
        anyRemaining = true;
      }
    }
    if (!anyRemaining) {
      stopCountdownTimer();
    }
  }

  function syncPlugCard(plug) {
    const entry = ui.cardNodes.get(plug.slug);
    if (!entry) {
      return;
    }
    const displayName = getPlugDisplayName(plug);
    const online = Boolean(plug.online);
    const locked = Boolean(plug.locked);
    const isOn = Boolean(plug.on);
    const canWrite = online && !locked;

    const seasonalInUse = Boolean(latestSlice && latestSlice.seasonal_in_use);
    const quietSeasonal = Boolean(plug.seasonal) && !online && !seasonalInUse;

    entry.tile.classList.toggle("is-on", online && isOn);
    entry.tile.classList.toggle("is-offline", !online && !quietSeasonal);
    entry.tile.classList.toggle("is-seasonal-stored", quietSeasonal);
    entry.tile.classList.toggle("is-locked", locked);
    entry.tile.setAttribute("aria-label", displayName);

    entry.nameEl.textContent = displayName;
    const subParts = [];
    if (plug.label && plug.label !== displayName) {
      subParts.push(plug.label);
    }
    if (Array.isArray(plug.groups) && plug.groups.length > 0) {
      subParts.push(plug.groups.map(formatGroupName).join(", "));
    }
    entry.subEl.textContent = subParts.join(" \u00b7 ");
    entry.subEl.hidden = subParts.length === 0;

    entry.lockPill.hidden = !locked;
    entry.offlinePill.hidden = online || quietSeasonal;
    entry.refreshBtn.setAttribute("aria-label", `Refresh ${displayName}`);

    if (quietSeasonal) {
      entry.errorEl.hidden = true;
    } else if (!online && plug.last_error) {
      entry.errorEl.textContent = `Offline: ${plug.last_error}`;
      entry.errorEl.hidden = false;
    } else if (plug.last_error) {
      entry.errorEl.textContent = plug.last_error;
      entry.errorEl.hidden = false;
    } else {
      entry.errorEl.hidden = true;
    }

    if (!isBusy(entry.powerBtn)) {
      entry.powerBtn.disabled = !canWrite;
    }
    entry.powerBtn.classList.toggle("ha-btn-on", online && isOn);
    entry.powerBtn.setAttribute("aria-pressed", isOn ? "true" : "false");
    entry.powerBtn.setAttribute(
      "aria-label",
      locked
        ? `${displayName} is locked`
        : isOn
          ? `Turn ${displayName} off`
          : `Turn ${displayName} on`
    );
    entry.powerState.textContent = isOn ? "On" : "Off";
    entry.powerSub.textContent = locked
      ? "Locked in config"
      : quietSeasonal
        ? "Seasonal (stored)"
        : !online
          ? "Offline"
          : isOn
            ? "Tap to turn off"
            : "Tap to turn on";

    const hasMeter = plug.metering !== false;
    entry.metricsRow.hidden = !hasMeter;
    if (hasMeter) {
      const watts = Number(plug.power_w);
      entry.powerVal.textContent = formatNumber(plug.power_w, 1, "W");
      entry.powerVal.classList.toggle("is-active", online && Number.isFinite(watts) && watts > 0);
      entry.voltVal.textContent = formatNumber(plug.voltage_v, 1, "V");
      entry.currVal.textContent = formatNumber(plug.current_ma, 0, "mA");
      const ma = Number(plug.current_ma);
      entry.currVal.title = Number.isFinite(ma) && ma >= 1000 ? `${(ma / 1000).toFixed(2)} A` : "";
    }

    entry.lockedNote.hidden = !locked;
    entry.cdInput.disabled = !canWrite;
    if (!isBusy(entry.cdSetBtn)) {
      entry.cdSetBtn.disabled = !canWrite;
    }
    if (!isBusy(entry.cdClearBtn)) {
      entry.cdClearBtn.disabled = !canWrite;
    }
    for (const btn of entry.cdPresetButtons) {
      if (!isBusy(btn)) {
        btn.disabled = !canWrite;
      }
    }

    for (const [mode, btn] of entry.relayButtons.entries()) {
      const active = plug.relay_status === mode;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-pressed", active ? "true" : "false");
      if (!isBusy(btn)) {
        btn.disabled = !canWrite;
      }
    }

    updatePlugCountdownDisplay(plug, entry);
  }

  function buildDom() {
    if (!container || built) {
      return;
    }

    ui.disabledNote = createEl("p", {
      className: "muted small dash-loading-note",
      text: "Smart plugs are disabled in config.yaml.",
      hidden: true,
    });

    ui.emptyNote = createEl("p", {
      className: "muted small dash-loading-note",
      hidden: true,
    });

    ui.groupsWrap = createEl("div", { className: "plugs-groups" });
    ui.seasonalCheckbox = createEl("input", {
      type: "checkbox",
      className: "plugs-seasonal-checkbox",
    });
    ui.seasonalCheckbox.addEventListener("change", async () => {
      const nextVal = ui.seasonalCheckbox.checked;
      ui.seasonalCheckbox.disabled = true;
      try {
        const res = await apiPost("/api/plugs/seasonal", { in_use: nextVal });
        if (res && res.plugs) {
          render(res.plugs);
        }
        showToast(nextVal ? "Seasonal plugs marked In Use" : "Seasonal plugs set to Stored (quiet)");
      } catch (err) {
        ui.seasonalCheckbox.checked = !nextVal;
        showToast(err && err.message ? err.message : "Failed to update seasonal setting", "error");
      } finally {
        ui.seasonalCheckbox.disabled = false;
      }
    });
    ui.seasonalToggle = createEl(
      "label",
      { className: "plugs-seasonal-toggle", hidden: true },
      ui.seasonalCheckbox,
      createEl("span", { text: "Seasonal Plugs In Use" })
    );
    ui.allOffBtn = createEl("button", {
      type: "button",
      className: "ha-btn plugs-all-off-btn",
      text: "All Plugs Off",
      onClick: handleAllOff,
    });
    ui.toolbar = createEl("div", { className: "plugs-toolbar" }, ui.groupsWrap, ui.seasonalToggle, ui.allOffBtn);
    ui.grid = createEl("div", { className: "plugs-grid" });
    ui.footer = createEl("p", { className: "muted small plugs-footer" });

    ui.wrap = createEl("div", { className: "plugs-wrap" }, ui.toolbar, ui.grid, ui.footer);
    container.replaceChildren(ui.disabledNote, ui.emptyNote, ui.wrap);
    built = true;
  }

  function render(slice) {
    if (!container || !slice) {
      return;
    }
    latestSlice = slice;
    latestPlugs = Array.isArray(slice.plugs) ? slice.plugs : [];
    latestBySlug.clear();
    for (const plug of latestPlugs) {
      latestBySlug.set(plug.slug, plug);
    }
    countdownAnchorMs = Date.now();

    buildDom();

    const enabled = slice.enabled !== false;
    ui.disabledNote.hidden = enabled;
    if (!enabled) {
      ui.emptyNote.hidden = true;
      ui.wrap.hidden = true;
      stopCountdownTimer();
      return;
    }

    const spares = Number(slice.spare_count || 0);
    if (latestPlugs.length === 0) {
      ui.wrap.hidden = true;
      ui.emptyNote.textContent =
        spares > 0
          ? `No active smart plugs enabled (${spares} spare${spares === 1 ? "" : "s"} disabled in config.yaml).`
          : "No smart plugs configured.";
      ui.emptyNote.hidden = false;
      stopCountdownTimer();
      return;
    }

    ui.emptyNote.hidden = true;
    ui.wrap.hidden = false;

    const hasSeasonal = latestPlugs.some((p) => Boolean(p.seasonal));
    ui.seasonalToggle.hidden = !hasSeasonal;
    ui.seasonalCheckbox.checked = Boolean(slice.seasonal_in_use);

    syncToolbar();
    ensurePlugCards();

    let hasCountdown = false;
    for (const plug of latestPlugs) {
      syncPlugCard(plug);
      if (Number(plug.countdown || 0) > 0) {
        hasCountdown = true;
      }
    }

    if (hasCountdown && countdownTimer === null) {
      countdownTimer = window.setInterval(tickCountdowns, 1000);
    } else if (!hasCountdown) {
      stopCountdownTimer();
    }

    const footerParts = [];
    if (latestPlugs.some((p) => p.metering !== false)) {
      const totalW = Number(slice.total_power_w || 0).toFixed(1);
      footerParts.push(`Combined draw: ${totalW} W`);
    }
    if (spares > 0) {
      footerParts.push(`${spares} spare${spares === 1 ? "" : "s"} disabled in config.yaml`);
    }
    ui.footer.textContent = footerParts.join(" \u00b7 ");
    ui.footer.hidden = footerParts.length === 0;
  }

  dashboard.onRender("plugs", render);
}
