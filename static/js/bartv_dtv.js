// Bar TV DTV Modal — Brisbane HD Guide + Network Channel/Volume Controls
async function apiJson(url, method = "GET", body = null) {
  const opts = { method, headers: { "Content-Type": "application/json" } };
  if (body !== null) opts.body = JSON.stringify(body);
  const res = await fetch(url, opts);
  return res.json();
}

const escHtml = (s) =>
  String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

let dtvStatusEl = null;
function setDtvStatus(msg) {
  if (dtvStatusEl) dtvStatusEl.textContent = msg;
}

let guideOpen = false;
let activeChannel = null;

function getNetworkTheme(ch, name) {
  const num = String(ch || "").trim();
  const up = String(name || "").toUpperCase();
  if (/^2\d?$/.test(num) || up.startsWith("ABC")) {
    return {
      key: "abc",
      label: "ABC",
      accent: "#22d3ee",
      bg: "linear-gradient(135deg, rgba(6,182,212,0.18) 0%, rgba(14,116,144,0.06) 100%)",
      border: "rgba(34,211,238,0.32)",
      badgeBg: "rgba(6,182,212,0.25)",
      badgeText: "#67e8f9",
    };
  }
  if (/^3\d?$/.test(num) || up.startsWith("SBS") || up.includes("NITV") || up.includes("VICELAND")) {
    return {
      key: "sbs",
      label: "SBS",
      accent: "#c084fc",
      bg: "linear-gradient(135deg, rgba(168,85,247,0.18) 0%, rgba(107,33,168,0.06) 100%)",
      border: "rgba(192,132,252,0.32)",
      badgeBg: "rgba(168,85,247,0.25)",
      badgeText: "#d8b4fe",
    };
  }
  if (/^7\d?$/.test(num) || up.startsWith("7") || up.startsWith("SEVEN")) {
    return {
      key: "seven",
      label: "7",
      accent: "#f87171",
      bg: "linear-gradient(135deg, rgba(239,68,68,0.18) 0%, rgba(153,27,27,0.06) 100%)",
      border: "rgba(248,113,113,0.34)",
      badgeBg: "rgba(239,68,68,0.26)",
      badgeText: "#fca5a5",
    };
  }
  if (/^9\d?$/.test(num) || up.startsWith("9") || up.startsWith("NINE") || up.includes("GEM") || up.includes("GO!")) {
    return {
      key: "nine",
      label: "9",
      accent: "#60a5fa",
      bg: "linear-gradient(135deg, rgba(59,130,246,0.19) 0%, rgba(30,64,175,0.06) 100%)",
      border: "rgba(96,165,250,0.34)",
      badgeBg: "rgba(59,130,246,0.26)",
      badgeText: "#93c5fd",
    };
  }
  if (/^1\d?$/.test(num) || up.startsWith("10") || up.startsWith("TEN") || up.includes("BOLD") || up.includes("PEACH")) {
    return {
      key: "ten",
      label: "10",
      accent: "#fbbf24",
      bg: "linear-gradient(135deg, rgba(245,158,11,0.18) 0%, rgba(146,64,14,0.06) 100%)",
      border: "rgba(251,191,36,0.34)",
      badgeBg: "rgba(245,158,11,0.25)",
      badgeText: "#fde68a",
    };
  }
  return {
    key: "other",
    label: "TV",
    accent: "#94a3b8",
    bg: "linear-gradient(135deg, rgba(148,163,184,0.14) 0%, rgba(51,65,85,0.06) 100%)",
    border: "rgba(148,163,184,0.26)",
    badgeBg: "rgba(148,163,184,0.22)",
    badgeText: "#cbd5e1",
  };
}

function calcProgressPct(timeStr) {
  const m = String(timeStr || "").match(/(\d{1,2}):(\d{2})\s*[–-]\s*(\d{1,2}):(\d{2})/);
  if (!m) return null;
  const startMin = parseInt(m[1], 10) * 60 + parseInt(m[2], 10);
  let endMin = parseInt(m[3], 10) * 60 + parseInt(m[4], 10);
  if (endMin <= startMin) endMin += 24 * 60;
  const now = new Date();
  let curMin = now.getHours() * 60 + now.getMinutes();
  if (curMin < startMin && endMin > 24 * 60) curMin += 24 * 60;
  const total = endMin - startMin;
  if (total <= 0) return null;
  const pct = ((curMin - startMin) / total) * 100;
  return Math.max(2, Math.min(100, Math.round(pct)));
}

function syncActiveChannelCard(container) {
  if (!container) return;
  container.querySelectorAll("[data-dtv-ch]").forEach((btn) => {
    const isActive = activeChannel && btn.getAttribute("data-dtv-ch") === String(activeChannel);
    btn.classList.toggle("ha-dtv-card-active", Boolean(isActive));
  });
}

