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
      <div class="bl-feedback" style="margin-bottom:12px; font-size:0.85rem; opacity:0.85;">
        Ready — tap any button to transmit IR.
      </div>
      <section class="bl-group">
        <div style="display:flex; flex-wrap:wrap; gap:10px;">
          <button type="button" class="ha-btn" data-bl-dev="fosi_amp" data-bl-cmd="power" data-bl-label="Fosi Power">⏻ Power</button>
          <button type="button" class="ha-btn" data-bl-dev="fosi_amp" data-bl-cmd="volume_down" data-bl-label="Fosi Vol −">🔉 Vol −</button>
          <button type="button" class="ha-btn" data-bl-dev="fosi_amp" data-bl-cmd="volume_up" data-bl-label="Fosi Vol +">🔊 Vol +</button>
        </div>
      </section>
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
            </div>
          </div>
          <div>
            <div style="font-size:0.82rem; opacity:0.75; margin-bottom:6px;">Right Fan</div>
            <div style="display:flex; flex-wrap:wrap; gap:6px;">
              ${fanButtonsHtml("bar_fan_right", "Bar Right")}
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
            </div>
          </div>
          <div>
            <div style="font-size:0.82rem; opacity:0.75; margin-bottom:6px;">Right Fan</div>
            <div style="display:flex; flex-wrap:wrap; gap:6px;">
              ${fanButtonsHtml("media_fan_right", "Media Right")}
            </div>
          </div>
        </div>
      </section>
    `;
  }

  // Single lightweight status check on page load
  fetch("/api/broadlink/status")
    .then((r) => r.json())
    .then((data) => {
      if (data?.ok) {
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
      if (isFan && fansPill) fansPill.textContent = `Last: ${label}`;
      if (!isFan && ampPill) ampPill.textContent = `Last: ${label}`;
    } catch (err) {
      if (feedback) feedback.textContent = `Error: ${err.message}`;
    } finally {
      btn.disabled = false;
    }
  });
}
