import { apiGet, apiPost, showToast } from "./api.js";

let ftvState = null;
let tvState = null;

function formatFirestickApp(raw) {
  if (!raw) return "";
  const low = String(raw).toLowerCase();
  if (low.includes("launcher") || low === "home") return "";
  if (low.includes("ftvambient") || low.includes("ambient")) return "Ambient";
  if (low.includes("kayo")) return "Kayo";
  if (low.includes("youtube")) return "YouTube";
  if (low.includes("netflix")) return "Netflix";
  if (low.includes("disney")) return "Disney+";
  if (low.includes("prime") || low.includes("avod")) return "Prime Video";
  if (low.includes("spotify")) return "Spotify";
  return raw.split(".").pop();
}

function updateBadges() {
  const tile = document.getElementById("tile-firetv-status");
  const badge = document.getElementById("firetv-summary-badge");
  const fsBadge = document.getElementById("firestick-summary-badge");

  let text = "Loading…";
  let isOn = false;
  if (tvState || ftvState) {
    if (tvState?.online) {
      if (tvState.is_on) {
        isOn = true;
        const mode = tvState.mode;
        if (mode === "dtv") {
          text = tvState.channel ? `On · DTV Ch ${tvState.channel}` : "On · DTV";
        } else if (mode === "home") {
          text = "On · Home";
        } else if (mode === "firestick") {
          const app = ftvState?.online && ftvState?.awake ? formatFirestickApp(ftvState.app) : "";
          text = app ? `On · Firestick - ${app}` : "On · Firestick";
        } else {
          const app = ftvState?.online && ftvState?.awake ? formatFirestickApp(ftvState.app) : "";
          text = app ? `On · Firestick - ${app}` : "On";
        }
      } else {
        text = "Off";
      }
    } else if (ftvState?.online) {
      isOn = !!ftvState.awake;
      const app = formatFirestickApp(ftvState.app);
      text = ftvState.awake ? (app ? `Firestick - ${app}` : "Firestick") : "Asleep";
    } else {
      text = "Offline";
    }
  }

  for (const el of [tile, badge]) {
    if (el) {
      el.textContent = text;
      el.className = `ha-pill ${isOn ? "ha-pill-on" : "ha-pill-muted"}`;
    }
  }

  if (fsBadge) {
    let fsText = "Offline";
    let fsOn = false;
    if (ftvState?.online) {
      fsOn = !!ftvState.awake;
      const app = formatFirestickApp(ftvState.app);
      fsText = ftvState.awake ? (app ? `Awake · ${app}` : "Awake · Home") : "Asleep";
    }
    fsBadge.textContent = fsText;
    fsBadge.className = `ha-pill ${fsOn ? "ha-pill-on" : "ha-pill-muted"}`;
  }
}

async function fetchStatus() {
  try {
    const [tvRes, fsRes] = await Promise.allSettled([
      apiGet("/api/bartv/status"),
      apiGet("/api/firetv/status"),
    ]);
    if (tvRes.status === "fulfilled" && tvRes.value?.ok) tvState = tvRes.value.bartv;
    if (fsRes.status === "fulfilled" && fsRes.value?.ok) ftvState = fsRes.value.firetv;
    updateBadges();
  } catch (err) {
    console.warn("Bar TV/FireTV status failed:", err);
  }
}

async function sendAction(path, payload = {}, toastMsg = null) {
  try {
    const res = await apiPost(path, payload);
    if (res?.bartv) tvState = res.bartv;
    if (res?.firetv) ftvState = res.firetv;
    updateBadges();
    if (toastMsg) showToast(toastMsg, "ok");
  } catch (err) {
    showToast(err?.message || "Bar TV / Firestick command failed", "error");
  }
}

function switchModal(fromId, toId) {
  const cur = document.getElementById(fromId);
  const nxt = document.getElementById(toId);
  if (cur) cur.hidden = true;
  if (nxt) nxt.hidden = false;
}