async function sendDtvKey(key, label, container) {
  setDtvStatus(`Sending ${label || key}…`);
  try {
    const res = await apiJson("/api/bartv/dtv/key", "POST", { key });
    if (!res.ok) {
      setDtvStatus(`Error: ${res.error}`);
    } else if (key === "LAST_CHANNEL") {
      setDtvStatus(res.channel ? `Switched to Ch ${res.channel}` : (res.note || "Tune 2 channels first"));
      if (res.channel) {
        activeChannel = String(res.channel);
        syncActiveChannelCard(container);
        window.dispatchEvent(new CustomEvent("ha:bartv-updated", { detail: { is_on: true, online: true, mode: "dtv", channel: String(res.channel) } }));
      }
    } else {
      setDtvStatus(`Sent ${label || key}`);
    }
  } catch (err) {
    setDtvStatus(`Error: ${err.message}`);
  }
}

async function tuneChannel(ch, name, container) {
  setDtvStatus(`Tuning ${ch}${name ? " · " + name : ""}…`);
  try {
    const res = await apiJson("/api/bartv/dtv/channel", "POST", { channel: ch });
    setDtvStatus(res.ok ? `Tuned ${ch}${name ? " · " + name : ""}` : `Error: ${res.error}`);
    if (res.ok) {
      activeChannel = String(ch);
      syncActiveChannelCard(container);
      window.dispatchEvent(new CustomEvent("ha:bartv-updated", { detail: { is_on: true, online: true, mode: "dtv", channel: String(ch) } }));
    }
  } catch (err) {
    setDtvStatus(`Error: ${err.message}`);
  }
}

