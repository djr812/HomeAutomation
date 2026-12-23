// Bar Area Auto-Fan UI (inside modal-fans) — zero background polling.
async function apiJson(url, method = "GET", body = null) {
  const opts = { method, headers: { "Content-Type": "application/json" } };
  if (body !== null) opts.body = JSON.stringify(body);
  const res = await fetch(url, opts);
  return res.json();
}

function renderAutoFan(panel, data) {
  if (!data || !data.ok) {
    panel.innerHTML = `<p class="muted small">Auto-Fan unavailable: ${data?.error || "error"}</p>`;
    return;
  }
  const cfg = data.config || {};
  const r = data.reading || {};
  const tempTxt = r.ok ? `${r.temp_c}°C` : "—";
  const humTxt = r.ok && r.humidity != null ? `${r.humidity}%` : "—";
  const flTxt = r.ok ? `${r.feels_like_c}°C` : "—";
  const ageTxt = r.ok ? `${r.age_minutes}m ago` : (r.error || "no data");

  const enabled = !!cfg.enabled;
  const pedEnabled = !!cfg.pedestal_enabled;
  const ovMin = data.override_remaining_min || 0;

  panel.innerHTML = `
    <div style="margin-top: 1rem; padding-top: 0.9rem; border-top: 1px solid rgba(148,163,184,0.2);">
      <div style="display:flex; align-items:center; justify-content:space-between; gap:0.5rem; flex-wrap:wrap; margin-bottom:0.5rem;">
        <strong>Bar Auto-Fan (Feels-Like)</strong>
        <span class="ha-pill ${enabled ? "ha-pill-ok" : "ha-pill-muted"}">${enabled ? "Active · 07:00–23:00" : "Off"}</span>
      </div>
      <div class="small muted" style="margin-bottom:0.65rem;">
        Bar: <strong>${tempTxt}</strong> · Humidity: <strong>${humTxt}</strong> · Feels like: <strong>${flTxt}</strong> (${ageTxt})
      </div>
      <div class="small muted" style="margin-bottom:0.75rem;">
        Status: ${data.last_action || "Idle"}${ovMin > 0 ? ` · <strong>Paused ${ovMin}m</strong>` : ""}
      </div>
      <div style="display:flex; flex-wrap:wrap; gap:0.5rem;">
        <button type="button" class="ha-btn ${enabled ? "ha-btn-primary" : "ha-btn-ghost"}" data-af-toggle="enabled">
          ${enabled ? "Auto-Fan: ON" : "Auto-Fan: OFF"}
        </button>
        <button type="button" class="ha-btn ${pedEnabled ? "ha-btn-primary" : "ha-btn-ghost"}" data-af-toggle="pedestal_enabled">
          ${pedEnabled ? "Pedestal ≥30°C: ON" : "Pedestal ≥30°C: OFF"}
        </button>
        <button type="button" class="ha-btn ha-btn-ghost" data-af-action="check">Check Now</button>
        ${ovMin > 0 ? `<button type="button" class="ha-btn ha-btn-ghost" data-af-action="clear">Resume Auto</button>` : ""}
      </div>
    </div>
  `;

  panel.querySelectorAll("[data-af-toggle]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const key = btn.getAttribute("data-af-toggle");
      btn.disabled = true;
      const updated = await apiJson("/api/fans/autofan/config", "POST", { [key]: !cfg[key] });
      renderAutoFan(panel, updated);
    });
  });

  panel.querySelectorAll("[data-af-action]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const act = btn.getAttribute("data-af-action");
      btn.disabled = true;
      const url = act === "clear" ? "/api/fans/autofan/clear-override" : "/api/fans/autofan/check";
      const updated = await apiJson(url, "POST", {});
      renderAutoFan(panel, updated);
    });
  });
}

async function refreshAutoFan() {
  const panel = document.getElementById("bar-autofan-panel");
  if (!panel) return;
  panel.innerHTML = `<p class="muted small" style="margin-top:0.75rem;">Loading bar climate…</p>`;
  try {
    const data = await apiJson("/api/fans/autofan");
    renderAutoFan(panel, data);
  } catch (err) {
    panel.innerHTML = `<p class="muted small">Failed to load Auto-Fan: ${err.message}</p>`;
  }
}

document.addEventListener("click", (e) => {
  if (e.target.closest('[data-modal-open="modal-fan-bar-overhead"], [data-modal-switch="modal-fan-bar-overhead"]')) {
    refreshAutoFan();
  }
});
