// BeatBox (Raspberry Pi 3B audio-reactive WiZ controller) modal wiring.
import { apiPost, createEl, showToast } from "./api.js?v=1";

const MODE_LABELS = {
  colour_step: "Colour Step",
  pulse: "Pulse",
  ripple: "L-Shape Ripple",
};

const PALETTE_LABELS = {
  club: "Club",
  neon: "Neon",
  sunset: "Sunset",
  ocean: "Ocean",
};

const METER_MAX_RMS = 0.30;

function rmsToPct(val) {
  const pct = (Math.max(0, Number(val) || 0) / METER_MAX_RMS) * 100;
  return Math.min(100, Math.max(0, pct));
}

export function mountBeatbox() {
  const modal = document.getElementById("modal-beatbox");
  const body = document.getElementById("beatbox-body");
  const modalBadge = document.getElementById("beatbox-summary-badge");
  const tilePill = document.getElementById("tile-beatbox-status");
  if (!modal || !body) return;

  let state = null;
  let busy = false;
  let statusTimer = null;
  let levelTimer = null;
  let lastSeenBeats = 0;

  function updateBadges(st) {
    const running = Boolean(st && st.running);
    const monitor = Boolean(st && st.monitor_only);
    const offline = Boolean(!st || st.offline);

    let label = "Standby";
    let cls = "ha-pill ha-pill-ok";
    if (offline) {
      label = "Offline";
      cls = "ha-pill ha-pill-muted";
    } else if (running && monitor) {
      label = "Mic Monitor";
      cls = "ha-pill ha-pill-warn";
    } else if (running) {
      label = `Running · ${MODE_LABELS[st.mode] || st.mode}`;
      cls = "ha-pill ha-pill-accent";
    }

    if (modalBadge) {
      modalBadge.textContent = label;
      modalBadge.className = cls;
    }
    if (tilePill) {
      tilePill.textContent = offline ? "Offline" : running ? (monitor ? "Monitor" : "Live") : "Ready";
      tilePill.className = cls;
    }
  }

  function syncLevelPolling() {
    const shouldPoll = !modal.hidden && Boolean(state && state.running && !state.offline);
    if (shouldPoll && !levelTimer) {
      fetchLevel();
      levelTimer = window.setInterval(fetchLevel, 250);
    } else if (!shouldPoll && levelTimer) {
      window.clearInterval(levelTimer);
      levelTimer = null;
    }
  }

  function applyLevelToDom(lvl) {
    const fill = document.getElementById("bb-meter-fill");
    const peak = document.getElementById("bb-meter-peak");
    const floorMark = document.getElementById("bb-meter-floor");
    const trigMark = document.getElementById("bb-meter-trigger");
    const dot = document.getElementById("bb-beat-dot");
    const readRms = document.getElementById("bb-read-rms");
    const readTrig = document.getElementById("bb-read-trig");
    const readBeats = document.getElementById("bb-read-beats");

    if (!fill) return;

    const rms = Number(lvl?.rms || 0);
    const peakRms = Number(lvl?.peak_rms || 0);
    const floor = Number(lvl?.floor ?? state?.floor ?? 0.04);
    const trig = Number(lvl?.trigger_level || floor);
    const beats = Number(lvl?.beat_count || 0);
    const age = lvl?.last_beat_age_s;

    fill.style.width = `${rmsToPct(rms).toFixed(1)}%`;
    if (peak) peak.style.left = `${rmsToPct(peakRms).toFixed(1)}%`;
    if (floorMark) floorMark.style.left = `${rmsToPct(floor).toFixed(1)}%`;
    if (trigMark) trigMark.style.left = `${rmsToPct(trig).toFixed(1)}%`;

    if (readRms) readRms.textContent = rms.toFixed(3);
    if (readTrig) readTrig.textContent = trig.toFixed(3);
    if (readBeats) readBeats.textContent = String(beats);

    if (dot) {
      const freshBeat = (age !== null && age !== undefined && Number(age) < 0.35) || beats > lastSeenBeats;
      dot.classList.toggle("is-hit", Boolean(freshBeat));
    }
    lastSeenBeats = beats;
  }

  async function fetchLevel() {
    try {
      const resp = await fetch("/api/beatbox/level", { credentials: "same-origin" });
      if (!resp.ok) return;
      const data = await resp.json();
      if (data && data.ok && data.level) {
        applyLevelToDom(data.level);
      }
    } catch {
      // Ignore transient poll errors
    }
  }

  async function fetchStatus() {
    try {
      const resp = await fetch("/api/beatbox/status", { credentials: "same-origin" });
      if (!resp.ok) {
        state = { running: false, offline: true, last_error: `HTTP ${resp.status} from /api/beatbox/status` };
        updateBadges(state);
        syncLevelPolling();
        if (!modal.hidden) render();
        return;
      }
      const data = await resp.json();
      state = data.beatbox || { running: false, offline: true };
      updateBadges(state);
      syncLevelPolling();
      if (!modal.hidden) render();
    } catch {
      state = { running: false, offline: true, last_error: "Could not reach HA backend" };
      updateBadges(state);
      syncLevelPolling();
      if (!modal.hidden) render();
    }
  }

  async function sendAction(url, payload, okMsg) {
    if (busy) return;
    busy = true;
    render();
    try {
      const res = await apiPost(url, payload || {});
      if (res && res.beatbox) {
        state = res.beatbox;
        updateBadges(state);
        syncLevelPolling();
      }
      if (res && res.ok) {
        if (okMsg) showToast(okMsg, "ok");
      } else {
        showToast((res && res.error) || "BeatBox command failed.", "error");
      }
    } catch (err) {
      showToast(err?.message || "BeatBox request failed.", "error");
    } finally {
      busy = false;
      render();
    }
  }

  function makeChipRow(title, items, activeKey, onSelect) {
    const group = createEl("div", { className: "bb-chip-row" });
    for (const [key, label] of items) {
      const isActive = key === activeKey;
      const btn = createEl("button", {
        type: "button",
        className: `ha-btn bb-chip${isActive ? " is-active" : ""}`,
        text: label,
        disabled: busy || Boolean(state?.offline),
        "aria-pressed": isActive ? "true" : "false",
      });
      btn.addEventListener("click", () => onSelect(key));
      group.append(btn);
    }
    return createEl(
      "div",
      { className: "bb-section" },
      createEl("div", { className: "bb-section-label", text: title }),
      group
    );
  }

  function render() {
    if (!state) {
      body.replaceChildren(
        createEl("p", { className: "muted small dash-loading-note", text: "Checking BeatBox…" })
      );
      return;
    }

    const offline = Boolean(state.offline);
    const running = Boolean(state.running);
    const monitor = Boolean(state.monitor_only);
    const source = state.source || "mic";
    const mode = state.mode || "colour_step";
    const palette = state.palette || "club";
    const sens = Number(state.sensitivity ?? 1.55);
    const floor = Number(state.floor ?? 0.04);
    const devs = Array.isArray(state.input_devices) ? state.input_devices : [];

    const children = [];

    if (offline) {
      children.push(
        createEl("div", {
          className: "ha-alert ha-alert-warn",
          text: `BeatBox (10.1.1.161) is unreachable${state.last_error ? `: ${state.last_error}` : "."}`,
        })
      );
    } else if (state.last_error) {
      children.push(
        createEl("div", {
          className: "ha-alert ha-alert-danger",
          text: state.last_error,
        })
      );
    }

    // Hero Controls: Start / Stop + Silent Mic Monitor
    const actionRow = createEl("div", { className: "bb-hero-actions" });

    if (running && monitor) {
      const stopMonBtn = createEl("button", {
        type: "button",
        className: "ha-btn bb-power-btn is-running",
        disabled: busy || offline,
        text: "⏹ Stop Monitor",
      });
      stopMonBtn.addEventListener("click", () => {
        sendAction("/api/beatbox/stop", { settle: false }, "Mic Monitor stopped.");
      });

      const goLiveBtn = createEl("button", {
        type: "button",
        className: "ha-btn bb-power-btn",
        disabled: busy || offline,
        text: "▶ Go Live (Lights)",
      });
      goLiveBtn.addEventListener("click", () => {
        sendAction(
          "/api/beatbox/start",
          { source, mode, palette, sensitivity: sens, floor, monitor_only: false },
          `BeatBox live (${MODE_LABELS[mode] || mode}).`
        );
      });
      actionRow.append(stopMonBtn, goLiveBtn);
    } else if (running) {
      const stopBtn = createEl("button", {
        type: "button",
        className: "ha-btn bb-power-btn is-running",
        disabled: busy || offline,
        text: "⏹ Stop BeatBox",
      });
      stopBtn.addEventListener("click", () => {
        sendAction("/api/beatbox/stop", {}, "BeatBox stopped.");
      });
      actionRow.classList.add("is-single");
      actionRow.append(stopBtn);
    } else {
      const startBtn = createEl("button", {
        type: "button",
        className: "ha-btn bb-power-btn",
        disabled: busy || offline,
        text: "▶ Start BeatBox",
      });
      startBtn.addEventListener("click", () => {
        sendAction(
          "/api/beatbox/start",
          { source, mode, palette, sensitivity: sens, floor, monitor_only: false },
          `BeatBox started (${MODE_LABELS[mode] || mode}).`
        );
      });

      const monitorBtn = createEl("button", {
        type: "button",
        className: "ha-btn bb-monitor-btn",
        disabled: busy || offline,
        text: "🎚️ Mic Monitor",
      });
      monitorBtn.addEventListener("click", () => {
        sendAction(
          "/api/beatbox/start",
          { source, mode, palette, sensitivity: sens, floor, monitor_only: true },
          "Mic Monitor started (lights untouched)."
        );
      });
      actionRow.append(startBtn, monitorBtn);
    }

    const statsText = running
      ? monitor
        ? `Silent calibration · Lights untouched · ${source === "wav" ? "Test WAV" : "USB Mic"}`
        : `${state.bulbs || 7} WiZ bulbs live · ${source === "wav" ? "Test WAV" : "USB Mic"}`
      : devs.length > 0
        ? `Mic ready: ${devs[0].name}`
        : "No USB mic detected yet — use Test WAV to preview";

    children.push(
      createEl(
        "div",
        { className: "bb-hero" },
        actionRow,
        createEl("div", { className: "muted small bb-stats", text: statsText })
      )
    );

    // Live Bass Level Meter (40–140 Hz)
    const meterTrack = createEl(
      "div",
      { className: "bb-meter-track" },
      createEl("div", { id: "bb-meter-fill", className: "bb-meter-fill", style: "width: 0%" }),
      createEl("div", { id: "bb-meter-peak", className: "bb-meter-peak", style: "left: 0%" }),
      createEl("div", {
        id: "bb-meter-floor",
        className: "bb-meter-floor",
        title: "Noise Floor",
        style: `left: ${rmsToPct(floor).toFixed(1)}%`,
      }),
      createEl("div", {
        id: "bb-meter-trigger",
        className: "bb-meter-trigger",
        title: "Dynamic Beat Trigger",
        style: `left: ${rmsToPct(floor).toFixed(1)}%`,
      })
    );

    const meterHead = createEl(
      "div",
      { className: "bb-meter-head" },
      createEl("div", { className: "bb-section-label", text: "Live Bass Meter (40–140 Hz)" }),
      createEl(
        "div",
        { className: "bb-beat-indicator" },
        createEl("span", { id: "bb-beat-dot", className: "bb-beat-dot" }),
        createEl("span", { className: "muted small", text: "Beat" })
      )
    );

    const meterReadout = createEl(
      "div",
      { className: "bb-meter-readout small muted" },
      createEl("span", {}, "RMS: ", createEl("strong", { id: "bb-read-rms", text: "0.000" })),
      createEl("span", {}, "Trigger: ", createEl("strong", { id: "bb-read-trig", text: floor.toFixed(3) })),
      createEl("span", {}, "Beats: ", createEl("strong", { id: "bb-read-beats", text: String(state.beat_count || 0) }))
    );

    const meterLegend = createEl(
      "div",
      { className: "bb-meter-legend small muted" },
      createEl("span", { className: "bb-leg-floor", text: "│ Floor" }),
      createEl("span", { className: "bb-leg-trig", text: "│ Trigger" }),
      createEl("span", { className: "bb-leg-peak", text: "│ Peak" })
    );

    children.push(
      createEl("div", { className: "bb-section bb-meter-card" }, meterHead, meterTrack, meterReadout, meterLegend)
    );

    // Source selector
    children.push(
      makeChipRow(
        "Audio Source",
        [
          ["mic", "🎤 USB Mic"],
          ["wav", "🎵 Test WAV"],
        ],
        source,
        (nextSource) => {
          state.source = nextSource;
          if (running) {
            sendAction(
              "/api/beatbox/start",
              { source: nextSource, mode, palette, sensitivity: sens, floor, monitor_only: monitor },
              `Switched to ${nextSource === "wav" ? "Test WAV" : "USB Mic"}.`
            );
          } else {
            render();
          }
        }
      )
    );

    // Mode selector
    const modes = (state.available_modes || ["colour_step", "pulse", "ripple"]).map((m) => [
      m,
      MODE_LABELS[m] || m,
    ]);
    children.push(
      makeChipRow("Visual Mode", modes, mode, (nextMode) => {
        state.mode = nextMode;
        sendAction("/api/beatbox/config", { mode: nextMode }, `Mode: ${MODE_LABELS[nextMode] || nextMode}`);
      })
    );

    // Palette selector
    const palettes = (state.available_palettes || ["club", "neon", "sunset", "ocean"]).map((p) => [
      p,
      PALETTE_LABELS[p] || p,
    ]);
    children.push(
      makeChipRow("Colour Palette", palettes, palette, (nextPal) => {
        state.palette = nextPal;
        sendAction("/api/beatbox/config", { palette: nextPal }, `Palette: ${PALETTE_LABELS[nextPal] || nextPal}`);
      })
    );

    // Tuning sliders
    const sensVal = createEl("span", { className: "bb-slider-val", text: `${sens.toFixed(2)}×` });
    const sensInput = createEl("input", {
      type: "range",
      className: "ha-range",
      min: "1.15",
      max: "2.50",
      step: "0.05",
      value: String(sens),
      disabled: busy || offline,
    });
    sensInput.addEventListener("input", () => {
      sensVal.textContent = `${Number(sensInput.value).toFixed(2)}×`;
    });
    sensInput.addEventListener("change", () => {
      const val = Number(sensInput.value);
      state.sensitivity = val;
      sendAction("/api/beatbox/config", { sensitivity: val });
    });

    const floorVal = createEl("span", { className: "bb-slider-val", text: floor.toFixed(3) });
    const floorInput = createEl("input", {
      type: "range",
      className: "ha-range",
      min: "0.005",
      max: "0.150",
      step: "0.005",
      value: String(floor),
      disabled: busy || offline,
    });
    floorInput.addEventListener("input", () => {
      const val = Number(floorInput.value);
      floorVal.textContent = val.toFixed(3);
      const floorMark = document.getElementById("bb-meter-floor");
      if (floorMark) floorMark.style.left = `${rmsToPct(val).toFixed(1)}%`;
    });
    floorInput.addEventListener("change", () => {
      const val = Number(floorInput.value);
      state.floor = val;
      sendAction("/api/beatbox/config", { floor: val });
    });

    children.push(
      createEl(
        "div",
        { className: "bb-section bb-sliders" },
        createEl("div", { className: "bb-section-label", text: "Beat Tuning" }),
        createEl(
          "div",
          { className: "ha-slider-row" },
          createEl("div", { className: "ha-slider-head" }, createEl("span", { text: "Sensitivity (lower = more reactive)" }), sensVal),
          sensInput
        ),
        createEl(
          "div",
          { className: "ha-slider-row" },
          createEl("div", { className: "ha-slider-head" }, createEl("span", { text: "Noise Floor (ignores quiet room)" }), floorVal),
          floorInput
        )
      )
    );

    body.replaceChildren(...children);
  }

  // Poll status every 3s and level every 250ms only while modal is visible
  const observer = new MutationObserver(() => {
    if (!modal.hidden) {
      fetchStatus();
      if (!statusTimer) {
        statusTimer = window.setInterval(fetchStatus, 3000);
      }
      syncLevelPolling();
    } else {
      if (statusTimer) {
        window.clearInterval(statusTimer);
        statusTimer = null;
      }
      if (levelTimer) {
        window.clearInterval(levelTimer);
        levelTimer = null;
      }
    }
  });
  observer.observe(modal, { attributes: true, attributeFilter: ["hidden"] });

  fetchStatus();
}
