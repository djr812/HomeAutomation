const IS_LOW_POWER_TABLET = /Android|Fully Kiosk|Silk/i.test(navigator.userAgent || "");
const SPEC_POLL_MS = IS_LOW_POWER_TABLET ? 100 : 40;
const SPEC_MAX_DPR = IS_LOW_POWER_TABLET ? 1 : 2;
const SPEC_RECONNECT_MS = 2000;

// Reusable 10-band LED Spectrum Analyser driven by BeatBox FFT (60 FPS interpolated over WebSocket)
import { apiPost, showToast } from "/static/js/api.js";

export const SPEC_THEMES = {
  classic: { low: "#22c55e", mid: "#facc15", high: "#ef4444", peak: "#ef4444", bg: "rgba(15,23,42,0.75)" },
  neon:    { low: "#06b6d4", mid: "#a855f7", high: "#ec4899", peak: "#ef4444", bg: "rgba(15,23,42,0.75)" },
  spotify: { low: "#1db954", mid: "#4ade80", high: "#bbf7d0", peak: "#ef4444", bg: "rgba(15,23,42,0.75)" },
  ocean:   { low: "#2563eb", mid: "#38bdf8", high: "#67e8f9", peak: "#ef4444", bg: "rgba(15,23,42,0.75)" },
};

