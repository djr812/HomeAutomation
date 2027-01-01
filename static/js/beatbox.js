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

export function mountBeatbox() {
  const modal = document.getElementById("modal-beatbox");
  const body = document.getElementById("beatbox-body");
  const modalBadge = document.getElementById("beatbox-summary-badge");
  const tilePill = document.getElementById("tile-beatbox-status");
  if (!modal || !body) return;

  let state = null;
  let busy = false;
  let pollTimer = null;

  function updateBadges(st) {
    const running = Boolean(st && st.running);
    const offline = Boolean(!st || st.offline);
    const label = offline
      ? "Offline"
      : running
        ? `Running · ${MODE_LABELS[st.mode] || st.mode}`
        : "Standby";
    const cls = offline
      ? "ha-pill ha-pill-muted"
      : running
        ? "ha-pill ha-pill-accent"
        : "ha-pill ha-pill-ok";

    if (modalBadge) {
      modalBadge.textContent = label;
      modalBadge.className = cls;
    }
    if (tilePill) {
      tilePill.textContent = running ? "Live" : offline ? "Offline" : "Ready";
      tilePill.className = cls;
    }
  }

  async function fetchStatus() {
    try {
      const resp = await fetch("/api/beatbox/status", { credentials: "same-origin" });
      if (!resp.ok) {
        state = { running: false, offline: true, last_error: `HTTP ${resp.status} from /api/beatbox/status` };
        updateBadges(state);
        if (!modal.hidden) render();
        return;
      }
      const data = await resp.json();
      state = data.beatbox || { running: false, offline: true };
      updateBadges(state);
      if (!modal.hidden) render();
    } catch {
      state = { running: false, offline: true, last_error: "Could not reach HA backend" };
      updateBadges(state);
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

    // Hero Start / Stop card
    const toggleBtn = createEl("button", {
      type: "button",
      className: `ha-btn bb-power-btn${running ? " is-running" : ""}`,
      disabled: busy || offline,
      text: running ? "⏹ Stop BeatBox" : "▶ Start BeatBox",
    });
    toggleBtn.addEventListener("click", () => {
      if (running) {
        sendAction("/api/beatbox/stop", {}, "BeatBox stopped.");
      } else {
        sendAction(
          "/api/beatbox/start",
          { source, mode, palette, sensitivity: sens, floor },
          `BeatBox started (${MODE_LABELS[mode] || mode}).`
        );
      }
    });

    const statsText = running
      ? `Beats: ${state.beat_count || 0} · ${state.bulbs || 7} WiZ bulbs · ${source === "wav" ? "Test WAV" : "USB Mic"}`
      : devs.length > 0
        ? `Mic ready: ${devs[0].name}`
        : "No USB mic detected yet — use Test WAV to preview";

    children.push(
      createEl(
        "div",
        { className: "bb-hero" },
        toggleBtn,
        createEl("div", { className: "muted small bb-stats", text: statsText })
      )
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
              { source: nextSource, mode, palette, sensitivity: sens, floor },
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
      floorVal.textContent = Number(floorInput.value).toFixed(3);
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

  // Poll every 2.5s only while the BeatBox modal is visible
  const observer = new MutationObserver(() => {
    if (!modal.hidden) {
      fetchStatus();
      if (!pollTimer) {
        pollTimer = window.setInterval(fetchStatus, 2500);
      }
    } else if (pollTimer) {
      window.clearInterval(pollTimer);
      pollTimer = null;
    }
  });
  observer.observe(modal, { attributes: true, attributeFilter: ["hidden"] });

  // Initial badge check
  fetchStatus();
}