export function mountFireTV() {
  const body = document.getElementById("firetv-body");
  const fsBody = document.getElementById("firestick-body");
  if (!body) return;

  body.innerHTML = `
    <div style="display:flex; flex-direction:column; gap:14px;">
      <style>
        .ha-btv-power-card {
          border: 1px solid rgba(52, 211, 153, 0.34);
          border-radius: 12px;
          padding: 14px;
          display: flex;
          flex-direction: column;
          gap: 11px;
          background: linear-gradient(135deg, rgba(16, 185, 129, 0.16) 0%, rgba(15, 23, 42, 0.22) 60%, rgba(15, 23, 42, 0.32) 100%);
          box-shadow: inset 0 1px 0 rgba(110, 231, 183, 0.2), 0 4px 16px rgba(0, 0, 0, 0.18);
        }
        .ha-btv-kicker {
          display: inline-flex;
          align-items: center;
          gap: 7px;
          font-size: 0.78rem;
          font-weight: 700;
          letter-spacing: 0.06em;
          text-transform: uppercase;
        }
        .ha-btv-dot {
          width: 8px;
          height: 8px;
          border-radius: 999px;
        }
        .ha-btv-power-row {
          display: grid;
          grid-template-columns: 1fr 1fr 1fr;
          gap: 8px;
        }
        .ha-btv-btn-on {
          border: 1px solid rgba(167, 243, 208, 0.32);
          background: linear-gradient(180deg, #10b981 0%, #059669 100%);
          color: #ecfdf5;
          font-weight: 800;
          box-shadow: 0 4px 12px rgba(16, 185, 129, 0.28);
        }
        .ha-btv-btn-on:hover { filter: brightness(1.08); }
        .ha-btv-btn-off {
          border: 1px solid rgba(251, 113, 133, 0.36);
          background: linear-gradient(180deg, rgba(225, 29, 72, 0.28) 0%, rgba(159, 18, 57, 0.22) 100%);
          color: #fecdd3;
          font-weight: 700;
        }
        .ha-btv-btn-off:hover { filter: brightness(1.12); }
        .ha-btv-launch-grid {
          display: grid;
          grid-template-columns: 1fr 1fr;
          gap: 10px;
        }
        .ha-btv-hero-tile {
          display: flex;
          flex-direction: column;
          align-items: flex-start;
          gap: 4px;
          padding: 13px 14px;
          border-radius: 12px;
          text-align: left;
          color: inherit;
          cursor: pointer;
          transition: transform 0.12s ease, filter 0.12s ease, box-shadow 0.12s ease;
        }
        .ha-btv-hero-tile:hover { filter: brightness(1.1); }
        .ha-btv-hero-tile:active { transform: scale(0.985); }
        .ha-btv-hero-firestick {
          border: 1px solid rgba(251, 146, 60, 0.42);
          background: linear-gradient(135deg, rgba(249, 115, 22, 0.24) 0%, rgba(234, 88, 12, 0.08) 65%, rgba(28, 14, 8, 0.28) 100%);
          box-shadow: inset 0 1px 0 rgba(253, 186, 116, 0.24), 0 4px 14px rgba(0, 0, 0, 0.18);
        }
        .ha-btv-hero-dtv {
          border: 1px solid rgba(56, 189, 248, 0.42);
          background: linear-gradient(135deg, rgba(14, 165, 233, 0.24) 0%, rgba(2, 132, 199, 0.08) 65%, rgba(8, 20, 32, 0.28) 100%);
          box-shadow: inset 0 1px 0 rgba(125, 211, 252, 0.24), 0 4px 14px rgba(0, 0, 0, 0.18);
        }
        .ha-btv-hero-icon {
          font-size: 1.35rem;
          line-height: 1;
          margin-bottom: 2px;
        }
        .ha-btv-hero-title {
          font-size: 0.94rem;
          font-weight: 800;
          letter-spacing: -0.01em;
        }
        .ha-btv-hero-sub {
          font-size: 0.72rem;
          opacity: 0.76;
        }
        .ha-btv-remote-card {
          border: 1px solid rgba(129, 140, 248, 0.34);
          border-radius: 12px;
          padding: 14px;
          display: flex;
          flex-direction: column;
          gap: 12px;
          align-items: center;
          background: linear-gradient(135deg, rgba(99, 102, 241, 0.15) 0%, rgba(30, 41, 59, 0.18) 60%, rgba(15, 23, 42, 0.3) 100%);
          box-shadow: inset 0 1px 0 rgba(165, 180, 252, 0.2), 0 4px 16px rgba(0, 0, 0, 0.18);
        }
        .ha-btv-dpad {
          display: grid;
          grid-template-columns: repeat(3, 68px);
          gap: 8px;
          justify-content: center;
        }
        .ha-btv-dpad-btn {
          height: 48px;
          border-radius: 11px;
          font-size: 1rem;
          font-weight: 700;
          background: rgba(255, 255, 255, 0.07);
          border: 1px solid rgba(255, 255, 255, 0.14);
        }
        .ha-btv-dpad-ok {
          height: 48px;
          border-radius: 11px;
          font-size: 0.92rem;
          font-weight: 800;
          border: 1px solid rgba(199, 210, 254, 0.35);
          background: linear-gradient(180deg, #6366f1 0%, #4f46e5 100%);
          color: #eef2ff;
          box-shadow: 0 4px 12px rgba(99, 102, 241, 0.35);
        }
        .ha-btv-dpad-ok:hover { filter: brightness(1.08); }
        .ha-btv-remote-bar {
          display: flex;
          gap: 8px;
          flex-wrap: wrap;
          justify-content: center;
          width: 100%;
          padding-top: 10px;
          border-top: 1px solid rgba(255, 255, 255, 0.1);
        }
      </style>

      <section class="ha-btv-power-card">
        <div class="ha-btv-kicker" style="color:#6ee7b7;">
          <span class="ha-btv-dot" style="background:#10b981; box-shadow:0 0 8px rgba(16,185,129,0.85);"></span>
          Kogan Bar TV
        </div>
        <div class="ha-btv-power-row">
          <button type="button" class="ha-btn ha-btv-btn-on" data-tv-input="home">⏻ On</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-tv-source="1">📥 Source</button>
          <button type="button" class="ha-btn ha-btv-btn-off" data-tv-power="false">⏾ Off</button>
        </div>
      </section>

      <div class="ha-btv-launch-grid">
        <button type="button" class="ha-btv-hero-tile ha-btv-hero-firestick" data-tv-input="firestick">
          <span class="ha-btv-hero-icon" aria-hidden="true">📺</span>
          <span class="ha-btv-hero-title" style="color:#fdba74;">Firestick 4K</span>
          <span class="ha-btv-hero-sub">Kayo · YouTube · Ambient</span>
        </button>
        <button type="button" class="ha-btv-hero-tile ha-btv-hero-dtv" data-tv-input="dtv">
          <span class="ha-btv-hero-icon" aria-hidden="true">📡</span>
          <span class="ha-btv-hero-title" style="color:#7dd3fc;">DTV Channels</span>
          <span class="ha-btv-hero-sub">Brisbane HD Guide</span>
        </button>
      </div>

      <section class="ha-btv-remote-card">
        <div class="ha-btv-kicker" style="width:100%; color:#a5b4fc;">
          <span class="ha-btv-dot" style="background:#818cf8; box-shadow:0 0 8px rgba(129,140,248,0.85);"></span>
          Kogan Remote
        </div>
        <div class="ha-btv-dpad">
          <div></div>
          <button type="button" class="ha-btn ha-btv-dpad-btn" data-tv-key="DPAD_UP" aria-label="Up">▲</button>
          <div></div>
          <button type="button" class="ha-btn ha-btv-dpad-btn" data-tv-key="DPAD_LEFT" aria-label="Left">◀</button>
          <button type="button" class="ha-btn ha-btv-dpad-ok" data-tv-key="DPAD_CENTER">OK</button>
          <button type="button" class="ha-btn ha-btv-dpad-btn" data-tv-key="DPAD_RIGHT" aria-label="Right">▶</button>
          <div></div>
          <button type="button" class="ha-btn ha-btv-dpad-btn" data-tv-key="DPAD_DOWN" aria-label="Down">▼</button>
          <div></div>
        </div>
        <div class="ha-btv-remote-bar">
          <button type="button" class="ha-btn ha-btn-ghost" data-tv-key="BACK">↩ Back</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-tv-key="HOME">⌂ Home</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-tv-key="VOLUME_DOWN">🔉 Vol −</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-tv-mute="1">🔇 Mute</button>
          <button type="button" class="ha-btn ha-btn-ghost" data-tv-key="VOLUME_UP">🔊 Vol +</button>
        </div>
      </section>
    </div>
  `;

  if (fsBody) {
    fsBody.innerHTML = `
      <div style="display:flex; flex-direction:column; gap:14px;">
        <style>
          .ha-kayo-card {
            border: 1px solid rgba(0, 229, 96, 0.36);
            border-radius: 12px;
            padding: 14px;
            display: flex;
            flex-direction: column;
            gap: 12px;
            background: linear-gradient(135deg, rgba(0, 229, 96, 0.18) 0%, rgba(0, 175, 72, 0.06) 55%, rgba(6, 20, 12, 0.24) 100%);
            box-shadow: inset 0 1px 0 rgba(0, 229, 96, 0.22), 0 4px 16px rgba(0, 0, 0, 0.18);
          }
          .ha-kayo-head {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 8px;
          }
          .ha-kayo-kicker {
            display: inline-flex;
            align-items: center;
            gap: 7px;
            font-size: 0.78rem;
            font-weight: 700;
            letter-spacing: 0.06em;
            text-transform: uppercase;
            color: #4ade80;
          }
          .ha-kayo-dot {
            width: 8px;
            height: 8px;
            border-radius: 999px;
            background: #00e560;
            box-shadow: 0 0 8px rgba(0, 229, 96, 0.85);
          }
          .ha-kayo-sub {
            font-size: 0.74rem;
            opacity: 0.75;
          }
          .ha-kayo-btn {
            display: inline-flex;
            align-items: center;
            justify-content: space-between;
            gap: 14px;
            width: 100%;
            min-height: 52px;
            padding: 10px 16px;
            border-radius: 10px;
            border: 1px solid rgba(255, 255, 255, 0.22);
            background: linear-gradient(180deg, #1af272 0%, #00c853 100%);
            color: #051e10;
            font-weight: 800;
            font-size: 0.92rem;
            cursor: pointer;
            box-shadow: 0 4px 14px rgba(0, 229, 96, 0.28);
            transition: transform 0.12s ease, filter 0.12s ease, box-shadow 0.12s ease;
          }
          .ha-kayo-btn:hover {
            filter: brightness(1.06);
            box-shadow: 0 6px 18px rgba(0, 229, 96, 0.38);
          }
          .ha-kayo-btn:active {
            transform: scale(0.985);
          }
          .ha-kayo-brand {
            display: inline-flex;
            align-items: center;
            gap: 8px;
          }
          .ha-kayo-cta {
            display: inline-flex;
            align-items: center;
            gap: 6px;
            padding: 4px 10px;
            border-radius: 999px;
            background: rgba(5, 30, 16, 0.16);
            font-size: 0.78rem;
            font-weight: 700;
            letter-spacing: 0.02em;
          }
          .ha-ambient-card {
            border: 1px solid rgba(168, 85, 247, 0.36);
            border-radius: 12px;
            padding: 14px;
            display: flex;
            flex-direction: column;
            gap: 10px;
            background: linear-gradient(135deg, rgba(168, 85, 247, 0.18) 0%, rgba(124, 58, 237, 0.07) 55%, rgba(18, 10, 28, 0.24) 100%);
            box-shadow: inset 0 1px 0 rgba(192, 132, 252, 0.22), 0 4px 16px rgba(0, 0, 0, 0.18);
          }
          .ha-ambient-kicker {
            display: inline-flex;
            align-items: center;
            gap: 7px;
            font-size: 0.78rem;
            font-weight: 700;
            letter-spacing: 0.06em;
            text-transform: uppercase;
            color: #c084fc;
          }
          .ha-ambient-dot {
            width: 8px;
            height: 8px;
            border-radius: 999px;
            background: #a855f7;
            box-shadow: 0 0 8px rgba(168, 85, 247, 0.85);
          }
          .ha-ambient-btn {
            border: 1px solid rgba(233, 213, 255, 0.28);
            background: linear-gradient(180deg, #a855f7 0%, #7c3aed 100%);
            color: #faf5ff;
            font-weight: 700;
            box-shadow: 0 4px 14px rgba(147, 51, 234, 0.34);
            transition: transform 0.12s ease, filter 0.12s ease, box-shadow 0.12s ease;
          }
          .ha-ambient-btn:hover {
            filter: brightness(1.08);
            box-shadow: 0 6px 18px rgba(147, 51, 234, 0.46);
          }
          .ha-ambient-btn:active {
            transform: scale(0.98);
          }
          .ha-yt-card {
            border: 1px solid rgba(255, 45, 45, 0.38);
            border-radius: 12px;
            padding: 14px;
            display: flex;
            flex-direction: column;
            gap: 11px;
            background: linear-gradient(135deg, rgba(255, 0, 0, 0.18) 0%, rgba(204, 0, 0, 0.07) 55%, rgba(24, 8, 8, 0.26) 100%);
            box-shadow: inset 0 1px 0 rgba(255, 130, 130, 0.22), 0 4px 16px rgba(0, 0, 0, 0.18);
          }
          .ha-yt-head {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 8px;
          }
          .ha-yt-kicker {
            display: inline-flex;
            align-items: center;
            gap: 7px;
            font-size: 0.78rem;
            font-weight: 700;
            letter-spacing: 0.06em;
            text-transform: uppercase;
            color: #ff6b6b;
          }
          .ha-yt-dot {
            width: 8px;
            height: 8px;
            border-radius: 999px;
            background: #ff0000;
            box-shadow: 0 0 8px rgba(255, 0, 0, 0.85);
          }
          .ha-yt-sub {
            font-size: 0.74rem;
            opacity: 0.78;
          }
          .ha-yt-btn {
            display: inline-flex;
            align-items: center;
            justify-content: space-between;
            gap: 12px;
            width: 100%;
            min-height: 50px;
            padding: 9px 15px;
            border-radius: 10px;
            border: 1px solid rgba(255, 255, 255, 0.24);
            background: linear-gradient(180deg, #ff2626 0%, #cc0000 100%);
            color: #ffffff;
            font-weight: 800;
            font-size: 0.92rem;
            cursor: pointer;
            box-shadow: 0 4px 14px rgba(220, 0, 0, 0.32);
            transition: transform 0.12s ease, filter 0.12s ease, box-shadow 0.12s ease;
          }
          .ha-yt-btn:hover {
            filter: brightness(1.07);
            box-shadow: 0 6px 18px rgba(255, 0, 0, 0.42);
          }
          .ha-yt-btn:active {
            transform: scale(0.985);
          }
          .ha-yt-brand {
            display: inline-flex;
            align-items: center;
            gap: 9px;
          }
          .ha-yt-cta {
            display: inline-flex;
            align-items: center;
            gap: 6px;
            padding: 4px 10px;
            border-radius: 999px;
            background: rgba(255, 255, 255, 0.18);
            color: #ffffff;
            font-size: 0.76rem;
            font-weight: 700;
            letter-spacing: 0.02em;
          }
          .ha-yt-search-btn {
            border: 1px solid rgba(255, 255, 255, 0.22);
            background: linear-gradient(180deg, #ff2626 0%, #cc0000 100%);
            color: #ffffff;
            font-weight: 700;
          }
          .ha-yt-search-btn:hover {
            filter: brightness(1.08);
          }
        </style>
        <section class="ha-kayo-card">
          <div class="ha-kayo-head">
            <div class="ha-kayo-kicker"><span class="ha-kayo-dot"></span>Kayo Sports</div>
            <div class="ha-kayo-sub">Live &amp; On-Demand</div>
          </div>
          <button type="button" class="ha-kayo-btn" data-ftv-app="kayo" aria-label="Launch Kayo Sports">
            <span class="ha-kayo-brand">
              <svg width="112" height="28" viewBox="0 0 112 28" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
                <rect x="0.5" y="1.5" width="70" height="25" rx="6" fill="#061d10"/>
                <text x="35.5" y="19.5" text-anchor="middle" fill="#00E560" font-family="system-ui, -apple-system, Segoe UI, Roboto, sans-serif" font-size="18" font-weight="900" font-style="italic" letter-spacing="-0.8">kayo</text>
                <text x="76" y="18.5" fill="#051e10" font-family="system-ui, -apple-system, Segoe UI, Roboto, sans-serif" font-size="10.5" font-weight="900" letter-spacing="0.8">SPORTS</text>
              </svg>
            </span>
            <span class="ha-kayo-cta">▶ Launch</span>
          </button>
        </section>

        <section class="ha-yt-card">
          <div class="ha-yt-head">
            <div class="ha-yt-kicker"><span class="ha-yt-dot"></span>YouTube</div>
            <div class="ha-yt-sub">Ad-Free via SmartTube</div>
          </div>
          <button type="button" class="ha-yt-btn" data-ftv-app="smarttube" aria-label="Launch SmartTube">
            <span class="ha-yt-brand">
              <svg width="34" height="24" viewBox="0 0 34 24" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
                <rect x="0.5" y="0.5" width="33" height="23" rx="6" fill="#FFFFFF"/>
                <polygon points="14,7.5 23,12 14,16.5" fill="#FF0000"/>
              </svg>
              <span style="font-size:1.08rem; font-weight:900; letter-spacing:-0.02em; color:#ffffff;">YouTube</span>
            </span>
            <span class="ha-yt-cta">▶ Open SmartTube</span>
          </button>
          <div style="display:flex; gap:6px; flex-wrap:wrap;">
            <input id="yt-search-input" type="text" placeholder="Search YouTube or paste video URL…" style="flex:1; min-width:160px; padding:7px 10px; border-radius:8px; border:1px solid rgba(255,255,255,0.22); background:rgba(0,0,0,0.28); color:inherit; font-size:0.85rem;" />
            <button type="button" class="ha-btn ha-yt-search-btn" id="yt-search-btn">Search</button>
            <button type="button" class="ha-btn ha-btn-ghost" id="yt-search-clear" title="Clear search">Clear</button>
          </div>
          <div id="yt-quick-chips" style="display:flex; gap:6px; flex-wrap:wrap;">
            <button type="button" class="ha-btn ha-btn-ghost" style="padding:4px 9px; font-size:0.75rem;" data-yt-chip="official music videos">🎵 Music Videos</button>
            <button type="button" class="ha-btn ha-btn-ghost" style="padding:4px 9px; font-size:0.75rem;" data-yt-chip="live world news">📰 Live News</button>
            <button type="button" class="ha-btn ha-btn-ghost" style="padding:4px 9px; font-size:0.75rem;" data-yt-chip="sports highlights">🏆 Sports</button>
            <button type="button" class="ha-btn ha-btn-ghost" style="padding:4px 9px; font-size:0.75rem;" data-yt-chip="full live rock concert">🎸 Concerts</button>
            <button type="button" class="ha-btn ha-btn-ghost" style="padding:4px 9px; font-size:0.75rem;" data-yt-chip="4k hdr 60fps demo">📺 4K Demos</button>
            <button type="button" class="ha-btn ha-btn-ghost" style="padding:4px 9px; font-size:0.75rem;" data-yt-chip="stand up comedy clips">😂 Comedy</button>
          </div>
          <div id="yt-search-results" style="display:flex; flex-direction:column; gap:8px; max-height:340px; overflow-y:auto;"></div>
          <div style="display:flex; flex-direction:column; gap:6px; padding-top:8px; border-top:1px solid rgba(255,255,255,0.1);">
            <div style="display:flex; align-items:center; justify-content:space-between; gap:8px;">
              <div style="font-size:0.72rem; opacity:0.7; text-transform:uppercase; letter-spacing:0.04em;">Pinned Videos</div>
              <button type="button" class="ha-btn ha-btn-ghost" id="yt-pin-toggle" style="padding:3px 9px; font-size:0.74rem;">📌 Pin Link</button>
            </div>
            <div id="yt-pins-list" style="display:flex; gap:6px; flex-wrap:wrap;"></div>
          </div>
          <div id="yt-pin-panel" style="display:none; flex-direction:column; gap:8px; padding-top:8px; border-top:1px solid rgba(255,255,255,0.1);">
            <div style="font-size:0.72rem; opacity:0.7; text-transform:uppercase; letter-spacing:0.04em;">Pin a YouTube Link</div>
            <div style="display:flex; gap:6px; flex-wrap:wrap;">
              <input id="yt-pin-url" type="url" placeholder="Paste YouTube URL (https://…)" style="flex:2; min-width:180px; padding:7px 10px; border-radius:8px; border:1px solid rgba(255,255,255,0.22); background:rgba(0,0,0,0.28); color:inherit; font-size:0.85rem;" />
              <input id="yt-pin-title" type="text" placeholder="Short label (optional)" style="flex:1; min-width:130px; padding:7px 10px; border-radius:8px; border:1px solid rgba(255,255,255,0.22); background:rgba(0,0,0,0.28); color:inherit; font-size:0.85rem;" />
            </div>
            <div style="display:flex; gap:6px; flex-wrap:wrap;">
              <button type="button" class="ha-btn ha-yt-search-btn" id="yt-pin-save">📌 Pin</button>
              <button type="button" class="ha-btn ha-btn-ghost" id="yt-pin-save-play">▶ Pin &amp; Play</button>
            </div>
          </div>
          <div id="yt-recent-wrap" style="display:none; flex-direction:column; gap:6px; padding-top:8px; border-top:1px solid rgba(255,255,255,0.1);">
            <div style="display:flex; align-items:center; justify-content:space-between; gap:8px;">
              <div style="font-size:0.72rem; opacity:0.7; text-transform:uppercase; letter-spacing:0.04em;">Recently Played</div>
              <button type="button" class="ha-btn ha-btn-ghost" id="yt-recent-clear" style="padding:2px 8px; font-size:0.72rem;">Clear</button>
            </div>
            <div id="yt-recent-list" style="display:flex; gap:6px; flex-wrap:wrap;"></div>
          </div>
        </section>

        <section class="ha-ambient-card">
          <div style="display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap;">
            <div class="ha-ambient-kicker"><span class="ha-ambient-dot"></span>Ambient Visuals</div>
            <div id="ambient-current-label" style="font-size:0.78rem; opacity:0.75; max-width:260px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">Ambient: Default</div>
          </div>
          <div style="display:flex; gap:8px; flex-wrap:wrap;">
            <button type="button" class="ha-btn ha-ambient-btn" data-ftv-ambient="1">✨ Launch Ambient</button>
            <button type="button" class="ha-btn ha-btn-ghost" id="ambient-picker-toggle">🔍 Search YouTube</button>
            <button type="button" class="ha-btn ha-btn-ghost" id="ambient-pin-toggle">📌 Pin Link</button>
          </div>
          <div style="display:flex; flex-direction:column; gap:6px; padding-top:6px; border-top:1px solid var(--border, rgba(255,255,255,0.08));">
            <div style="font-size:0.72rem; opacity:0.65; text-transform:uppercase; letter-spacing:0.04em;">Pinned Visuals</div>
            <div id="ambient-presets-list" style="display:flex; gap:6px; flex-wrap:wrap;"></div>
          </div>
          <div id="ambient-pin-panel" style="display:none; flex-direction:column; gap:8px; padding-top:8px; border-top:1px solid var(--border, rgba(255,255,255,0.1));">
            <div style="font-size:0.72rem; opacity:0.65; text-transform:uppercase; letter-spacing:0.04em;">Pin a YouTube Link</div>
            <div style="display:flex; gap:6px; flex-wrap:wrap;">
              <input id="ambient-pin-url" type="url" placeholder="Paste YouTube URL (https://…)" style="flex:2; min-width:180px; padding:7px 10px; border-radius:8px; border:1px solid var(--border, rgba(255,255,255,0.18)); background:rgba(0,0,0,0.25); color:inherit; font-size:0.85rem;" />
              <input id="ambient-pin-title" type="text" placeholder="Short label (optional)" style="flex:1; min-width:130px; padding:7px 10px; border-radius:8px; border:1px solid var(--border, rgba(255,255,255,0.18)); background:rgba(0,0,0,0.25); color:inherit; font-size:0.85rem;" />
            </div>
            <div style="display:flex; gap:6px; flex-wrap:wrap;">
              <button type="button" class="ha-btn ha-btn-primary" id="ambient-pin-save">📌 Pin</button>
              <button type="button" class="ha-btn ha-btn-ghost" id="ambient-pin-save-play">▶ Pin &amp; Play</button>
            </div>
          </div>
          <div id="ambient-picker-panel" style="display:none; flex-direction:column; gap:10px; padding-top:8px; border-top:1px solid var(--border, rgba(255,255,255,0.1));">
            <div style="display:flex; gap:6px; flex-wrap:wrap;">
              <input id="ambient-search-input" type="text" placeholder="Search YouTube or paste URL…" style="flex:1; min-width:160px; padding:7px 10px; border-radius:8px; border:1px solid var(--border, rgba(255,255,255,0.18)); background:rgba(0,0,0,0.25); color:inherit; font-size:0.85rem;" />
              <button type="button" class="ha-btn ha-btn-primary" id="ambient-search-btn">Search</button>
              <button type="button" class="ha-btn ha-btn-ghost" id="ambient-search-clear" title="Clear search">Clear</button>
            </div>
            <div id="ambient-quick-chips" style="display:flex; gap:6px; flex-wrap:wrap;">
              <button type="button" class="ha-btn ha-btn-ghost" style="padding:4px 9px; font-size:0.75rem;" data-ambient-chip="4k kaleidoscope visuals">🌀 Kaleidoscope 4K</button>
              <button type="button" class="ha-btn ha-btn-ghost" style="padding:4px 9px; font-size:0.75rem;" data-ambient-chip="4k crackling fireplace ambient">🔥 Fireplace 4K</button>
              <button type="button" class="ha-btn ha-btn-ghost" style="padding:4px 9px; font-size:0.75rem;" data-ambient-chip="4k coral reef aquarium ambient">🌊 Ocean Reef 4K</button>
              <button type="button" class="ha-btn ha-btn-ghost" style="padding:4px 9px; font-size:0.75rem;" data-ambient-chip="4k space nebula ambient visuals">🌌 Space 4K</button>
              <button type="button" class="ha-btn ha-btn-ghost" style="padding:4px 9px; font-size:0.75rem;" data-ambient-chip="4k cyberpunk rain neon city ambient">🌧️ Rain &amp; Neon</button>
              <button type="button" class="ha-btn ha-btn-ghost" style="padding:4px 9px; font-size:0.75rem;" data-ambient-chip="4k abstract liquid visuals ambient">🎨 Liquid Visuals</button>
            </div>
            <div id="ambient-search-results" style="display:flex; flex-direction:column; gap:8px; max-height:340px; overflow-y:auto;"></div>
          </div>
        </section>

        <section style="border:1px solid var(--border, rgba(255,255,255,0.12)); border-radius:12px; padding:12px; display:flex; flex-direction:column; gap:10px; align-items:center;">
          <div style="width:100%; font-size:0.78rem; opacity:0.75; text-transform:uppercase; letter-spacing:0.04em;">Firestick Remote</div>
          <div style="display:grid; grid-template-columns:repeat(3, 72px); gap:8px; justify-content:center;">
            <div></div>
            <button type="button" class="ha-btn ha-btn-ghost" data-ftv-key="up" aria-label="Up">▲</button>
            <div></div>
            <button type="button" class="ha-btn ha-btn-ghost" data-ftv-key="left" aria-label="Left">◀</button>
            <button type="button" class="ha-btn ha-btn-primary" data-ftv-key="select">OK</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-ftv-key="right" aria-label="Right">▶</button>
            <div></div>
            <button type="button" class="ha-btn ha-btn-ghost" data-ftv-key="down" aria-label="Down">▼</button>
            <div></div>
          </div>
          <div style="display:flex; gap:8px; flex-wrap:wrap; justify-content:center; margin-top:4px;">
            <button type="button" class="ha-btn ha-btn-ghost" data-ftv-key="back">↩ Back</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-ftv-key="home">⌂ Home</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-ftv-key="play_pause">⏯ Play/Pause</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-ftv-key="menu">☰ Menu</button>
          </div>
        </section>
        <section style="border:1px solid var(--border, rgba(255,255,255,0.12)); border-radius:12px; padding:12px; display:flex; flex-direction:column; gap:10px; align-items:center;">
          <div style="width:100%; font-size:0.78rem; opacity:0.75; text-transform:uppercase; letter-spacing:0.04em;">Kogan TV Volume</div>
          <div style="display:flex; gap:8px; flex-wrap:wrap; justify-content:center;">
            <button type="button" class="ha-btn ha-btn-ghost" data-tv-key="VOLUME_DOWN">🔉 Vol −</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-tv-mute="1">🔇 Mute</button>
            <button type="button" class="ha-btn ha-btn-ghost" data-tv-key="VOLUME_UP">🔊 Vol +</button>
          </div>
        </section>
      </div>
    `;

    const escHtml = (s) => String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

    let latestYtCfg = { pins: [], recent: [] };

    function isYtPinned(url) {
      return (latestYtCfg.pins || []).some((p) => p.url === url);
    }

    function syncYtPinButtons() {
      fsBody.querySelectorAll("[data-yt-pin]").forEach((btn) => {
        const url = btn.getAttribute("data-yt-pin");
        const pinned = isYtPinned(url);
        btn.textContent = pinned ? "✓ Pinned" : "📌 Pin";
        btn.classList.toggle("ha-yt-search-btn", pinned);
        btn.classList.toggle("ha-btn-ghost", !pinned);
      });
    }

    function renderYtConfig(cfg) {
      latestYtCfg = cfg || { pins: [], recent: [] };
      const pinsBox = fsBody.querySelector("#yt-pins-list");
      if (pinsBox) {
        const pins = latestYtCfg.pins || [];
        if (!pins.length) {
          pinsBox.innerHTML = `<span style="font-size:0.78rem; opacity:0.65;">No pinned videos yet — search above or tap Pin Link to save favourites.</span>`;
        } else {
          pinsBox.innerHTML = pins.map((p) => `
            <span style="display:inline-flex; align-items:center; gap:5px; background:rgba(255,255,255,0.09); border:1px solid rgba(255,255,255,0.14); border-radius:999px; padding:4px 10px; font-size:0.78rem;">
              <button type="button" data-yt-play="${escHtml(p.url)}" data-yt-title="${escHtml(p.title)}" title="Play ${escHtml(p.title)}" style="background:none; border:none; color:inherit; cursor:pointer; padding:0; max-width:200px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">▶ ${escHtml(p.title)}</button>
              <button type="button" data-yt-del="${escHtml(p.url)}" title="Unpin" aria-label="Unpin ${escHtml(p.title)}" style="background:none; border:none; color:inherit; opacity:0.65; cursor:pointer; padding:0 2px; font-size:0.85rem;">×</button>
            </span>
          `).join("");
        }
      }
      const recentWrap = fsBody.querySelector("#yt-recent-wrap");
      const recentBox = fsBody.querySelector("#yt-recent-list");
      const recent = latestYtCfg.recent || [];
      if (recentWrap && recentBox) {
        if (!recent.length) {
          recentWrap.style.display = "none";
          recentBox.innerHTML = "";
        } else {
          recentWrap.style.display = "flex";
          recentBox.innerHTML = recent.map((r) => `
            <button type="button" data-yt-play="${escHtml(r.url)}" data-yt-title="${escHtml(r.title)}" title="Replay ${escHtml(r.title)}" style="display:inline-flex; align-items:center; gap:4px; background:rgba(0,0,0,0.28); border:1px solid rgba(255,255,255,0.12); color:inherit; border-radius:999px; padding:3px 10px; font-size:0.75rem; cursor:pointer; max-width:210px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">⏱ ${escHtml(r.title)}</button>
          `).join("");
        }
      }
      syncYtPinButtons();
    }

    async function loadYtConfig() {
      try {
        const res = await apiGet("/api/firetv/youtube/config");
        if (res?.ok) renderYtConfig(res);
      } catch (_) {}
    }

    async function playYouTubeUrl(url, title) {
      const label = title || url;
      const res = await apiPost("/api/firetv/youtube/play", { url, title: label });
      if (res?.ok) {
        if (res.config) renderYtConfig(res.config);
        showToast(`Playing in SmartTube: ${label}`);
      } else {
        showToast(res?.error || "SmartTube playback failed");
      }
    }

    async function pinYouTubeUrl(url, title, launchNow = false) {
      const label = title || url;
      const res = await apiPost("/api/firetv/youtube/config", { url, title: label, pin: true });
      if (res?.ok) {
        renderYtConfig(res);
        if (launchNow) {
          await playYouTubeUrl(url, label);
        } else {
          showToast(`Pinned: ${label}`);
        }
      }
    }

    async function submitYtPinLink(launchNow) {
      const urlInp = fsBody.querySelector("#yt-pin-url");
      const titleInp = fsBody.querySelector("#yt-pin-title");
      if (!urlInp) return;
      const url = urlInp.value.trim();
      if (!/^https?:\/\//i.test(url)) {
        showToast("Please paste a valid http(s) YouTube URL.");
        urlInp.focus();
        return;
      }
      const title = (titleInp?.value || "").trim() || url;
      await pinYouTubeUrl(url, title, launchNow);
      urlInp.value = "";
      if (titleInp) titleInp.value = "";
    }

    async function runYouTubeSearch() {
      const inp = fsBody.querySelector("#yt-search-input");
      const out = fsBody.querySelector("#yt-search-results");
      const btn = fsBody.querySelector("#yt-search-btn");
      if (!inp || !out) return;
      const q = inp.value.trim();
      if (!q) return;
      if (/^https?:\/\//i.test(q)) {
        await playYouTubeUrl(q, q);
        inp.value = "";
        return;
      }
      if (btn) {
        btn.disabled = true;
        btn.textContent = "Searching…";
      }
      out.innerHTML = `<div style="font-size:0.8rem; opacity:0.8; padding:4px 2px;">Searching YouTube for “${escHtml(q)}”…</div>`;
      try {
        const res = await apiGet(`/api/firetv/youtube/search?q=${encodeURIComponent(q)}`);
        const items = res?.results || [];
        if (!items.length) {
          out.innerHTML = `<div style="font-size:0.8rem; opacity:0.8; padding:4px 2px;">No YouTube results found for “${escHtml(q)}”.</div>`;
          return;
        }
        out.innerHTML = items.map((it) => {
          const pinned = isYtPinned(it.url);
          return `
            <div style="display:flex; align-items:center; gap:10px; padding:7px; border-radius:10px; background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1);">
              <div style="position:relative; flex-shrink:0; width:96px; height:54px; border-radius:6px; overflow:hidden; background:rgba(0,0,0,0.45);">
                <img src="${escHtml(it.thumbnail)}" alt="" loading="lazy" style="width:100%; height:100%; object-fit:cover; display:block;" />
                ${it.duration ? `<span style="position:absolute; right:4px; bottom:4px; background:rgba(0,0,0,0.85); color:#fff; font-size:0.65rem; font-weight:600; padding:1px 4px; border-radius:4px; line-height:1.2;">${escHtml(it.duration)}</span>` : ""}
              </div>
              <div style="flex:1; min-width:0; display:flex; flex-direction:column; gap:3px;">
                <div style="font-size:0.82rem; font-weight:600; line-height:1.25; display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden;" title="${escHtml(it.title)}">${escHtml(it.title)}</div>
                <div style="font-size:0.72rem; opacity:0.72; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${escHtml(it.channel || "YouTube")}</div>
              </div>
              <div style="display:flex; flex-direction:column; gap:4px; flex-shrink:0;">
                <button type="button" class="ha-btn ha-yt-search-btn" style="padding:4px 10px; font-size:0.75rem;" data-yt-play="${escHtml(it.url)}" data-yt-title="${escHtml(it.title)}">▶ Play</button>
                <button type="button" class="ha-btn ${pinned ? "ha-yt-search-btn" : "ha-btn-ghost"}" style="padding:4px 10px; font-size:0.75rem;" data-yt-pin="${escHtml(it.url)}" data-yt-title="${escHtml(it.title)}">${pinned ? "✓ Pinned" : "📌 Pin"}</button>
              </div>
            </div>
          `;
        }).join("");
      } catch (_) {
        out.innerHTML = `<div style="font-size:0.8rem; color:#fca5a5; padding:4px 2px;">YouTube search failed.</div>`;
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = "Search";
        }
      }
    }

    let latestAmbientCfg = { url: "", title: "", presets: [] };

    function isAmbientPinned(url) {
      return (latestAmbientCfg.presets || []).some((p) => p.url === url);
    }

    function syncPinButtons() {
      fsBody.querySelectorAll("[data-ambient-pin]").forEach((btn) => {
        const url = btn.getAttribute("data-ambient-pin");
        const pinned = isAmbientPinned(url);
        btn.textContent = pinned ? "✓ Pinned" : "📌 Pin";
        btn.classList.toggle("ha-btn-primary", pinned);
        btn.classList.toggle("ha-btn-ghost", !pinned);
      });
    }

    function renderAmbientConfig(cfg) {
      latestAmbientCfg = cfg || { url: "", title: "", presets: [] };
      const lbl = fsBody.querySelector("#ambient-current-label");
      if (lbl) {
        const title = latestAmbientCfg.title || "Default";
        lbl.textContent = `Ambient: ${title}`;
        lbl.title = title;
      }
      const box = fsBody.querySelector("#ambient-presets-list");
      if (box) {
        const presets = latestAmbientCfg.presets || [];
        if (!presets.length) {
          box.innerHTML = `<span style="font-size:0.78rem; opacity:0.6;">No pinned visuals yet — search YouTube or tap Pin Link to save favourites.</span>`;
        } else {
          box.innerHTML = presets.map((p) => {
            const active = latestAmbientCfg.url && p.url === latestAmbientCfg.url;
            const bg = active ? "rgba(56,189,248,0.18)" : "rgba(255,255,255,0.08)";
            const border = active ? "1px solid rgba(56,189,248,0.45)" : "1px solid rgba(255,255,255,0.12)";
            return `
              <span style="display:inline-flex; align-items:center; gap:5px; background:${bg}; border:${border}; border-radius:999px; padding:4px 10px; font-size:0.78rem;">
                <button type="button" data-ambient-play="${escHtml(p.url)}" data-ambient-title="${escHtml(p.title)}" title="Play ${escHtml(p.title)}" style="background:none; border:none; color:inherit; cursor:pointer; padding:0; max-width:200px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">▶ ${escHtml(p.title)}</button>
                <button type="button" data-ambient-del="${escHtml(p.url)}" title="Unpin" aria-label="Unpin ${escHtml(p.title)}" style="background:none; border:none; color:inherit; opacity:0.65; cursor:pointer; padding:0 2px; font-size:0.85rem;">×</button>
              </span>
            `;
          }).join("");
        }
      }
      syncPinButtons();
    }

    async function loadAmbientConfig() {
      try {
        const res = await apiGet("/api/firetv/ambient/config");
        if (res?.ok) renderAmbientConfig(res);
      } catch (_) {}
    }

    async function saveAmbient(url, title, savePreset, launchNow, pinOnly = false) {
      const res = await apiPost("/api/firetv/ambient/config", {
        url,
        title,
        save_preset: savePreset,
        pin_only: pinOnly,
      });
      if (res?.ok) {
        renderAmbientConfig(res);
        if (launchNow) {
          showToast(`Launching: ${title}`);
          await sendAction("/api/firetv/ambient", { url }, `Launching ${title}…`);
        } else {
          showToast(pinOnly ? `Pinned: ${title}` : `Saved ambient: ${title}`);
        }
      }
    }

    async function submitPinLink(launchNow) {
      const urlInp = fsBody.querySelector("#ambient-pin-url");
      const titleInp = fsBody.querySelector("#ambient-pin-title");
      if (!urlInp) return;
      const url = urlInp.value.trim();
      if (!/^https?:\/\//i.test(url)) {
        showToast("Please paste a valid http(s) YouTube URL.");
        urlInp.focus();
        return;
      }
      const title = (titleInp?.value || "").trim() || url;
      await saveAmbient(url, title, true, launchNow, !launchNow);
      urlInp.value = "";
      if (titleInp) titleInp.value = "";
    }

    async function runAmbientSearch() {
      const inp = fsBody.querySelector("#ambient-search-input");
      const out = fsBody.querySelector("#ambient-search-results");
      const btn = fsBody.querySelector("#ambient-search-btn");
      if (!inp || !out) return;
      const q = inp.value.trim();
      if (!q) return;
      if (/^https?:\/\//i.test(q)) {
        await saveAmbient(q, q, true, true, false);
        inp.value = "";
        return;
      }
      if (btn) {
        btn.disabled = true;
        btn.textContent = "Searching…";
      }
      out.innerHTML = `<div style="font-size:0.8rem; opacity:0.75; padding:4px 2px;">Searching YouTube for “${escHtml(q)}”…</div>`;
      try {
        const res = await apiGet(`/api/firetv/ambient/search?q=${encodeURIComponent(q)}`);
        const items = res?.results || [];
        if (!items.length) {
          out.innerHTML = `<div style="font-size:0.8rem; opacity:0.75; padding:4px 2px;">No YouTube results found for “${escHtml(q)}”.</div>`;
          return;
        }
        out.innerHTML = items.map((it) => {
          const pinned = isAmbientPinned(it.url);
          return `
            <div style="display:flex; align-items:center; gap:10px; padding:7px; border-radius:10px; background:rgba(255,255,255,0.04); border:1px solid rgba(255,255,255,0.08);">
              <div style="position:relative; flex-shrink:0; width:96px; height:54px; border-radius:6px; overflow:hidden; background:rgba(0,0,0,0.4);">
                <img src="${escHtml(it.thumbnail)}" alt="" loading="lazy" style="width:100%; height:100%; object-fit:cover; display:block;" />
                ${it.duration ? `<span style="position:absolute; right:4px; bottom:4px; background:rgba(0,0,0,0.82); color:#fff; font-size:0.65rem; font-weight:600; padding:1px 4px; border-radius:4px; line-height:1.2;">${escHtml(it.duration)}</span>` : ""}
              </div>
              <div style="flex:1; min-width:0; display:flex; flex-direction:column; gap:3px;">
                <div style="font-size:0.82rem; font-weight:600; line-height:1.25; display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden;" title="${escHtml(it.title)}">${escHtml(it.title)}</div>
                <div style="font-size:0.72rem; opacity:0.7; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${escHtml(it.channel || "YouTube")}</div>
              </div>
              <div style="display:flex; flex-direction:column; gap:4px; flex-shrink:0;">
                <button type="button" class="ha-btn ha-btn-primary" style="padding:4px 10px; font-size:0.75rem;" data-ambient-play="${escHtml(it.url)}" data-ambient-title="${escHtml(it.title)}">▶ Play</button>
                <button type="button" class="ha-btn ${pinned ? "ha-btn-primary" : "ha-btn-ghost"}" style="padding:4px 10px; font-size:0.75rem;" data-ambient-pin="${escHtml(it.url)}" data-ambient-title="${escHtml(it.title)}">${pinned ? "✓ Pinned" : "📌 Pin"}</button>
              </div>
            </div>
          `;
        }).join("");
      } catch (_) {
        out.innerHTML = `<div style="font-size:0.8rem; color:#f87171; padding:4px 2px;">Search failed.</div>`;
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = "Search";
        }
      }
    }

    fsBody.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && e.target.id === "yt-search-input") {
        e.preventDefault();
        runYouTubeSearch();
      } else if (e.key === "Enter" && (e.target.id === "yt-pin-url" || e.target.id === "yt-pin-title")) {
        e.preventDefault();
        submitYtPinLink(false);
      } else if (e.key === "Enter" && e.target.id === "ambient-search-input") {
        e.preventDefault();
        runAmbientSearch();
      } else if (e.key === "Enter" && (e.target.id === "ambient-pin-url" || e.target.id === "ambient-pin-title")) {
        e.preventDefault();
        submitPinLink(false);
      }
    });
    loadYtConfig();
    loadAmbientConfig();

    fsBody.addEventListener("click", async (e) => {
      const appBtn = e.target.closest("[data-ftv-app]");
      if (appBtn) {
        const app = appBtn.getAttribute("data-ftv-app");
        await sendAction("/api/firetv/launch", { app }, `Launching ${app === "kayo" ? "Kayo Sports" : "SmartTube"}…`);
        return;
      }
      if (e.target.closest("#yt-search-btn")) {
        await runYouTubeSearch();
        return;
      }
      if (e.target.closest("#yt-search-clear")) {
        const inp = fsBody.querySelector("#yt-search-input");
        const out = fsBody.querySelector("#yt-search-results");
        if (inp) {
          inp.value = "";
          inp.focus();
        }
        if (out) out.innerHTML = "";
        return;
      }
      const ytChip = e.target.closest("[data-yt-chip]");
      if (ytChip) {
        const inp = fsBody.querySelector("#yt-search-input");
        if (inp) inp.value = ytChip.getAttribute("data-yt-chip") || "";
        await runYouTubeSearch();
        return;
      }
      const ytPlay = e.target.closest("[data-yt-play]");
      if (ytPlay) {
        const url = ytPlay.getAttribute("data-yt-play");
        const title = ytPlay.getAttribute("data-yt-title") || url;
        await playYouTubeUrl(url, title);
        return;
      }
      if (e.target.closest("#yt-pin-toggle")) {
        const panel = fsBody.querySelector("#yt-pin-panel");
        if (panel) {
          const open = panel.style.display === "none";
          panel.style.display = open ? "flex" : "none";
          if (open) fsBody.querySelector("#yt-pin-url")?.focus();
        }
        return;
      }
      if (e.target.closest("#yt-pin-save")) {
        await submitYtPinLink(false);
        return;
      }
      if (e.target.closest("#yt-pin-save-play")) {
        await submitYtPinLink(true);
        return;
      }
      const ytPin = e.target.closest("[data-yt-pin]");
      if (ytPin) {
        const url = ytPin.getAttribute("data-yt-pin");
        const title = ytPin.getAttribute("data-yt-title") || url;
        if (isYtPinned(url)) {
          const res = await apiPost("/api/firetv/youtube/config", { remove_pin_url: url });
          if (res?.ok) {
            renderYtConfig(res);
            showToast(`Unpinned: ${title}`);
          }
        } else {
          await pinYouTubeUrl(url, title, false);
        }
        return;
      }
      const ytDel = e.target.closest("[data-yt-del]");
      if (ytDel) {
        const url = ytDel.getAttribute("data-yt-del");
        const res = await apiPost("/api/firetv/youtube/config", { remove_pin_url: url });
        if (res?.ok) {
          renderYtConfig(res);
          showToast("Unpinned video");
        }
        return;
      }
      if (e.target.closest("#yt-recent-clear")) {
        const res = await apiPost("/api/firetv/youtube/config", { clear_recent: true });
        if (res?.ok) {
          renderYtConfig(res);
          showToast("Cleared recent videos");
        }
        return;
      }
      if (e.target.closest("[data-ftv-ambient]")) {
        await sendAction("/api/firetv/ambient", {}, "Launching 4K Ambient Visuals…");
        return;
      }
      if (e.target.closest("#ambient-picker-toggle")) {
        const panel = fsBody.querySelector("#ambient-picker-panel");
        if (panel) {
          const open = panel.style.display === "none";
          panel.style.display = open ? "flex" : "none";
          if (open) loadAmbientConfig();
        }
        return;
      }
      if (e.target.closest("#ambient-pin-toggle")) {
        const panel = fsBody.querySelector("#ambient-pin-panel");
        if (panel) {
          const open = panel.style.display === "none";
          panel.style.display = open ? "flex" : "none";
          if (open) fsBody.querySelector("#ambient-pin-url")?.focus();
        }
        return;
      }
      if (e.target.closest("#ambient-pin-save")) {
        await submitPinLink(false);
        return;
      }
      if (e.target.closest("#ambient-pin-save-play")) {
        await submitPinLink(true);
        return;
      }
      if (e.target.closest("#ambient-search-btn")) {
        await runAmbientSearch();
        return;
      }
      if (e.target.closest("#ambient-search-clear")) {
        const inp = fsBody.querySelector("#ambient-search-input");
        const out = fsBody.querySelector("#ambient-search-results");
        if (inp) {
          inp.value = "";
          inp.focus();
        }
        if (out) out.innerHTML = "";
        return;
      }
      const chip = e.target.closest("[data-ambient-chip]");
      if (chip) {
        const inp = fsBody.querySelector("#ambient-search-input");
        if (inp) inp.value = chip.getAttribute("data-ambient-chip") || "";
        await runAmbientSearch();
        return;
      }
      const playRes = e.target.closest("[data-ambient-play]");
      if (playRes) {
        const url = playRes.getAttribute("data-ambient-play");
        const title = playRes.getAttribute("data-ambient-title") || url;
        await saveAmbient(url, title, false, true, false);
        return;
      }
      const pinRes = e.target.closest("[data-ambient-pin]");
      if (pinRes) {
        const url = pinRes.getAttribute("data-ambient-pin");
        const title = pinRes.getAttribute("data-ambient-title") || url;
        if (isAmbientPinned(url)) {
          const res = await apiPost("/api/firetv/ambient/config", { remove_preset_url: url });
          if (res?.ok) {
            renderAmbientConfig(res);
            showToast(`Unpinned: ${title}`);
          }
        } else {
          await saveAmbient(url, title, true, false, true);
        }
        return;
      }
      const delPreset = e.target.closest("[data-ambient-del]");
      if (delPreset) {
        const url = delPreset.getAttribute("data-ambient-del");
        const res = await apiPost("/api/firetv/ambient/config", { remove_preset_url: url });
        if (res?.ok) {
          renderAmbientConfig(res);
          showToast("Unpinned visual");
        }
        return;
      }
      const keyBtn = e.target.closest("[data-ftv-key]");
      if (keyBtn) {
        const key = keyBtn.getAttribute("data-ftv-key");
        await sendAction("/api/firetv/key", { key });
        return;
      }
      if (e.target.closest("[data-tv-mute]")) {
        await sendAction("/api/bartv/mute", {}, "Toggled Bar TV Mute");
        return;
      }
      const tvKey = e.target.closest("[data-tv-key]");
      if (tvKey) {
        const key = tvKey.getAttribute("data-tv-key");
        await sendAction("/api/bartv/dtv/key", { key });
      }
    });
  }

  document.getElementById("btn-refresh-firetv")?.addEventListener("click", () => fetchStatus());
  document.getElementById("btn-refresh-firestick")?.addEventListener("click", () => fetchStatus());

  document.addEventListener("click", (e) => {
    if (e.target.closest('[data-modal-open="modal-firetv"], [data-modal-switch="modal-firetv"], [data-modal-switch="modal-firestick"]')) {
      fetchStatus();
    }
  });

  body.addEventListener("click", async (e) => {
    const tvIn = e.target.closest("[data-tv-input]");
    if (tvIn) {
      const mode = tvIn.getAttribute("data-tv-input");
      if (mode === "firestick") {
        switchModal("modal-firetv", "modal-firestick");
        sendAction("/api/firetv/wake", {}, "Waking Firestick…").catch(() => {});
        return;
      }
      const labels = {
        home: "Turning Bar TV On (Home Screen)…",
        dtv: "Switching Bar TV to DTV…",
      };
      await sendAction("/api/bartv/input", { mode }, labels[mode] || "Switching Bar TV…");
      if (mode === "dtv") {
        switchModal("modal-firetv", "modal-bartv-dtv");
        window.dispatchEvent(new CustomEvent("ha:open-dtv"));
      }
      return;
    }
    const tvPwr = e.target.closest("[data-tv-power]");
    if (tvPwr) {
      const on = tvPwr.getAttribute("data-tv-power") === "true";
      await sendAction("/api/bartv/power", { on, switch_firestick: on }, on ? "Turning Bar TV On…" : "Turning Bar TV Off…");
      return;
    }
    if (e.target.closest("[data-tv-source]")) {
      await sendAction("/api/bartv/source", {}, "Opened TV Source menu");
      return;
    }
    if (e.target.closest("[data-tv-mute]")) {
      await sendAction("/api/bartv/mute", {}, "Toggled Bar TV Mute");
      return;
    }
    const tvKey = e.target.closest("[data-tv-key]");
    if (tvKey) {
      const key = tvKey.getAttribute("data-tv-key");
      await sendAction("/api/bartv/dtv/key", { key });
    }
  });

  window.addEventListener("ha:bartv-updated", (ev) => {
    if (ev.detail) {
      tvState = { ...(tvState || {}), ...ev.detail };
      updateBadges();
    }
  });

  fetchStatus();
}
