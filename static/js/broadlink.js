// Broadlink RM4 Pro (IR/RF) UI — Fosi Audio Amp & 3-tier Fan Modals
// Zero background polling: only sends commands on click + one status check on mount.

async function sendBroadlink(device, command) {
  const res = await fetch("/api/broadlink/send", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ device, command }),
  });
  const data = await res.json();
  if (!res.ok || !data.ok) {
    throw new Error(data.error || `HTTP ${res.status}`);
  }
  return data;
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function fanButtonsHtml(devAttr, labelPrefix, primary = false) {
  const mainCls = primary ? "ha-btn" : "ha-btn ha-btn-ghost";
  return `
    <button type="button" class="${mainCls}" data-bl-dev="${devAttr}" data-bl-cmd="on" data-bl-label="${labelPrefix} On">On</button>
    <button type="button" class="${mainCls}" data-bl-dev="${devAttr}" data-bl-cmd="off" data-bl-label="${labelPrefix} Off">Off</button>
    <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="${devAttr}" data-bl-cmd="speed_1" data-bl-label="${labelPrefix} 1">1</button>
    <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="${devAttr}" data-bl-cmd="speed_2" data-bl-label="${labelPrefix} 2">2</button>
    <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="${devAttr}" data-bl-cmd="speed_3" data-bl-label="${labelPrefix} 3">3</button>
    <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="${devAttr}" data-bl-cmd="speed_4" data-bl-label="${labelPrefix} 4">4</button>
    <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="${devAttr}" data-bl-cmd="speed_5" data-bl-label="${labelPrefix} 5">5</button>
  `;
}

