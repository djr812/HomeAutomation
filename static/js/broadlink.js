// Broadlink RM4 Pro (IR/RF) UI — Fosi Audio Amp, Bar Fans, Media Room Fans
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

export function mountBroadlink() {
  const body = document.getElementById("broadlink-body");
  const tilePill = document.getElementById("tile-broadlink-status");
  if (!body) return;

  body.innerHTML = `
    <div id="bl-feedback" style="margin-bottom:12px; font-size:0.85rem; opacity:0.85;">
      Ready — tap any button to transmit IR/RF.
    </div>

    <!-- FOSI AUDIO BAR AMP -->
    <section class="bl-group" style="margin-bottom:18px; padding-bottom:14px; border-bottom:1px solid rgba(255,255,255,0.1);">
      <h4 style="margin:0 0 10px 0; font-size:0.95rem;">🔊 Fosi Audio Bar Amp <span style="opacity:0.6; font-weight:normal;">(IR)</span></h4>
      <div style="display:flex; flex-wrap:wrap; gap:8px;">
        <button type="button" class="ha-btn" data-bl-dev="fosi_amp" data-bl-cmd="power" data-bl-label="Fosi Power">⏻ Power</button>
        <button type="button" class="ha-btn" data-bl-dev="fosi_amp" data-bl-cmd="volume_down" data-bl-label="Fosi Vol −">🔉 Vol −</button>
        <button type="button" class="ha-btn" data-bl-dev="fosi_amp" data-bl-cmd="volume_up" data-bl-label="Fosi Vol +">🔊 Vol +</button>
      </div>
    </section>

    <!-- BAR OVERHEAD FANS -->
    <section class="bl-group" style="margin-bottom:18px; padding-bottom:14px; border-bottom:1px solid rgba(255,255,255,0.1);">
      <h4 style="margin:0 0 10px 0; font-size:0.95rem;">🌀 Bar Overhead Fans <span style="opacity:0.6; font-weight:normal;">(RF · Ventair DC)</span></h4>

      <div style="margin-bottom:10px;">
        <div style="font-size:0.8rem; opacity:0.75; margin-bottom:6px;">Both Bar Fans</div>
        <div style="display:flex; flex-wrap:wrap; gap:8px;">
          <button type="button" class="ha-btn" data-bl-dev="bar_fan_left,bar_fan_right" data-bl-cmd="power" data-bl-label="Both Bar Fans Power">⏻ Power Both</button>
          <button type="button" class="ha-btn" data-bl-dev="bar_fan_left,bar_fan_right" data-bl-cmd="speed_down" data-bl-label="Both Bar Fans Speed −">− Speed</button>
          <button type="button" class="ha-btn" data-bl-dev="bar_fan_left,bar_fan_right" data-bl-cmd="speed_up" data-bl-label="Both Bar Fans Speed +">+ Speed</button>
        </div>
      </div>

      <div style="display:grid; grid-template-columns:repeat(auto-fit, minmax(210px, 1fr)); gap:12px;">
        <div>
          <div style="font-size:0.8rem; opacity:0.75; margin-bottom:6px;">Left Fan</div>
          <div style="display:flex; flex-wrap:wrap; gap:6px;">
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="bar_fan_left" data-bl-cmd="power" data-bl-label="Bar Left Power">⏻ Power</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="bar_fan_left" data-bl-cmd="speed_down" data-bl-label="Bar Left Speed −">−</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="bar_fan_left" data-bl-cmd="speed_up" data-bl-label="Bar Left Speed +">+</button>
          </div>
        </div>
        <div>
          <div style="font-size:0.8rem; opacity:0.75; margin-bottom:6px;">Right Fan</div>
          <div style="display:flex; flex-wrap:wrap; gap:6px;">
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="bar_fan_right" data-bl-cmd="power" data-bl-label="Bar Right Power">⏻ Power</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="bar_fan_right" data-bl-cmd="speed_down" data-bl-label="Bar Right Speed −">−</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="bar_fan_right" data-bl-cmd="speed_up" data-bl-label="Bar Right Speed +">+</button>
          </div>
        </div>
      </div>
    </section>

    <!-- MEDIA ROOM FANS -->
    <section class="bl-group">
      <h4 style="margin:0 0 10px 0; font-size:0.95rem;">🌀 Media Room Fans <span style="opacity:0.6; font-weight:normal;">(RF)</span></h4>

      <div style="margin-bottom:12px;">
        <div style="font-size:0.8rem; opacity:0.75; margin-bottom:6px;">Both Media Fans</div>
        <div style="display:flex; flex-wrap:wrap; gap:6px;">
          <button type="button" class="ha-btn" data-bl-dev="media_fan_left,media_fan_right" data-bl-cmd="on" data-bl-label="Both Media Fans On">On</button>
          <button type="button" class="ha-btn" data-bl-dev="media_fan_left,media_fan_right" data-bl-cmd="off" data-bl-label="Both Media Fans Off">Off</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="media_fan_left,media_fan_right" data-bl-cmd="speed_1" data-bl-label="Both Media Fans 1">1</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="media_fan_left,media_fan_right" data-bl-cmd="speed_2" data-bl-label="Both Media Fans 2">2</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="media_fan_left,media_fan_right" data-bl-cmd="speed_3" data-bl-label="Both Media Fans 3">3</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="media_fan_left,media_fan_right" data-bl-cmd="speed_4" data-bl-label="Both Media Fans 4">4</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="media_fan_left,media_fan_right" data-bl-cmd="speed_5" data-bl-label="Both Media Fans 5">5</button>
        </div>
      </div>

      <div style="display:grid; grid-template-columns:repeat(auto-fit, minmax(230px, 1fr)); gap:12px;">
        <div>
          <div style="font-size:0.8rem; opacity:0.75; margin-bottom:6px;">Left Fan</div>
          <div style="display:flex; flex-wrap:wrap; gap:6px;">
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="media_fan_left" data-bl-cmd="on" data-bl-label="Media Left On">On</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="media_fan_left" data-bl-cmd="off" data-bl-label="Media Left Off">Off</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="media_fan_left" data-bl-cmd="speed_1" data-bl-label="Media Left 1">1</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="media_fan_left" data-bl-cmd="speed_2" data-bl-label="Media Left 2">2</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="media_fan_left" data-bl-cmd="speed_3" data-bl-label="Media Left 3">3</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="media_fan_left" data-bl-cmd="speed_4" data-bl-label="Media Left 4">4</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="media_fan_left" data-bl-cmd="speed_5" data-bl-label="Media Left 5">5</button>
          </div>
        </div>
        <div>
          <div style="font-size:0.8rem; opacity:0.75; margin-bottom:6px;">Right Fan</div>
          <div style="display:flex; flex-wrap:wrap; gap:6px;">
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="media_fan_right" data-bl-cmd="on" data-bl-label="Media Right On">On</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="media_fan_right" data-bl-cmd="off" data-bl-label="Media Right Off">Off</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="media_fan_right" data-bl-cmd="speed_1" data-bl-label="Media Right 1">1</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="media_fan_right" data-bl-cmd="speed_2" data-bl-label="Media Right 2">2</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="media_fan_right" data-bl-cmd="speed_3" data-bl-label="Media Right 3">3</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="media_fan_right" data-bl-cmd="speed_4" data-bl-label="Media Right 4">4</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-bl-dev="media_fan_right" data-bl-cmd="speed_5" data-bl-label="Media Right 5">5</button>
          </div>
        </div>
      </div>
    </section>
  `;

  const feedback = document.getElementById("bl-feedback");

  // Single lightweight status check on page load
  fetch("/api/broadlink/status")
    .then((r) => r.json())
    .then((data) => {
      if (tilePill && data?.ok) {
        const count = Object.keys(data.broadlink?.devices || {}).length;
        tilePill.textContent = `Ready · ${count} devices`;
        tilePill.className = "ha-pill";
      }
    })
    .catch(() => {
      if (tilePill) tilePill.textContent = "Offline";
    });

  body.addEventListener("click", async (ev) => {
    const btn = ev.target.closest("button[data-bl-dev]");
    if (!btn || btn.disabled) return;

    const devices = btn.dataset.blDev.split(",").map((s) => s.trim()).filter(Boolean);
    const cmd = btn.dataset.blCmd;
    const label = btn.dataset.blLabel || `${devices.join("+")} ${cmd}`;

    btn.disabled = true;
    if (feedback) feedback.textContent = `Sending ${label}…`;

    try {
      for (let i = 0; i < devices.length; i++) {
        await sendBroadlink(devices[i], cmd);
        if (i < devices.length - 1) await sleep(250);
      }
      if (feedback) feedback.textContent = `Sent: ${label}`;
      if (tilePill) tilePill.textContent = `Last: ${label}`;
    } catch (err) {
      if (feedback) feedback.textContent = `Error: ${err.message}`;
    } finally {
      btn.disabled = false;
    }
  });
}
