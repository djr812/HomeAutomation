// Reusable 10-band LED Spectrum Analyser driven by BeatBox FFT (60 FPS interpolated)
import { apiGet, apiPost, showToast } from "/static/js/api.js";

export const SPEC_THEMES = {
  classic: { low: "#22c55e", mid: "#facc15", high: "#ef4444", peak: "#ef4444", bg: "rgba(15,23,42,0.75)" },
  neon:    { low: "#06b6d4", mid: "#a855f7", high: "#ec4899", peak: "#ef4444", bg: "rgba(15,23,42,0.75)" },
  spotify: { low: "#1db954", mid: "#4ade80", high: "#bbf7d0", peak: "#ef4444", bg: "rgba(15,23,42,0.75)" },
  ocean:   { low: "#2563eb", mid: "#38bdf8", high: "#67e8f9", peak: "#ef4444", bg: "rgba(15,23,42,0.75)" },
};

export class BeatboxSpectrum {
  constructor(canvas, opts = {}) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.theme = opts.theme || "classic";
    this.showLabels = opts.showLabels !== false;
    this.segments = opts.segments || 16;
    this.pollMs = opts.pollMs || 33; // ~30 Hz data fetch
    this.autoPoll = opts.autoPoll !== false;

    this.bands = new Array(10).fill(0);
    this.peaks = new Array(10).fill(0);
    this.targetBands = new Array(10).fill(0);
    this.targetPeaks = new Array(10).fill(0);
    this.labels = ["32", "64", "125", "250", "500", "1k", "2k", "4k", "8k", "16k"];
    this.running = false;

    this._timer = null;
    this._raf = null;
    this._inFlight = false;
    this._onData = opts.onData || null;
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
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const rect = this.canvas.getBoundingClientRect();
    if (rect.width > 0 && rect.height > 0) {
      this.canvas.width = Math.round(rect.width * dpr);
      this.canvas.height = Math.round(rect.height * dpr);
      this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      this.draw();
    }
  }

  start() {
    if (!this._raf) {
      const tick = () => {
        this._stepFrame();
        this.draw();
        this._raf = requestAnimationFrame(tick);
      };
      this._raf = requestAnimationFrame(tick);
    }
    if (this.autoPoll && !this._timer) {
      this._poll();
      this._timer = setInterval(() => this._poll(), this.pollMs);
    }
  }

  stop() {
    if (this._timer) {
      clearInterval(this._timer);
      this._timer = null;
    }
    if (this._raf) {
      cancelAnimationFrame(this._raf);
      this._raf = null;
    }
  }

  _stepFrame() {
    for (let i = 0; i < 10; i++) {
      const tb = this.running ? (this.targetBands[i] || 0) : 0;
      const tp = this.running ? (this.targetPeaks[i] || 0) : 0;
      // Snappy rise (65%), fluid fall (32%) at 60 FPS
      const bRate = tb > this.bands[i] ? 0.65 : 0.32;
      const pRate = tp > this.peaks[i] ? 0.75 : 0.28;
      this.bands[i] += (tb - this.bands[i]) * bRate;
      this.peaks[i] += (tp - this.peaks[i]) * pRate;
      if (this.bands[i] < 0.002) this.bands[i] = 0;
      if (this.peaks[i] < 0.002) this.peaks[i] = 0;
    }
  }

  async _poll() {
    if (this._inFlight || document.hidden) return;
    this._inFlight = true;
    const t0 = performance.now();
    try {
      const res = await apiGet("/api/beatbox/spectrum");
      if (res && res.ok && res.spectrum) {
        const s = res.spectrum;
        this.setTargets(s.running, s.bands, s.peaks);
        if (Array.isArray(s.labels) && s.labels.length === 10) this.labels = s.labels;
        if (this._onData) this._onData(s, Math.round(performance.now() - t0));
      }
    } catch (_) {
      // ignore transient network blips
    } finally {
      this._inFlight = false;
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
    autoPoll: false, // mirrored from mainSpec, still animates at 60 FPS
  });
  miniSpec.start();

  const mainSpec = new BeatboxSpectrum(mainCanvas, {
    theme: "classic",
    showLabels: true,
    segments: 18,
    pollMs: 33,
    onData: (s, ms) => {
      statusEl.textContent = s.running
        ? (s.monitor_only ? "Mic Monitor (Lights Off)" : "Live (Lights Active)")
        : "Stopped";
      statusEl.className = "spec-pill " + (s.running ? (s.monitor_only ? "is-mon" : "is-live") : "is-off");
      latencyEl.textContent = `${ms} ms`;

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


// === Music Modal Live Spectrum Manager ===
// Upgrades any visible .jb-spec in open Music Modals to live 60 FPS BeatBox audio
// (green bars + red peak cap), falls back to fake CSS bars when BeatBox is stopped,
// and stops polling immediately when no Music Modal is open.
export function mountModalSpectrum() {
  if (window.__haModalSpecMounted) return;
  window.__haModalSpecMounted = true;

  let timer = null;
  let raf = null;
  let inFlight = false;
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
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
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

  async function pollOnce() {
    if (inFlight || document.hidden) return;
    const specs = getVisibleSpecs();
    if (!specs.length) {
      stopLoop();
      return;
    }
    inFlight = true;
    try {
      const res = await apiGet("/api/beatbox/spectrum");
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
    } finally {
      inFlight = false;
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
    if (!timer) {
      pollOnce();
      timer = setInterval(pollOnce, 33);
    }
    if (!raf) {
      raf = requestAnimationFrame(stepAndDraw);
    }
  }

  function stopLoop() {
    if (timer) { clearInterval(timer); timer = null; }
    if (raf) { cancelAnimationFrame(raf); raf = null; }
  }

  function checkActive() {
    if (!document.hidden && getVisibleSpecs().length > 0) {
      startLoop();
    } else {
      stopLoop();
    }
  }

  // Tap any Music Modal spectrum bar to open /spectrum
  document.addEventListener("click", (e) => {
    const spec = e.target.closest(".jb-spec");
    if (spec) {
      e.preventDefault();
      e.stopPropagation();
      window.location.href = "/spectrum";
    }
  });

  // Watch modal open/close transitions and tab visibility
  const mo = new MutationObserver(() => checkActive());
  document.querySelectorAll(".ha-modal").forEach((m) => {
    mo.observe(m, { attributes: true, attributeFilter: ["hidden"] });
  });
  document.addEventListener("visibilitychange", checkActive);
  checkActive();
}