export function mountBroadlink() {
  const fosiBody = document.getElementById("broadlink-body");
  const barOverheadBody = document.getElementById("fan-bar-overhead-body");
  const barPedestalBody = document.getElementById("fan-bar-pedestal-body");
  const mediaFanBody = document.getElementById("fan-media-body");
  const ampPill = document.getElementById("tile-broadlink-status");
  const fansPill = document.getElementById("tile-fans-status");

  if (fosiBody) {
    fosiBody.innerHTML = `
      <section class="amp-card amp-hero">
        <div class="amp-hero-left">
          <div class="amp-hero-icon" aria-hidden="true">🔊</div>
          <div style="min-width:0; flex:1;">
            <div class="amp-hero-title">Fosi Audio HT4S · Bar Amp</div>
            <div class="amp-hero-pills">
              <span id="fosi-power-pill" class="ha-pill ha-pill-muted">Power: …</span>
              <span id="fosi-input-pill" class="ha-pill ha-pill-muted">Input: …</span>
            </div>
            <div class="bl-feedback amp-feedback">Ready — tap any button to transmit IR.</div>
          </div>
        </div>
        <div class="amp-hero-actions">
          <button id="fosi-power-btn" type="button" class="ha-btn ha-btn-primary" data-bl-dev="fosi_amp" data-bl-cmd="power" data-bl-label="Fosi Power">⏻ Power</button>
          <a href="/audio" class="ha-btn ha-btn-ghost" style="text-decoration:none; font-size:0.85rem;">🎛️ Audio Router</a>
        </div>
      </section>

      <div class="amp-grid-2 bl-group">
        <section class="amp-card">
          <div class="amp-section-title">Volume (IR)</div>
          <div class="amp-btn-row">
            <button type="button" class="ha-btn amp-btn-lg" data-bl-dev="fosi_amp" data-bl-cmd="volume_down" data-bl-label="Fosi Vol −">🔉 Vol −</button>
            <button type="button" class="ha-btn amp-btn-lg" data-bl-dev="fosi_amp" data-bl-cmd="volume_up" data-bl-label="Fosi Vol +">🔊 Vol +</button>
          </div>
        </section>

        <section class="amp-card">
          <div class="amp-section-title">Input Select (IR)</div>
          <div class="amp-btn-row">
            <button id="fosi-in-optical" type="button" class="ha-btn amp-btn-lg" data-bl-dev="fosi_amp" data-bl-cmd="input_optical" data-bl-label="Fosi Optical (Bar TV)">📺 Optical</button>
            <button id="fosi-in-line" type="button" class="ha-btn amp-btn-lg" data-bl-dev="fosi_amp" data-bl-cmd="input_line" data-bl-label="Fosi Line (Zone 2)">🎵 Line (Z2)</button>
          </div>
        </section>
      </div>

      <details class="amp-card amp-resync-card ha-mobile-drawer" ${window.matchMedia("(max-width: 640px)").matches ? "" : "open"}>
        <summary class="ha-drawer-summary">Tracked State Resync (No IR Sent)</summary>
        <div class="ha-drawer-body">
          <div class="amp-resync-row">
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-resync="fosi_amp" data-bl-label="Fosi Amp">🔄 Sync: …</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-resync-input="fosi_amp" data-bl-input="optical" data-bl-label="Fosi Input">🔄 Mark Optical</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-resync-input="fosi_amp" data-bl-input="line" data-bl-label="Fosi Input">🔄 Mark Line</button>
          </div>
        </div>
      </details>
    `;
  }

  if (barOverheadBody) {
    barOverheadBody.innerHTML = `
      <div class="bl-feedback" style="margin-bottom:12px; font-size:0.85rem; opacity:0.85;">
        Ready — Ventair DC (RF).
      </div>
      <section class="bl-group">
        <div style="margin-bottom:14px;">
          <div style="font-size:0.82rem; opacity:0.75; margin-bottom:6px;">Both Bar Fans</div>
          <div style="display:flex; flex-wrap:wrap; gap:6px;">
            ${fanButtonsHtml("bar_fan_left,bar_fan_right", "Both Bar Fans", true)}
          </div>
        </div>
        <div style="display:grid; grid-template-columns:repeat(auto-fit, minmax(230px, 1fr)); gap:12px;">
          <div>
            <div style="font-size:0.82rem; opacity:0.75; margin-bottom:6px;">Left Fan</div>
            <div style="display:flex; flex-wrap:wrap; gap:6px;">
              ${fanButtonsHtml("bar_fan_left", "Bar Left")}
              <button type="button" class="ha-btn" data-bl-resync="bar_fan_left" data-bl-label="Bar Left Fan">🔄 Sync: …</button>
            </div>
          </div>
          <div>
            <div style="font-size:0.82rem; opacity:0.75; margin-bottom:6px;">Right Fan</div>
            <div style="display:flex; flex-wrap:wrap; gap:6px;">
              ${fanButtonsHtml("bar_fan_right", "Bar Right")}
              <button type="button" class="ha-btn" data-bl-resync="bar_fan_right" data-bl-label="Bar Right Fan">🔄 Sync: …</button>
            </div>
          </div>
        </div>
      </section>
    `;
  }

  if (barPedestalBody) {
    barPedestalBody.innerHTML = `
      <div class="bl-feedback" style="margin-bottom:14px; font-size:0.85rem; opacity:0.85;">
        Ready — Bar Pedestal Fans (IR).
      </div>
      <section class="bl-group">
        <div style="display:flex; flex-wrap:wrap; gap:10px;">
          <button type="button" class="ha-btn ha-btn-primary" style="min-width:160px; padding:0.75rem 1.25rem; font-size:1rem;" data-bl-dev="bar_floor_fans" data-bl-cmd="power" data-bl-label="Bar Pedestal Fans Power">⏻ Power Toggle</button>
          <button type="button" class="ha-btn" data-bl-resync="bar_floor_fans" data-bl-label="Bar Pedestal Fans">🔄 Sync: …</button>
        </div>
      </section>
    `;
  }

  if (mediaFanBody) {
    mediaFanBody.innerHTML = `
      <div class="bl-feedback" style="margin-bottom:12px; font-size:0.85rem; opacity:0.85;">
        Ready — Media Room Fans (RF).
      </div>
      <section class="bl-group">
        <div style="margin-bottom:14px;">
          <div style="font-size:0.82rem; opacity:0.75; margin-bottom:6px;">Both Media Fans</div>
          <div style="display:flex; flex-wrap:wrap; gap:6px;">
            ${fanButtonsHtml("media_fan_left,media_fan_right", "Both Media Fans", true)}
          </div>
        </div>
        <div style="display:grid; grid-template-columns:repeat(auto-fit, minmax(230px, 1fr)); gap:12px;">
          <div>
            <div style="font-size:0.82rem; opacity:0.75; margin-bottom:6px;">Left Fan</div>
            <div style="display:flex; flex-wrap:wrap; gap:6px;">
              ${fanButtonsHtml("media_fan_left", "Media Left")}
              <button type="button" class="ha-btn" data-bl-resync="media_fan_left" data-bl-label="Media Left Fan">🔄 Sync: …</button>
            </div>
          </div>
          <div>
            <div style="font-size:0.82rem; opacity:0.75; margin-bottom:6px;">Right Fan</div>
            <div style="display:flex; flex-wrap:wrap; gap:6px;">
              ${fanButtonsHtml("media_fan_right", "Media Right")}
              <button type="button" class="ha-btn" data-bl-resync="media_fan_right" data-bl-label="Media Right Fan">🔄 Sync: …</button>
            </div>
          </div>
        </div>
      </section>
    `;
  }

  let blPower = {};
  let blInput = {};

  function applyBroadlinkState(payload) {
    const root = payload?.broadlink || payload || {};
    const bag = root.assumed_state || root.state || root.assumed_power || root.devices || root;
    if (bag && typeof bag === "object") {
      for (const [k, v] of Object.entries(bag)) {
        if (typeof v === "boolean") blPower[k] = v;
        else if (v && typeof v === "object") {
          if (typeof v.power === "boolean") blPower[k] = v.power;
          else if (typeof v.power === "string") blPower[k] = v.power.toLowerCase() === "on";
          if (typeof v.input === "string") blInput[k] = v.input.toLowerCase();
        }
      }
    }
    document.querySelectorAll("button[data-bl-resync]").forEach((b) => {
      const dev = b.dataset.blResync;
      const on = Boolean(blPower[dev]);
      b.textContent = `🔄 Tracked: ${on ? "ON" : "OFF"} (Flip)`;
      b.title = "Flip tracked state without sending IR/RF";
    });
    const fosiPwrPill = document.getElementById("fosi-power-pill");
    if (fosiPwrPill) {
      const isOn = Boolean(blPower.fosi_amp);
      fosiPwrPill.textContent = isOn ? "Power: ON" : "Power: OFF";
      fosiPwrPill.className = isOn ? "ha-pill ha-pill-ok" : "ha-pill ha-pill-muted";
    }
    const fosiInPill = document.getElementById("fosi-input-pill");
    if (fosiInPill) {
      const inp = blInput.fosi_amp === "optical" ? "Optical (Bar TV)" : (blInput.fosi_amp === "line" ? "Line (Zone 2)" : "Unknown");
      fosiInPill.textContent = `Input: ${inp}`;
      fosiInPill.className = blInput.fosi_amp ? "ha-pill" : "ha-pill ha-pill-muted";
    }
    const optBtn = document.getElementById("fosi-in-optical");
    const lineBtn = document.getElementById("fosi-in-line");
    if (optBtn) optBtn.classList.toggle("ha-btn-primary", blInput.fosi_amp === "optical");
    if (lineBtn) lineBtn.classList.toggle("ha-btn-primary", blInput.fosi_amp === "line");
    const fosiModal = document.getElementById("modal-broadlink");
    if (fosiModal) {
      fosiModal.classList.toggle("fosi-input-optical", blInput.fosi_amp === "optical");
    }
    document.querySelectorAll("button[data-bl-resync-input]").forEach((b) => {
      const dev = b.dataset.blResyncInput;
      const target = b.dataset.blInput;
      const active = blInput[dev] === target;
      b.classList.toggle("ha-btn-primary", active);
      const pretty = target === "optical" ? "Optical" : "Line";
      b.textContent = active ? `✓ Tracked: ${pretty}` : `🔄 Mark ${pretty}`;
    });
  }

  async function refreshBroadlinkState() {
    try {
      const r = await fetch("/api/broadlink/status", { cache: "no-store" });
      const data = await r.json();
      if (data?.ok) applyBroadlinkState(data);
    } catch (_) {}
  }

  document.addEventListener("click", (ev) => {
    if (ev.target.closest('[data-modal-switch="modal-broadlink"], [data-modal-open="modal-broadlink"]')) {
      refreshBroadlinkState();
    }
  });

  // Single lightweight status check on page load
  fetch("/api/broadlink/status")
    .then((r) => r.json())
    .then((data) => {
      if (data?.ok) {
        applyBroadlinkState(data);
        if (fansPill) {
          fansPill.textContent = "3 fan groups";
          fansPill.className = "ha-pill";
        }
        if (ampPill) {
          ampPill.textContent = "IR Ready";
          ampPill.className = "ha-pill";
        }
      }
    })
    .catch(() => {
      if (fansPill) fansPill.textContent = "Offline";
      if (ampPill) ampPill.textContent = "Offline";
    });

  // 1-tap Input ReSync handler (updates tracked input without transmitting IR)
  document.addEventListener("click", async (ev) => {
    const btn = ev.target.closest("button[data-bl-resync-input]");
    if (!btn || btn.disabled) return;
    const modalBody = btn.closest(".ha-modal-body");
    const feedback = modalBody ? modalBody.querySelector(".bl-feedback") : null;
    const dev = btn.dataset.blResyncInput;
    const inp = btn.dataset.blInput;
    const label = btn.dataset.blLabel || dev;
    btn.disabled = true;
    if (feedback) feedback.textContent = `Resyncing ${label} → ${inp} (no IR)…`;
    try {
      const r = await fetch("/api/broadlink/state", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ device: dev, input: inp }),
      });
      const data = await r.json();
      if (data?.ok) {
        applyBroadlinkState(data);
        if (feedback) feedback.textContent = `Tracked ${label} set to ${inp} (no IR sent).`;
      } else if (feedback) {
        feedback.textContent = data?.error || "Input resync failed.";
      }
    } catch (err) {
      if (feedback) feedback.textContent = `Input resync error: ${err}`;
    } finally {
      btn.disabled = false;
    }
  });

  // 1-tap ReSync handler (flips tracked state without transmitting IR/RF)
  document.addEventListener("click", async (ev) => {
    const btn = ev.target.closest("button[data-bl-resync]");
    if (!btn || btn.disabled) return;

    const modalBody = btn.closest(".ha-modal-body");
    const feedback = modalBody ? modalBody.querySelector(".bl-feedback") : null;
    const dev = btn.dataset.blResync;
    const label = btn.dataset.blLabel || dev;
    const nextPower = !Boolean(blPower[dev]);

    btn.disabled = true;
    if (feedback) feedback.textContent = `Resyncing ${label} → ${nextPower ? "ON" : "OFF"} (no IR/RF)…`;

    try {
      const r = await fetch("/api/broadlink/state", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ device: dev, power: nextPower }),
      });
      const data = await r.json();
      if (!r.ok || !data?.ok) throw new Error(data?.error || `HTTP ${r.status}`);
      blPower[dev] = nextPower;
      applyBroadlinkState(data);
      if (feedback) feedback.textContent = `Resynced ${label} → ${nextPower ? "ON" : "OFF"} (no IR/RF sent)`;
    } catch (err) {
      if (feedback) feedback.textContent = `Resync error: ${err.message}`;
    } finally {
      btn.disabled = false;
    }
  });

  // Delegated handler across all Broadlink modals
  document.addEventListener("click", async (ev) => {
    const btn = ev.target.closest("button[data-bl-dev]");
    if (!btn || btn.disabled) return;

    const modalBody = btn.closest(".ha-modal-body");
    const feedback = modalBody ? modalBody.querySelector(".bl-feedback") : null;
    const devices = btn.dataset.blDev.split(",").map((s) => s.trim()).filter(Boolean);
    const cmd = btn.dataset.blCmd;
    const label = btn.dataset.blLabel || `${devices.join("+")} ${cmd}`;
    const isFan = devices.some((d) => d.includes("fan"));

    btn.disabled = true;
    if (feedback) feedback.textContent = `Sending ${label}…`;

    try {
      for (let i = 0; i < devices.length; i++) {
        await sendBroadlink(devices[i], cmd);
        if (i < devices.length - 1) await sleep(250);
      }
      if (feedback) feedback.textContent = `Sent: ${label}`;
      refreshBroadlinkState();
      if (isFan && fansPill) fansPill.textContent = `Last: ${label}`;
      if (!isFan && ampPill) ampPill.textContent = `Last: ${label}`;
    } catch (err) {
      if (feedback) feedback.textContent = `Error: ${err.message}`;
    } finally {
      btn.disabled = false;
    }
  });
}
