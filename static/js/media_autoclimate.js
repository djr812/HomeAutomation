// Media Room Auto-Climate UI (inside modal-fan-media) — zero background polling.
async function apiJson(url, method = "GET", body = null) {
  const opts = { method, headers: { "Content-Type": "application/json" } };
  if (body !== null) opts.body = JSON.stringify(body);
  const res = await fetch(url, opts);
  return res.json();
}

function renderMediaAutoClimate(panel, data) {
  if (!data || !data.ok) {
    panel.innerHTML = `<p class="muted small">Auto-Climate unavailable: ${data?.error || "error"}</p>`;
    return;
  }
  const cfg = data.config || {};
  const r = data.reading || {};
  const tempTxt = r.ok ? `${r.temp_c}°C` : "—";
  const humTxt = r.ok && r.humidity != null ? `${r.humidity}%` : "—";
  const flTxt = r.ok ? `${r.feels_like_c}°C` : "—";
  const ageTxt = r.ok ? `${r.age_minutes}m ago` : (r.error || "no data");

  const enabled = !!cfg.enabled;
  const coolEnabled = !!cfg.cool_enabled;
  const dryEnabled = !!cfg.dry_enabled;
  const ovMin = data.override_remaining_min || 0;

  panel.innerHTML = `
    <div style="margin-top: 0.75rem; padding-top: 0.9rem; border-top: 1px solid rgba(148,163,184,0.2);">
      <div style="display:flex; align-items:center; justify-content:space-between; gap:0.5rem; flex-wrap:wrap; margin-bottom:0.5rem;">
        <strong>Media Room Auto-Climate (A/C + Fans)</strong>
        <span class="ha-pill ${enabled ? "ha-pill-ok" : "ha-pill-muted"}">${enabled ? "Active · 07:00–23:00" : "Off"}</span>
      </div>
      <div class="small muted" style="margin-bottom:0.5rem;">
        Inside: <strong>${tempTxt}</strong> · Humidity: <strong>${humTxt}</strong> · Feels like: <strong>${flTxt}</strong> (${ageTxt})
      </div>
      <div class="small muted" style="margin-bottom:0.75rem;">
        Status: ${data.last_action || "Idle"}${ovMin > 0 ? ` · <strong>Paused ${ovMin}m</strong>` : ""}
      </div>
      <div style="display:flex; flex-wrap:wrap; gap:0.5rem;">
        <button type="button" class="ha-btn ${enabled ? "ha-btn-primary" : "ha-btn-ghost"}" data-mc-toggle="enabled">
          ${enabled ? "Auto-Climate: ON" : "Auto-Climate: OFF"}
        </button>
        <button type="button" class="ha-btn ${coolEnabled ? "ha-btn-primary" : "ha-btn-ghost"}" data-mc-toggle="cool_enabled">
          ${coolEnabled ? "Feels ≥30°C → Cool 23°C: ON" : "Feels ≥30°C → Cool 23°C: OFF"}
        </button>
        <button type="button" class="ha-btn ${dryEnabled ? "ha-btn-primary" : "ha-btn-ghost"}" data-mc-toggle="dry_enabled">
          ${dryEnabled ? "RH >70% (>24°C) → Dry: ON" : "RH >70% (>24°C) → Dry: OFF"}
        </button>
        <button type="button" class="ha-btn ha-btn-ghost" data-mc-action="check">Check Now</button>
        ${ovMin > 0 ? `<button type="button" class="ha-btn ha-btn-ghost" data-mc-action="clear">Resume Auto</button>` : ""}
      </div>
    </div>
  `;

  panel.querySelectorAll("[data-mc-toggle]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const key = btn.getAttribute("data-mc-toggle");
      btn.disabled = true;
      const updated = await apiJson("/api/media/autoclimate/config", "POST", { [key]: !cfg[key] });
      renderMediaAutoClimate(panel, updated);
    });
  });

  panel.querySelectorAll("[data-mc-action]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const act = btn.getAttribute("data-mc-action");
      btn.disabled = true;
      const url = act === "clear" ? "/api/media/autoclimate/clear-override" : "/api/media/autoclimate/check";
      const updated = await apiJson(url, "POST", {});
      renderMediaAutoClimate(panel, updated);
    });
  });
}

async function refreshMediaAutoClimate() {
  const panel = document.getElementById("media-autoclimate-panel");
  if (!panel) return;
  panel.innerHTML = `<p class="muted small" style="margin-top:0.5rem;">Loading indoor climate…</p>`;
  try {
    const data = await apiJson("/api/media/autoclimate");
    renderMediaAutoClimate(panel, data);
  } catch (err) {
    panel.innerHTML = `<p class="muted small">Failed to load Auto-Climate: ${err.message}</p>`;
  }
}

document.addEventListener("click", (e) => {
  if (e.target.closest('[data-modal-open="modal-fan-media"], [data-modal-switch="modal-fan-media"]')) {
    refreshMediaAutoClimate();
  }
});
