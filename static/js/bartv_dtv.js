// Bar TV DTV Modal — Brisbane HD Guide + Network Channel/Volume Controls
async function apiJson(url, method = "GET", body = null) {
  const opts = { method, headers: { "Content-Type": "application/json" } };
  if (body !== null) opts.body = JSON.stringify(body);
  const res = await fetch(url, opts);
  return res.json();
}

let dtvStatusEl = null;
function setDtvStatus(msg) {
  if (dtvStatusEl) dtvStatusEl.textContent = msg;
}

let guideOpen = false;

async function sendDtvKey(key, label) {
  setDtvStatus(`Sending ${label || key}…`);
  try {
    const res = await apiJson("/api/bartv/dtv/key", "POST", { key });
    if (!res.ok) {
      setDtvStatus(`Error: ${res.error}`);
    } else if (key === "LAST_CHANNEL") {
      setDtvStatus(res.channel ? `Switched to Ch ${res.channel}` : (res.note || "Tune 2 channels first"));
      if (res.channel) window.dispatchEvent(new CustomEvent("ha:bartv-updated", { detail: { is_on: true, online: true, mode: "dtv", channel: String(res.channel) } }));
    } else {
      setDtvStatus(`Sent ${label || key}`);
    }
  } catch (err) {
    setDtvStatus(`Error: ${err.message}`);
  }
}

async function tuneChannel(ch, name) {
  setDtvStatus(`Tuning ${ch}${name ? " · " + name : ""}…`);
  try {
    const res = await apiJson("/api/bartv/dtv/channel", "POST", { channel: ch });
    setDtvStatus(res.ok ? `Tuned ${ch}${name ? " · " + name : ""}` : `Error: ${res.error}`);
    if (res.ok) window.dispatchEvent(new CustomEvent("ha:bartv-updated", { detail: { is_on: true, online: true, mode: "dtv", channel: String(ch) } }));
  } catch (err) {
    setDtvStatus(`Error: ${err.message}`);
  }
}

