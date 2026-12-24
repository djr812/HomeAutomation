import { apiGet, createEl, getCsrfToken, showToast } from "./api.js?v=1";

async function apiJson(method, path, body = undefined) {
  const headers = { Accept: "application/json" };
  const csrf = getCsrfToken();
  if (csrf) headers["X-CSRF-Token"] = csrf;
  const opts = { method, credentials: "same-origin", headers };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const resp = await fetch(path, opts);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok || data?.ok === false) {
    throw new Error(data?.error || data?.detail || `Request failed (${resp.status})`);
  }
  return data;
}

function hsvToCss(h, s1000, v1000) {
  const s = Math.max(0, Math.min(1, s1000 / 1000));
  const v = Math.max(0, Math.min(1, v1000 / 1000));
  const c = v * s;
  const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
  const m = v - c;
  let r = 0, g = 0, b = 0;
  if (h < 60) [r, g, b] = [c, x, 0];
  else if (h < 120) [r, g, b] = [x, c, 0];
  else if (h < 180) [r, g, b] = [0, c, x];
  else if (h < 240) [r, g, b] = [0, x, c];
  else if (h < 300) [r, g, b] = [x, 0, c];
  else [r, g, b] = [c, 0, x];
  return `rgb(${Math.round((r + m) * 255)}, ${Math.round((g + m) * 255)}, ${Math.round((b + m) * 255)})`;
}