function buildSpectrumWsUrl(intervalMs) {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${location.host}/ws/spectrum?interval=${Math.round(intervalMs)}`;
}

export class BeatboxSpectrum {
  constructor(canvas, opts = {}) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.theme = opts.theme || "classic";
    this.showLabels = opts.showLabels !== false;
    this.segments = opts.segments || 16;
    this.pollMs = opts.pollMs || SPEC_POLL_MS;
    this.autoPoll = opts.autoPoll !== false;

    this.bands = new Array(10).fill(0);
    this.peaks = new Array(10).fill(0);
    this.targetBands = new Array(10).fill(0);
    this.targetPeaks = new Array(10).fill(0);
    this.labels = ["32", "64", "125", "250", "500", "1k", "2k", "4k", "8k", "16k"];
    this.running = false;

    this._ws = null;
    this._reconnectTimer = null;
    this._active = false;
    this._lastFrameAt = 0;
    this._raf = null;
    this._onData = opts.onData || null;
    this._onVisChange = () => {
      if (!this._active || !this.autoPoll) return;
      if (document.hidden) this._closeWs();
      else this._connectWs();
    };
    document.addEventListener("visibilitychange", this._onVisChange);

    this._resizeObserver = new ResizeObserver(() => this.resize());
    this._resizeObserver.observe(canvas);
    this.resize();
    this.draw();
  }

  setTheme(name) {
    if (SPEC_THEMES[name]) {
      this.theme = name;
      this.draw();
    }
  }

  setTargets(running, bands, peaks) {
    this.running = !!running;
    if (Array.isArray(bands) && bands.length === 10) this.targetBands = bands;
    if (Array.isArray(peaks) && peaks.length === 10) this.targetPeaks = peaks;
  }

  resize() {
    const dpr = Math.min(window.devicePixelRatio || 1, SPEC_MAX_DPR);
    const rect = this.canvas.getBoundingClientRect();
    if (rect.width > 0 && rect.height > 0) {
      this.canvas.width = Math.round(rect.width * dpr);
      this.canvas.height = Math.round(rect.height * dpr);
      this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      this.draw();
    }
  }

  start() {
    this._active = true;
    if (!this._raf) {
      const tick = () => {
        this._stepFrame();
        this.draw();
        this._raf = requestAnimationFrame(tick);
      };
      this._raf = requestAnimationFrame(tick);
    }
    if (this.autoPoll && !document.hidden) {
      this._connectWs();
    }
  }

  stop() {
    this._active = false;
    this._closeWs();
    if (this._raf) {
      cancelAnimationFrame(this._raf);
      this._raf = null;
    }
  }

  _connectWs() {
    if (this._ws || !this._active || document.hidden) return;
    clearTimeout(this._reconnectTimer);
    this._reconnectTimer = null;

    const ws = new WebSocket(buildSpectrumWsUrl(this.pollMs));
    this._ws = ws;
    this._lastFrameAt = performance.now();

    ws.onmessage = (ev) => {
      try {
        const res = JSON.parse(ev.data);
        if (res && res.ok && res.spectrum) {
          const now = performance.now();
          const dt = Math.round(now - this._lastFrameAt);
          this._lastFrameAt = now;
          const s = res.spectrum;
          this.setTargets(s.running, s.bands, s.peaks);
          if (Array.isArray(s.labels) && s.labels.length === 10) this.labels = s.labels;
          if (this._onData) this._onData(s, dt);
        }
      } catch (_) {}
    };

    ws.onclose = () => {
      if (this._ws === ws) this._ws = null;
      if (this._active && !document.hidden) {
        this._reconnectTimer = setTimeout(() => this._connectWs(), SPEC_RECONNECT_MS);
      }
    };

    ws.onerror = () => {
      try { ws.close(); } catch (_) {}
    };
  }

  _closeWs() {
    clearTimeout(this._reconnectTimer);
    this._reconnectTimer = null;
    if (this._ws) {
      const ws = this._ws;
      this._ws = null;
      ws.onclose = null;
      try { ws.close(); } catch (_) {}
    }
  }

  _stepFrame() {
    for (let i = 0; i < 10; i++) {
      const tb = this.running ? (this.targetBands[i] || 0) : 0;
      const tp = this.running ? (this.targetPeaks[i] || 0) : 0;
      const bRate = tb > this.bands[i] ? 0.65 : 0.32;
      const pRate = tp > this.peaks[i] ? 0.75 : 0.28;
      this.bands[i] += (tb - this.bands[i]) * bRate;
      this.peaks[i] += (tp - this.peaks[i]) * pRate;
      if (this.bands[i] < 0.002) this.bands[i] = 0;
      if (this.peaks[i] < 0.002) this.peaks[i] = 0;
    }
  }

  draw() {
    const ctx = this.ctx;
    const w = this.canvas.clientWidth;
    const h = this.canvas.clientHeight;
    if (!w || !h) return;

    const pal = SPEC_THEMES[this.theme] || SPEC_THEMES.classic;
    ctx.clearRect(0, 0, w, h);

    const labelH = this.showLabels ? 22 : 0;
    const padX = this.showLabels ? 10 : 2;
    const padTop = this.showLabels ? 10 : 2;
    const plotW = w - padX * 2;
    const plotH = h - padTop - labelH;
    const n = 10;
    const gap = Math.max(2, Math.round(plotW * 0.018));
    const barW = (plotW - gap * (n - 1)) / n;
    const segs = this.segments;
    const segGap = segs > 10 ? 2 : 1.5;
    const segH = (plotH - segGap * (segs - 1)) / segs;

    for (let i = 0; i < n; i++) {
      const x = padX + i * (barW + gap);
      const val = this.bands[i] || 0;
      const pk = this.peaks[i] || 0;
      const lit = Math.round(val * segs);
      const peakSeg = pk > 0.02 ? Math.min(segs - 1, Math.floor(pk * segs)) : -1;

      for (let s = 0; s < segs; s++) {
        const y = padTop + plotH - (s + 1) * segH - s * segGap;
        const frac = s / segs;
        const color = frac >= 0.8 ? pal.high : (frac >= 0.55 ? pal.mid : pal.low);

        if (s < lit) {
          ctx.fillStyle = color;
          ctx.globalAlpha = 0.95;
        } else if (s === peakSeg) {
          ctx.fillStyle = pal.peak;
          ctx.globalAlpha = 0.95;
        } else {
          ctx.fillStyle = color;
          ctx.globalAlpha = 0.12;
        }
        ctx.fillRect(x, y, barW, Math.max(1, segH));
      }

      if (this.showLabels) {
        ctx.globalAlpha = 0.78;
        ctx.fillStyle = "#cbd5e1";
        ctx.font = "600 11px system-ui, -apple-system, sans-serif";
        ctx.textAlign = "center";
        ctx.fillText(this.labels[i] || "", x + barW / 2, h - 6);
      }
    }
    ctx.globalAlpha = 1.0;
  }
}

// Standalone /spectrum page bootstrap
if (document.getElementById("spec-main-canvas")) {
  const mainCanvas = document.getElementById("spec-main-canvas");
  const miniCanvas = document.getElementById("spec-mini-canvas");
  const statusEl = document.getElementById("spec-status");
  const latencyEl = document.getElementById("spec-latency");
  const gainInput = document.getElementById("spec-gain");
  const gainVal = document.getElementById("spec-gain-val");
  const floorInput = document.getElementById("spec-floor");
  const floorVal = document.getElementById("spec-floor-val");
  const tiltInput = document.getElementById("spec-tilt");
  const tiltVal = document.getElementById("spec-tilt-val");

  let syncedSliders = false;
  const miniSpec = new BeatboxSpectrum(miniCanvas, {
    theme: "spotify",
    showLabels: false,
    segments: 10,
    autoPoll: false,
  });
  miniSpec.start();

  const mainSpec = new BeatboxSpectrum(mainCanvas, {
    theme: "classic",
    showLabels: true,
    segments: 18,
    pollMs: SPEC_POLL_MS,
    onData: (s, ms) => {
      statusEl.textContent = s.running
        ? (s.monitor_only ? "Mic Monitor (Lights Off)" : "Live (Lights Active)")
        : "Stopped";
      statusEl.className = "spec-pill " + (s.running ? (s.monitor_only ? "is-mon" : "is-live") : "is-off");
      latencyEl.textContent = `WS ${ms} ms`;

      if (!syncedSliders && typeof s.spec_gain === "number") {
        gainInput.value = s.spec_gain;
        gainVal.textContent = `${s.spec_gain.toFixed(1)}x`;
        floorInput.value = s.spec_floor_db;
        floorVal.textContent = `${Math.round(s.spec_floor_db)} dB`;
        if (tiltInput && typeof s.spec_tilt === "number") {
          tiltInput.value = s.spec_tilt;
          tiltVal.textContent = `${s.spec_tilt.toFixed(1)}x`;
        }
        syncedSliders = true;
      }

      miniSpec.setTargets(s.running, s.bands, s.peaks);
    },
  });
  mainSpec.start();

  document.getElementById("btn-spec-monitor").addEventListener("click", async () => {
    const res = await apiPost("/api/beatbox/start", { source: "mic", monitor_only: true });
    if (res && res.ok) showToast("BeatBox Mic Monitor started (lights off)", "ok");
    else showToast("Could not start BeatBox", "err");
  });

  document.getElementById("btn-spec-live").addEventListener("click", async () => {
    const res = await apiPost("/api/beatbox/start", { source: "mic", monitor_only: false });
    if (res && res.ok) showToast("BeatBox Live started (lights active)", "ok");
    else showToast("Could not start BeatBox", "err");
  });

  document.getElementById("btn-spec-stop").addEventListener("click", async () => {
    const res = await apiPost("/api/beatbox/stop", { settle: false });
    if (res && res.ok) showToast("BeatBox stopped", "ok");
  });

  document.querySelectorAll("[data-spec-theme]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-spec-theme]").forEach((b) => b.classList.remove("is-active"));
      btn.classList.add("is-active");
      const t = btn.dataset.specTheme;
      mainSpec.setTheme(t);
      miniSpec.setTheme(t);
    });
  });

  let cfgTimer = null;
  function pushTuning() {
    gainVal.textContent = `${parseFloat(gainInput.value).toFixed(1)}x`;
    floorVal.textContent = `${Math.round(parseFloat(floorInput.value))} dB`;
    if (tiltInput) tiltVal.textContent = `${parseFloat(tiltInput.value).toFixed(1)}x`;
    clearTimeout(cfgTimer);
    cfgTimer = setTimeout(() => {
      apiPost("/api/beatbox/config", {
        spec_gain: parseFloat(gainInput.value),
        spec_floor_db: parseFloat(floorInput.value),
        spec_tilt: tiltInput ? parseFloat(tiltInput.value) : 1.0,
      });
    }, 150);
  }
  gainInput.addEventListener("input", pushTuning);
  floorInput.addEventListener("input", pushTuning);
  if (tiltInput) tiltInput.addEventListener("input", pushTuning);
}

// === Music Modal Live Spectrum Manager (WebSocket) ===
export function mountModalSpectrum() {
  if (window.__haModalSpecMounted) return;
  window.__haModalSpecMounted = true;

  let ws = null;
  let reconnectTimer = null;
  let active = false;
  let raf = null;
  let running = false;
  let targetBands = new Array(10).fill(0);
  let targetPeaks = new Array(10).fill(0);
  const bands = new Array(10).fill(0);
  const peaks = new Array(10).fill(0);

  function getVisibleSpecs() {
    const out = [];
    document.querySelectorAll(".ha-modal:not([hidden]) .jb-spec").forEach((el) => {
      if (el.offsetParent !== null) out.push(el);
    });
    return out;
  }

  function ensureCanvas(el) {
    if (!el.dataset.specTapBound) {
      el.dataset.specTapBound = "1";
      el.title = "Tap to tune spectrum analyser";
    }
    let cv = el.querySelector("canvas.jb-spec-canvas");
    if (!cv) {
      cv = document.createElement("canvas");
      cv.className = "jb-spec-canvas";
      el.appendChild(cv);
    }
    const dpr = Math.min(window.devicePixelRatio || 1, SPEC_MAX_DPR);
    const w = 92;
    const h = 36;
    if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {
      cv.width = Math.round(w * dpr);
      cv.height = Math.round(h * dpr);
    }
    return { cv, dpr, w, h };
  }

  function drawMini(cv, dpr, w, h) {
    const ctx = cv.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    const pal = SPEC_THEMES.spotify;
    const n = 10;
    const gap = 2;
    const padX = 2;
    const padY = 2;
    const plotW = w - padX * 2;
    const plotH = h - padY * 2;
    const barW = (plotW - gap * (n - 1)) / n;
    const segs = 10;
    const segGap = 1.5;
    const segH = (plotH - segGap * (segs - 1)) / segs;

    for (let i = 0; i < n; i++) {
      const x = padX + i * (barW + gap);
      const val = bands[i] || 0;
      const pk = peaks[i] || 0;
      const lit = Math.round(val * segs);
      const peakSeg = pk > 0.02 ? Math.min(segs - 1, Math.floor(pk * segs)) : -1;

      for (let s = 0; s < segs; s++) {
        const y = padY + plotH - (s + 1) * segH - s * segGap;
        const frac = s / segs;
        const color = frac >= 0.8 ? pal.high : (frac >= 0.55 ? pal.mid : pal.low);
        if (s < lit) {
          ctx.fillStyle = color;
          ctx.globalAlpha = 0.95;
        } else if (s === peakSeg) {
          ctx.fillStyle = pal.peak;
          ctx.globalAlpha = 0.98;
        } else {
          ctx.fillStyle = color;
          ctx.globalAlpha = 0.14;
        }
        ctx.fillRect(x, y, barW, Math.max(1, segH));
      }
    }
    ctx.globalAlpha = 1.0;
  }

  function connectWs() {
    if (ws || !active || document.hidden) return;
    clearTimeout(reconnectTimer);
    reconnectTimer = null;

    const sock = new WebSocket(buildSpectrumWsUrl(SPEC_POLL_MS));
    ws = sock;

    sock.onmessage = (ev) => {
      try {
        const res = JSON.parse(ev.data);
        if (res && res.ok && res.spectrum) {
          running = !!res.spectrum.running;
          if (Array.isArray(res.spectrum.bands) && res.spectrum.bands.length === 10) {
            targetBands = res.spectrum.bands;
          }
          if (Array.isArray(res.spectrum.peaks) && res.spectrum.peaks.length === 10) {
            targetPeaks = res.spectrum.peaks;
          }
        } else {
          running = false;
        }
      } catch (_) {
        running = false;
      }
    };

    sock.onclose = () => {
      if (ws === sock) ws = null;
      running = false;
      if (active && !document.hidden) {
        reconnectTimer = setTimeout(connectWs, SPEC_RECONNECT_MS);
      }
    };

    sock.onerror = () => {
      try { sock.close(); } catch (_) {}
    };
  }

  function closeWs() {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
    if (ws) {
      const sock = ws;
      ws = null;
      sock.onclose = null;
      try { sock.close(); } catch (_) {}
    }
  }

  function stepAndDraw() {
    const specs = getVisibleSpecs();
    if (!specs.length || document.hidden) {
      stopLoop();
      return;
    }
    for (let i = 0; i < 10; i++) {
      const tb = running ? (targetBands[i] || 0) : 0;
      const tp = running ? (targetPeaks[i] || 0) : 0;
      bands[i] += (tb - bands[i]) * (tb > bands[i] ? 0.65 : 0.32);
      peaks[i] += (tp - peaks[i]) * (tp > peaks[i] ? 0.75 : 0.28);
      if (bands[i] < 0.002) bands[i] = 0;
      if (peaks[i] < 0.002) peaks[i] = 0;
    }
    for (const el of specs) {
      if (running) {
        el.classList.add("jb-spec-live");
        const { cv, dpr, w, h } = ensureCanvas(el);
        drawMini(cv, dpr, w, h);
      } else {
        el.classList.remove("jb-spec-live");
      }
    }
    raf = requestAnimationFrame(stepAndDraw);
  }

  function startLoop() {
    active = true;
    connectWs();
    if (!raf) raf = requestAnimationFrame(stepAndDraw);
  }

  function stopLoop() {
    active = false;
    closeWs();
    if (raf) { cancelAnimationFrame(raf); raf = null; }
  }

  function checkActive() {
    if (!document.hidden && getVisibleSpecs().length > 0) startLoop();
    else stopLoop();
  }

  document.addEventListener("click", (e) => {
    const spec = e.target.closest(".jb-spec");
    if (spec) {
      e.preventDefault();
      e.stopPropagation();
      window.location.href = "/spectrum";
    }
  });

  const mo = new MutationObserver(() => checkActive());
  document.querySelectorAll(".ha-modal").forEach((m) => {
    mo.observe(m, { attributes: true, attributeFilter: ["hidden"] });
  });
  document.addEventListener("visibilitychange", checkActive);
  checkActive();
}