function renderDtvModal(container, guide) {
  const channels = guide?.ok ? (guide.channels || []) : [];
  const updated = guide?.updated_at ? `Guide updated ${guide.updated_at}` : (guide?.error || "Guide unavailable");

  const tilesHtml = channels.map((c) => `
    <button type="button" class="ha-btn ha-btn-ghost" data-dtv-ch="${c.channel}" data-dtv-name="${c.name}"
      style="display:flex; flex-direction:column; align-items:flex-start; text-align:left; padding:0.55rem 0.65rem; gap:0.15rem; height:auto;">
      <div style="display:flex; justify-content:space-between; width:100%; font-size:0.82rem; font-weight:700;">
        <span>${c.channel} · ${c.name}</span>
        <span style="opacity:0.7; font-weight:400;">${c.time || ""}</span>
      </div>
      <div style="font-size:0.78rem; opacity:0.85; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; width:100%;">
        ${c.now}
      </div>
    </button>
  `).join("");

  container.innerHTML = `
    <div style="display:flex; flex-wrap:wrap; gap:0.45rem; margin-bottom:0.75rem; align-items:center;">
      <button type="button" class="ha-btn ha-btn-primary" data-dtv-source>Source / Input</button>
      <button type="button" class="ha-btn ha-btn-ghost" data-dtv-key="CHANNEL_DOWN" data-dtv-lbl="CH -">CH −</button>
      <button type="button" class="ha-btn ha-btn-ghost" data-dtv-key="CHANNEL_UP" data-dtv-lbl="CH +">CH +</button>
      <button type="button" class="ha-btn ha-btn-ghost" data-dtv-key="LAST_CHANNEL" data-dtv-lbl="Last Ch">Last Ch</button>
      <button type="button" class="ha-btn ha-btn-ghost" data-dtv-key="GUIDE" data-dtv-lbl="Guide">Guide</button>
      <button type="button" class="ha-btn ha-btn-ghost" data-dtv-key="INFO" data-dtv-lbl="Info">Info</button>
      <span style="margin-left:auto; display:flex; gap:0.4rem;">
        <button type="button" class="ha-btn ha-btn-ghost" data-dtv-key="VOLUME_DOWN" data-dtv-lbl="Vol -">Vol −</button>
        <button type="button" class="ha-btn ha-btn-ghost" data-dtv-key="MUTE" data-dtv-lbl="Mute">Mute</button>
        <button type="button" class="ha-btn ha-btn-ghost" data-dtv-key="VOLUME_UP" data-dtv-lbl="Vol +">Vol +</button>
      </span>
    </div>

    <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:0.5rem;">
      <span class="small muted">${updated}</span>
      <span id="dtv-status-line" class="small muted">Ready</span>
    </div>

    <div style="display:grid; grid-template-columns:repeat(auto-fill, minmax(195px, 1fr)); gap:0.45rem; margin-bottom:0.85rem;">
      ${tilesHtml || `<p class="muted small">No channels loaded.</p>`}
    </div>

    <div style="padding-top:0.65rem; border-top:1px solid rgba(148,163,184,0.2); display:flex; flex-wrap:wrap; gap:0.4rem; align-items:center;">
      <span class="small muted" style="margin-right:0.35rem;">Numpad:</span>
      ${["1","2","3","4","5","6","7","8","9","0"].map((d) =>
        `<button type="button" class="ha-btn ha-btn-ghost" style="min-width:2.4rem;" data-dtv-key="${d}" data-dtv-lbl="${d}">${d}</button>`
      ).join("")}
    </div>
  `;

  dtvStatusEl = container.querySelector("#dtv-status-line");

  container.querySelector("[data-dtv-source]")?.addEventListener("click", async () => {
    setDtvStatus("Switching Source / Input…");
    try {
      const res = await apiJson("/api/bartv/source", "POST", {});
      setDtvStatus(res.ok ? "Source / Input sent" : `Error: ${res.error}`);
    } catch (err) {
      setDtvStatus(`Error: ${err.message}`);
    }
  });

  container.querySelectorAll("[data-dtv-key]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const key = btn.getAttribute("data-dtv-key");
      const lbl = btn.getAttribute("data-dtv-lbl");
      if (key === "GUIDE") {
        if (!guideOpen) {
          guideOpen = true;
          btn.classList.remove("ha-btn-ghost");
          btn.classList.add("ha-btn-primary");
          sendDtvKey("GUIDE", "Guide (On)");
        } else {
          guideOpen = false;
          btn.classList.remove("ha-btn-primary");
          btn.classList.add("ha-btn-ghost");
          sendDtvKey("BACK", "Guide (Off)");
        }
        return;
      }
      sendDtvKey(key, lbl);
    });
  });

  container.querySelectorAll("[data-dtv-ch]").forEach((btn) => {
    btn.addEventListener("click", () => {
      tuneChannel(btn.getAttribute("data-dtv-ch"), btn.getAttribute("data-dtv-name"));
    });
  });
}

async function loadDtvGuide(forceRefresh = false) {
  const body = document.getElementById("bartv-dtv-body");
  if (!body) return;
  body.innerHTML = `<p class="muted small">Loading Brisbane DTV guide…</p>`;
  try {
    const guide = await apiJson(`/api/bartv/dtv/guide${forceRefresh ? "?refresh=1" : ""}`);
    renderDtvModal(body, guide);
  } catch (err) {
    body.innerHTML = `<p class="muted small">Failed to load DTV guide: ${err.message}</p>`;
  }
}

document.addEventListener("click", (e) => {
  if (e.target.closest('[data-modal-open="modal-bartv-dtv"], [data-modal-switch="modal-bartv-dtv"]')) {
    loadDtvGuide(false);
  }
  if (e.target.closest("#btn-refresh-dtv")) {
    loadDtvGuide(true);
  }
});

window.addEventListener("ha:open-dtv", () => loadDtvGuide(false));