function renderDtvModal(container, guide) {
  const channels = guide?.ok ? (guide.channels || []) : [];
  const updated = guide?.updated_at ? `Guide updated ${guide.updated_at}` : (guide?.error || "Guide unavailable");

  const tilesHtml = channels.map((c) => {
    const theme = getNetworkTheme(c.channel, c.name);
    const pct = calcProgressPct(c.time);
    const isHd = /\bHD\b/i.test(String(c.name || ""));
    const isActive = activeChannel && String(c.channel) === String(activeChannel);
    return `
      <button type="button" class="ha-dtv-card${isActive ? " ha-dtv-card-active" : ""}" data-dtv-ch="${escHtml(c.channel)}" data-dtv-name="${escHtml(c.name)}"
        style="--dtv-bg:${theme.bg}; --dtv-border:${theme.border}; --dtv-accent:${theme.accent}; --dtv-badge-bg:${theme.badgeBg}; --dtv-badge-text:${theme.badgeText};">
        <div class="ha-dtv-card-top">
          <span class="ha-dtv-ch-badge">${escHtml(c.channel)}</span>
          <span class="ha-dtv-ch-name">${escHtml(c.name)}</span>
          ${isHd ? `<span class="ha-dtv-hd-pill">HD</span>` : ""}
          <span class="ha-dtv-tuned-pill">ON</span>
        </div>
        <div class="ha-dtv-now" title="${escHtml(c.now)}">${escHtml(c.now || "No guide data")}</div>
        <div class="ha-dtv-meta">
          <span>${escHtml(c.time || "")}</span>
          ${pct !== null ? `<span>${pct}%</span>` : ""}
        </div>
        <div class="ha-dtv-progress-track">
          <div class="ha-dtv-progress-fill" style="width:${pct !== null ? pct : 0}%;"></div>
        </div>
      </button>
    `;
  }).join("");

  container.innerHTML = `
    <style>
      .ha-dtv-toolbar {
        display: flex;
        flex-wrap: wrap;
        gap: 0.45rem;
        align-items: center;
        padding: 0.55rem 0.65rem;
        margin-bottom: 0.65rem;
        border-radius: 12px;
        background: rgba(255, 255, 255, 0.04);
        border: 1px solid rgba(255, 255, 255, 0.1);
      }
      .ha-dtv-vol-group {
        margin-left: auto;
        display: flex;
        gap: 0.35rem;
        padding-left: 0.5rem;
        border-left: 1px solid rgba(255, 255, 255, 0.12);
      }
      .ha-dtv-grid {
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(215px, 1fr));
        gap: 0.6rem;
        margin-bottom: 0.9rem;
      }
      .ha-dtv-card {
        position: relative;
        display: flex;
        flex-direction: column;
        gap: 0.35rem;
        text-align: left;
        padding: 0.7rem 0.75rem 0.6rem;
        border-radius: 12px;
        border: 1px solid var(--dtv-border);
        background: var(--dtv-bg);
        color: inherit;
        cursor: pointer;
        box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.12), 0 3px 10px rgba(0, 0, 0, 0.16);
        transition: transform 0.12s ease, filter 0.12s ease, box-shadow 0.12s ease, border-color 0.12s ease;
      }
      .ha-dtv-card:hover {
        filter: brightness(1.1);
        box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.18), 0 6px 16px rgba(0, 0, 0, 0.24);
      }
      .ha-dtv-card:active {
        transform: scale(0.985);
      }
      .ha-dtv-card-active {
        border-color: var(--dtv-accent);
        box-shadow: 0 0 0 2px var(--dtv-accent), 0 6px 18px rgba(0, 0, 0, 0.28);
      }
      .ha-dtv-card-top {
        display: flex;
        align-items: center;
        gap: 0.45rem;
        width: 100%;
      }
      .ha-dtv-ch-badge {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        min-width: 2rem;
        padding: 0.12rem 0.4rem;
        border-radius: 7px;
        background: var(--dtv-badge-bg);
        color: var(--dtv-badge-text);
        font-size: 0.78rem;
        font-weight: 800;
        letter-spacing: 0.02em;
        flex-shrink: 0;
      }
      .ha-dtv-ch-name {
        font-size: 0.84rem;
        font-weight: 700;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
        flex: 1;
        min-width: 0;
      }
      .ha-dtv-hd-pill {
        font-size: 0.62rem;
        font-weight: 800;
        padding: 1px 5px;
        border-radius: 4px;
        background: rgba(255, 255, 255, 0.14);
        letter-spacing: 0.04em;
        flex-shrink: 0;
      }
      .ha-dtv-tuned-pill {
        display: none;
        font-size: 0.62rem;
        font-weight: 800;
        padding: 1px 6px;
        border-radius: 999px;
        background: var(--dtv-accent);
        color: #09111c;
        letter-spacing: 0.04em;
        flex-shrink: 0;
      }
      .ha-dtv-card-active .ha-dtv-tuned-pill {
        display: inline-block;
      }
      .ha-dtv-now {
        font-size: 0.82rem;
        font-weight: 600;
        line-height: 1.25;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
        width: 100%;
        opacity: 0.94;
      }
      .ha-dtv-meta {
        display: flex;
        justify-content: space-between;
        font-size: 0.7rem;
        opacity: 0.7;
      }
      .ha-dtv-progress-track {
        width: 100%;
        height: 4px;
        border-radius: 999px;
        background: rgba(255, 255, 255, 0.12);
        overflow: hidden;
        margin-top: 0.1rem;
      }
      .ha-dtv-progress-fill {
        height: 100%;
        border-radius: 999px;
        background: var(--dtv-accent);
        transition: width 0.3s ease;
      }
      .ha-dtv-numpad {
        padding-top: 0.65rem;
        border-top: 1px solid rgba(148, 163, 184, 0.2);
        display: flex;
        flex-wrap: wrap;
        gap: 0.35rem;
        align-items: center;
      }
    </style>

    <div class="ha-dtv-toolbar">
      <button type="button" class="ha-btn ha-btn-primary" data-dtv-source>Source / Input</button>
      <button type="button" class="ha-btn ha-btn-ghost" data-dtv-key="CHANNEL_DOWN" data-dtv-lbl="CH -">CH −</button>
      <button type="button" class="ha-btn ha-btn-ghost" data-dtv-key="CHANNEL_UP" data-dtv-lbl="CH +">CH +</button>
      <button type="button" class="ha-btn ha-btn-ghost" data-dtv-key="LAST_CHANNEL" data-dtv-lbl="Last Ch">Last Ch</button>
      <button type="button" class="ha-btn ha-btn-ghost" data-dtv-key="GUIDE" data-dtv-lbl="Guide">Guide</button>
      <button type="button" class="ha-btn ha-btn-ghost" data-dtv-key="INFO" data-dtv-lbl="Info">Info</button>
      <span class="ha-dtv-vol-group">
        <button type="button" class="ha-btn ha-btn-ghost" data-dtv-key="VOLUME_DOWN" data-dtv-lbl="Vol -">🔉 Vol −</button>
        <button type="button" class="ha-btn ha-btn-ghost" data-dtv-key="MUTE" data-dtv-lbl="Mute">🔇 Mute</button>
        <button type="button" class="ha-btn ha-btn-ghost" data-dtv-key="VOLUME_UP" data-dtv-lbl="Vol +">🔊 Vol +</button>
      </span>
    </div>

    <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:0.55rem;">
      <span class="small muted">${escHtml(updated)}</span>
      <span id="dtv-status-line" class="small muted">Ready</span>
    </div>

    <div class="ha-dtv-grid">
      ${tilesHtml || `<p class="muted small">No channels loaded.</p>`}
    </div>

    <div class="ha-dtv-numpad">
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
          sendDtvKey("GUIDE", "Guide (On)", container);
        } else {
          guideOpen = false;
          btn.classList.remove("ha-btn-primary");
          btn.classList.add("ha-btn-ghost");
          sendDtvKey("BACK", "Guide (Off)", container);
        }
        return;
      }
      sendDtvKey(key, lbl, container);
    });
  });

  container.querySelectorAll("[data-dtv-ch]").forEach((btn) => {
    btn.addEventListener("click", () => {
      tuneChannel(btn.getAttribute("data-dtv-ch"), btn.getAttribute("data-dtv-name"), container);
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