export function mountSceneBuilder(dashboard) {
  const container = document.getElementById("scene-builder-body");
  if (!container) return;

  let editingSlug = null;
  let customScenes = [];
  let plugsList = [];
  let saving = false;

  container.innerHTML = "";

  // ── Saved Custom Scenes List ─────────────────────────────────────────────
  const listHead = createEl("div", { className: "sb-section-head" },
    createEl("h3", { className: "sb-section-title", text: "Saved Custom Scenes" }),
    createEl("button", { type: "button", className: "ha-btn ha-btn-ghost sb-new-btn", text: "+ New Scene" })
  );
  const newBtn = listHead.querySelector(".sb-new-btn");
  const listWrap = createEl("div", { className: "sb-list" });

  // ── Form ─────────────────────────────────────────────────────────────────
  const formTitle = createEl("h3", { className: "sb-section-title", text: "Create Custom Scene" });
  const form = createEl("form", { className: "sb-form" });

  const nameInput = createEl("input", {
    type: "text", className: "sb-input", placeholder: "e.g. Movie Night, Footy Warmup", maxlength: "60", required: "required",
  });
  const descInput = createEl("input", {
    type: "text", className: "sb-input", placeholder: "Optional short description", maxlength: "200",
  });
  const pinnedChk = createEl("input", { type: "checkbox" });
  const muteChk = createEl("input", { type: "checkbox" });

  // Bar lights controls
  const barModeSel = createEl("select", { className: "sb-select" },
    createEl("option", { value: "unchanged", text: "Leave Unchanged" }),
    createEl("option", { value: "off", text: "Turn Off" }),
    createEl("option", { value: "white", text: "White (Brightness & Temp)" }),
    createEl("option", { value: "colour", text: "RGB Colour" })
  );
  barModeSel.value = "unchanged";

  const barBriVal = createEl("span", { className: "muted small", text: "50%" });
  const barBri = createEl("input", { type: "range", min: "1", max: "100", value: "50", className: "pt-slider sb-range sb-range-bri" });
  const barTempVal = createEl("span", { className: "muted small", text: "30%" });
  const barTemp = createEl("input", { type: "range", min: "0", max: "100", value: "30", className: "pt-slider sb-range sb-range-temp" });
  const barWhiteBox = createEl("div", { className: "sb-subbox" },
    createEl("div", { className: "pt-slider-head" }, createEl("span", { text: "Brightness" }), barBriVal),
    barBri,
    createEl("div", { className: "pt-slider-head" }, createEl("span", { text: "Colour Temp (Warm → Cool)" }), barTempVal),
    barTemp
  );

  const barSwatch = createEl("span", { className: "sb-swatch" });
  const barHueVal = createEl("span", { className: "muted small", text: "220°" });
  const barHue = createEl("input", { type: "range", min: "0", max: "360", value: "220", className: "pt-slider sb-range sb-range-hue" });
  const barSatVal = createEl("span", { className: "muted small", text: "100%" });
  const barSat = createEl("input", { type: "range", min: "0", max: "100", value: "100", className: "pt-slider sb-range sb-range-sat" });
  const barValVal = createEl("span", { className: "muted small", text: "80%" });
  const barVal = createEl("input", { type: "range", min: "1", max: "100", value: "80", className: "pt-slider sb-range sb-range-val" });
  const barColourBox = createEl("div", { className: "sb-subbox", hidden: true },
    createEl("div", { className: "pt-slider-head" }, createEl("span", { text: "Hue" }), createEl("span", { className: "sb-swatch-row" }, barSwatch, barHueVal)),
    barHue,
    createEl("div", { className: "pt-slider-head" }, createEl("span", { text: "Saturation" }), barSatVal),
    barSat,
    createEl("div", { className: "pt-slider-head" }, createEl("span", { text: "Brightness" }), barValVal),
    barVal
  );

  // Pool table lights controls
  const ptModeSel = createEl("select", { className: "sb-select" },
    createEl("option", { value: "unchanged", text: "Leave Unchanged" }),
    createEl("option", { value: "off", text: "Turn Off" }),
    createEl("option", { value: "white", text: "White (Brightness & Temp)" })
  );
  const ptBriVal = createEl("span", { className: "muted small", text: "50%" });
  const ptBri = createEl("input", { type: "range", min: "1", max: "100", value: "50", className: "pt-slider sb-range sb-range-bri" });
  const ptTempVal = createEl("span", { className: "muted small", text: "30%" });
  const ptTemp = createEl("input", { type: "range", min: "0", max: "100", value: "30", className: "pt-slider sb-range sb-range-temp" });
  const ptWhiteBox = createEl("div", { className: "sb-subbox", hidden: true },
    createEl("div", { className: "pt-slider-head" }, createEl("span", { text: "Brightness" }), ptBriVal),
    ptBri,
    createEl("div", { className: "pt-slider-head" }, createEl("span", { text: "Colour Temp (Warm → Cool)" }), ptTempVal),
    ptTemp
  );

  // Audio (Spotify & Subwave Radio)
  const yamahaActionSel = createEl("select", { className: "sb-select" },
    createEl("option", { value: "", text: "Unchanged" }),
    createEl("option", { value: "play_subwave", text: "Play Subwave Radio" }),
    createEl("option", { value: "stop_subwave", text: "Stop Subwave Radio" }),
    createEl("option", { value: "play_spotify_liked", text: "Spotify — Liked Songs (Shuffle)" }),
    createEl("option", { value: "stop_spotify", text: "Stop Spotify & AVR Zone" })
  );
  const yamahaZoneSel = createEl("select", { className: "sb-select" },
    createEl("option", { value: "zone2", text: "Zone 2 (Bar)" }),
    createEl("option", { value: "main", text: "Main Zone (Media Room)" }),
    createEl("option", { value: "both", text: "Both Zones" })
  );
  const yamahaZoneBox = createEl("div", { className: "sb-subbox", hidden: "hidden" },
    createEl("div", { className: "sb-plug-row" },
      createEl("span", { className: "sb-plug-label", text: "Target AVR Zone" }),
      yamahaZoneSel
    )
  );

  // Bar TV & Firestick
  const bartvActionSel = createEl("select", { className: "sb-select" },
    createEl("option", { value: "", text: "Unchanged" }),
    createEl("option", { value: "home", text: "On (Kogan Home)" }),
    createEl("option", { value: "firestick", text: "Switch to Firestick" }),
    createEl("option", { value: "dtv", text: "Switch to DTV (Live TV)" }),
    createEl("option", { value: "kayo", text: "Firestick — Kayo Sports" }),
    createEl("option", { value: "ambient", text: "Firestick — 4K Ambient Visuals" }),
    createEl("option", { value: "mute", text: "Toggle TV Mute" }),
    createEl("option", { value: "off", text: "Bar TV Off" })
  );
  const bartvChannelSel = createEl("select", { className: "sb-select" },
    createEl("option", { value: "", text: "Last / Current Channel" })
  );
  const bartvChannelBox = createEl("div", { className: "sb-subbox", hidden: "hidden" },
    createEl("div", { className: "sb-plug-row" },
      createEl("span", { className: "sb-plug-label", text: "DTV Channel (optional)" }),
      bartvChannelSel
    )
  );
  let pendingDtvChannel = "";
  function setDtvChannelValue(ch) {
    const val = ch ? String(ch) : "";
    pendingDtvChannel = val;
    if (val && !Array.from(bartvChannelSel.options).some((o) => o.value === val)) {
      bartvChannelSel.append(createEl("option", { value: val, text: `Ch ${val}` }));
    }
    bartvChannelSel.value = val;
  }
  apiGet("/api/bartv/dtv/guide").then((res) => {
    const channels = Array.isArray(res?.channels) ? res.channels : [];
    if (!channels.length) return;
    const currentVal = pendingDtvChannel || bartvChannelSel.value;
    bartvChannelSel.innerHTML = "";
    bartvChannelSel.append(createEl("option", { value: "", text: "Last / Current Channel" }));
    for (const c of channels) {
      const num = String(c.lcn ?? c.channel ?? "").trim();
      const name = String(c.name ?? "").trim();
      if (!num) continue;
      bartvChannelSel.append(createEl("option", { value: num, text: name ? `${num} — ${name}` : `Ch ${num}` }));
    }
    setDtvChannelValue(currentVal);
  }).catch(() => {});

  // Plugs grid
  const plugsWrap = createEl("div", { className: "sb-plugs-grid" });
  const plugSelects = new Map();

  // Actions
  const previewBtn = createEl("button", { type: "button", className: "ha-btn ha-btn-ghost", text: "Live Preview" });
  const clearPreviewBtn = createEl("button", { type: "button", className: "ha-btn ha-btn-ghost sb-del-btn", text: "Clear", hidden: true });
  const saveBtn = createEl("button", { type: "submit", className: "ha-btn ha-btn-primary", text: "Save Scene" });
  const cancelEditBtn = createEl("button", { type: "button", className: "ha-btn ha-btn-ghost", text: "Cancel Edit", hidden: true });

  form.append(
    createEl("div", { className: "sb-field" }, createEl("label", { text: "Scene Name" }), nameInput),
    createEl("div", { className: "sb-field" }, createEl("label", { text: "Description (optional)" }), descInput),
    createEl("div", { className: "sb-checks" },
      createEl("label", { className: "sb-check" }, pinnedChk, createEl("span", { text: "Pin to Home Screen" })),
      createEl("label", { className: "sb-check" }, muteChk, createEl("span", { text: "Mute Lightning Chaser" }))
    ),
    createEl("div", { className: "sb-group" },
      createEl("div", { className: "sb-group-head" }, createEl("strong", { text: "Bar Downlights (1–7)" }), barModeSel),
      barWhiteBox,
      barColourBox
    ),
    createEl("div", { className: "sb-group" },
      createEl("div", { className: "sb-group-head" }, createEl("strong", { text: "Pool Table Lights (1–3)" }), ptModeSel),
      ptWhiteBox
    ),
    createEl("div", { className: "sb-group" },
      createEl("div", { className: "sb-group-head" }, createEl("strong", { text: "Audio (Spotify & Subwave)" }), yamahaActionSel),
      yamahaZoneBox
    ),
    createEl("div", { className: "sb-group" },
      createEl("div", { className: "sb-group-head" }, createEl("strong", { text: "Bar TV & Firestick" }), bartvActionSel),
      bartvChannelBox
    ),
    createEl("div", { className: "sb-group" },
      createEl("strong", { text: "Smart Plugs & Relays" }),
      plugsWrap
    ),
    createEl("div", { className: "sb-actions" }, saveBtn, previewBtn, clearPreviewBtn, cancelEditBtn)
  );

  container.append(listHead, listWrap, createEl("hr", { className: "sb-divider" }), formTitle, form);

  function syncSlidersUI() {
    barWhiteBox.hidden = barModeSel.value !== "white";
    barColourBox.hidden = barModeSel.value !== "colour";
    ptWhiteBox.hidden = ptModeSel.value !== "white";
    bartvChannelBox.hidden = bartvActionSel.value !== "dtv";
    yamahaZoneBox.hidden = !yamahaActionSel.value;

    barBriVal.textContent = `${barBri.value}%`;
    barTempVal.textContent = `${barTemp.value}%`;
    barHueVal.textContent = `${barHue.value}°`;
    barSatVal.textContent = `${barSat.value}%`;
    barValVal.textContent = `${barVal.value}%`;
    const h = Number(barHue.value);
    const s = Number(barSat.value);
    const v = Number(barVal.value);
    barSwatch.style.background = hsvToCss(h, s * 10, v * 10);
    barSat.style.background = `linear-gradient(to right, #f8fafc, ${hsvToCss(h, 1000, 1000)})`;
    barVal.style.background = `linear-gradient(to right, #0f172a, ${hsvToCss(h, s * 10, 1000)})`;

    ptBriVal.textContent = `${ptBri.value}%`;
    ptTempVal.textContent = `${ptTemp.value}%`;
  }

  for (const el of [barModeSel, ptModeSel, barBri, barTemp, barHue, barSat, barVal, ptBri, ptTemp]) {
    el.addEventListener("input", syncSlidersUI);
    el.addEventListener("change", syncSlidersUI);
  }

  function renderPlugsSelectors(selectedOn = [], selectedOff = []) {
    const onSet = new Set(selectedOn);
    const offSet = new Set(selectedOff);
    plugsWrap.innerHTML = "";
    plugSelects.clear();

    if (!plugsList.length) {
      plugsWrap.append(createEl("p", { className: "muted small", text: "No active plugs loaded yet." }));
      return;
    }

    for (const p of plugsList) {
      const sel = createEl("select", { className: "sb-select sb-plug-select" },
        createEl("option", { value: "unchanged", text: "—" }),
        createEl("option", { value: "on", text: "On" }),
        createEl("option", { value: "off", text: "Off" })
      );
      if (onSet.has(p.slug)) sel.value = "on";
      else if (offSet.has(p.slug)) sel.value = "off";

      plugSelects.set(p.slug, sel);
      plugsWrap.append(
        createEl("div", { className: "sb-plug-row" },
          createEl("span", { className: "sb-plug-label", text: p.label || p.name || p.slug }),
          sel
        )
      );
    }
  }

  function resetForm() {
    editingSlug = null;
    formTitle.textContent = "Create Custom Scene";
    saveBtn.textContent = "Save Scene";
    cancelEditBtn.hidden = true;
    clearPreviewBtn.hidden = true;
    nameInput.value = "";
    descInput.value = "";
    pinnedChk.checked = true;
    muteChk.checked = false;
    barModeSel.value = "white";
    barBri.value = "50";
    barTemp.value = "30";
    barHue.value = "220";
    barSat.value = "100";
    barVal.value = "80";
    ptModeSel.value = "unchanged";
    ptBri.value = "50";
    ptTemp.value = "30";
    yamahaActionSel.value = "";
    yamahaZoneSel.value = "zone2";
    bartvActionSel.value = "";
    setDtvChannelValue("");
    renderPlugsSelectors([], []);
    syncSlidersUI();
  }

  function loadIntoForm(cfg) {
    editingSlug = cfg.slug;
    formTitle.textContent = `Edit Scene: ${cfg.label}`;
    saveBtn.textContent = "Update Scene";
    cancelEditBtn.hidden = false;
    nameInput.value = cfg.label || "";
    descInput.value = cfg.description || "";
    pinnedChk.checked = Boolean(cfg.pinned);
    muteChk.checked = Boolean(cfg.mutes_lightning);
    barModeSel.value = cfg.bar_mode || "unchanged";
    barBri.value = String(Math.max(1, Math.min(100, Math.round((cfg.brightness ?? 500) / 10))));
    barTemp.value = String(Math.max(0, Math.min(100, Math.round((cfg.colour_temp ?? 300) / 10))));
    barHue.value = String(cfg.bar_hue ?? 220);
    barSat.value = String(Math.max(0, Math.min(100, Math.round((cfg.bar_sat ?? 1000) / 10))));
    barVal.value = String(Math.max(1, Math.min(100, Math.round((cfg.bar_val ?? 800) / 10))));
    ptModeSel.value = cfg.pool_table_mode || "unchanged";
    ptBri.value = String(Math.max(1, Math.min(100, Math.round((cfg.pool_table_brightness ?? 500) / 10))));
    ptTemp.value = String(Math.max(0, Math.min(100, Math.round((cfg.pool_table_temp ?? 300) / 10))));
    yamahaActionSel.value = cfg.yamaha_action || "";
    yamahaZoneSel.value = cfg.yamaha_zone || "zone2";
    bartvActionSel.value = cfg.bartv_action || "";
    setDtvChannelValue(cfg.bartv_channel || "");
    renderPlugsSelectors(cfg.plugs_on || [], cfg.plugs_off || []);
    syncSlidersUI();
    formTitle.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  function renderCustomList() {
    listWrap.innerHTML = "";
    if (!customScenes.length) {
      listWrap.append(createEl("p", { className: "muted small", text: "No custom scenes yet. Create one below!" }));
      return;
    }
    for (const s of customScenes) {
      const cfg = s.config || s;
      const editBtn = createEl("button", { type: "button", className: "ha-btn ha-btn-ghost", text: "Edit" });
      editBtn.addEventListener("click", () => loadIntoForm(cfg));

      const delBtn = createEl("button", { type: "button", className: "ha-btn ha-btn-ghost sb-del-btn", text: "Delete" });
      delBtn.addEventListener("click", async () => {
        if (!window.confirm(`Delete custom scene "${s.label}"?`)) return;
        try {
          const res = await apiJson("DELETE", `/api/scenes/custom/${encodeURIComponent(s.slug)}`);
          if (res?.scenes) onScenesUpdate(res.scenes);
          showToast(`Deleted "${s.label}".`, "ok");
          if (editingSlug === s.slug) resetForm();
        } catch (err) {
          showToast(err.message || "Failed to delete scene.", "error");
        }
      });

      listWrap.append(
        createEl("div", { className: "sb-list-row" },
          createEl("div", { className: "sb-list-info" },
            createEl("strong", { text: s.label }),
            s.pinned ? createEl("span", { className: "ha-pill ha-pill-accent", text: "Pinned" }) : createEl("span", { className: "ha-pill ha-pill-muted", text: "Library" })
          ),
          createEl("div", { className: "sb-list-btns" }, editBtn, delBtn)
        )
      );
    }
  }

  newBtn.addEventListener("click", resetForm);
  cancelEditBtn.addEventListener("click", resetForm);

  function buildPayload(labelOverride = null) {
    const plugs_on = [];
    const plugs_off = [];
    for (const [slug, sel] of plugSelects.entries()) {
      if (sel.value === "on") plugs_on.push(slug);
      else if (sel.value === "off") plugs_off.push(slug);
    }
    return {
      label: labelOverride !== null ? labelOverride : nameInput.value.trim(),
      description: descInput.value.trim(),
      pinned: pinnedChk.checked,
      mutes_lightning: muteChk.checked,
      bar_mode: barModeSel.value,
      brightness: Number(barBri.value) * 10,
      colour_temp: Number(barTemp.value) * 10,
      bar_hue: Number(barHue.value),
      bar_sat: Number(barSat.value) * 10,
      bar_val: Number(barVal.value) * 10,
      pool_table_mode: ptModeSel.value,
      pool_table_brightness: Number(ptBri.value) * 10,
      pool_table_temp: Number(ptTemp.value) * 10,
      plugs_on,
      plugs_off,
      yamaha_action: yamahaActionSel.value || null,
      yamaha_zone: yamahaZoneSel.value || "zone2",
      bartv_action: bartvActionSel.value || null,
      bartv_channel: bartvActionSel.value === "dtv" ? (bartvChannelSel.value || null) : null,
    };
  }

  previewBtn.addEventListener("click", async () => {
    previewBtn.disabled = true;
    const origText = previewBtn.textContent;
    previewBtn.textContent = "Previewing…";
    try {
      const res = await apiJson("POST", "/api/scenes/custom/preview", buildPayload(nameInput.value.trim() || "Preview"));
      const hasErr = res?.errors && Object.keys(res.errors).length > 0;
      clearPreviewBtn.hidden = false;
      showToast(hasErr ? "Preview applied with some device errors." : "Live preview applied.", hasErr ? "warn" : "ok");
    } catch (err) {
      showToast(err.message || "Preview failed.", "error");
    } finally {
      previewBtn.textContent = origText;
      previewBtn.disabled = false;
    }
  });


  clearPreviewBtn.addEventListener("click", async () => {
    clearPreviewBtn.disabled = true;
    const origText = clearPreviewBtn.textContent;
    clearPreviewBtn.textContent = "Clearing…";
    try {
      await apiJson("POST", "/api/scenes/all_off", { include_aircon: false });
      clearPreviewBtn.hidden = true;
      showToast("Preview cleared (All Off).", "ok");
    } catch (err) {
      showToast(err.message || "Failed to clear preview.", "error");
    } finally {
      clearPreviewBtn.textContent = origText;
      clearPreviewBtn.disabled = false;
    }
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (saving) return;
    const label = nameInput.value.trim();
    if (!label) {
      showToast("Please enter a scene name.", "error");
      return;
    }
    const payload = buildPayload(label);

    saving = true;
    saveBtn.disabled = true;
    try {
      let res;
      if (editingSlug) {
        res = await apiJson("PUT", `/api/scenes/custom/${encodeURIComponent(editingSlug)}`, payload);
        showToast(`Updated "${label}".`, "ok");
      } else {
        res = await apiJson("POST", "/api/scenes/custom", payload);
        showToast(`Created "${label}".`, "ok");
      }
      if (res?.scenes) onScenesUpdate(res.scenes);
      resetForm();
    } catch (err) {
      showToast(err.message || "Failed to save scene.", "error");
    } finally {
      saving = false;
      saveBtn.disabled = false;
    }
  });

  function onScenesUpdate(slice) {
    if (!slice || !Array.isArray(slice.scenes)) return;
    customScenes = slice.scenes.filter((s) => s.custom);
    renderCustomList();
  }

  function onPlugsUpdate(slice) {
    const items = Array.isArray(slice?.plugs) ? slice.plugs : [];
    const active = items.filter((p) => p.enabled !== false && !p.spare);
    const prevCount = plugsList.length;
    plugsList = active;
    if (prevCount === 0 && active.length > 0 && !editingSlug) {
      renderPlugsSelectors([], []);
    }
  }

  const subscribeFn = dashboard?.subscribe || dashboard?.onDomain || dashboard?.on;
  if (typeof subscribeFn === "function") {
    subscribeFn.call(dashboard, "scenes", onScenesUpdate);
    subscribeFn.call(dashboard, "plugs", onPlugsUpdate);
  }

  function fetchLatestScenes() {
    apiGet("/api/scenes").then((r) => { if (r?.scenes) onScenesUpdate(r.scenes); }).catch(() => {});
  }

  document.addEventListener("click", (e) => {
    if (e.target.closest('[data-modal-open="modal-scene-builder"]')) {
      fetchLatestScenes();
    }
  });

  const st = dashboard?.getState?.();
  if (st?.scenes) onScenesUpdate(st.scenes);
  else fetchLatestScenes();

  if (st?.plugs) onPlugsUpdate(st.plugs);
  else {
    apiGet("/api/plugs").then((r) => { if (r?.plugs) onPlugsUpdate(r.plugs); }).catch(() => {});
  }

  bartvActionSel.addEventListener("change", syncSlidersUI);
  yamahaActionSel.addEventListener("change", syncSlidersUI);
  resetForm();
}
