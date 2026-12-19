import { apiGet, apiPost, createEl, debounce, showToast } from "./api.js?v=1";

function pctToTuyaBri(pct) {
  const clamped = Math.max(1, Math.min(100, Math.round(Number(pct) || 1)));
  return Math.max(10, Math.min(1000, Math.round(clamped * 10)));
}

function pctToTuyaTemp(pct) {
  const clamped = Math.max(0, Math.min(100, Math.round(Number(pct) || 0)));
  return Math.max(0, Math.min(1000, Math.round(clamped * 10)));
}

function updateSummaryBadge(slice) {
  const badge = document.getElementById("pool-table-summary-badge");
  if (!badge || !slice) return;
  const total = Number(slice.total_count ?? (slice.bulbs || []).length ?? 0);
  const online = Number(slice.online_count ?? 0);
  const onCount = Number(slice.on_count ?? 0);

  badge.className = "ha-pill";
  if (total > 0 && online === 0) {
    badge.textContent = "Offline";
    badge.classList.add("ha-pill-warn");
    return;
  }
  if (onCount > 0) {
    const onBulbs = (slice.bulbs || []).filter((b) => b.on);
    const avgBri = onBulbs.length
      ? Math.round(onBulbs.reduce((acc, b) => acc + Number(b.brightness_pct ?? 0), 0) / onBulbs.length)
      : 0;
    badge.textContent = `${onCount}/${total} On · ${avgBri}%`;
    badge.classList.add("ha-pill-accent");
  } else {
    badge.textContent = `Off · ${online}/${total} online`;
    badge.classList.add("ha-pill-muted");
  }
}

export function mountPoolTableLights(dashboard) {
  const container = document.getElementById("pool-table-body");
  if (!container) return;

  let latest = null;
  let draggingBri = false;
  let draggingTemp = false;
  let busy = false;

  async function postPool(path, body, successMsg = null) {
    busy = true;
    let nextState = null;
    try {
      const res = await apiPost(path, body);
      if (res && res.pool_table_lights) {
        nextState = res.pool_table_lights;
      }
      if (successMsg) showToast(successMsg, "ok");
    } catch (err) {
      showToast(err?.message || "Pool table light command failed.", "error");
    } finally {
      busy = false;
      if (nextState) {
        render(nextState);
      } else if (latest) {
        render(latest);
      }
    }
  }

  const sendBrightness = debounce((pct) => {
    postPool("/api/pool-table-lights/brightness", { brightness: pctToTuyaBri(pct) });
  }, 180);

  const sendTemp = debounce((pct) => {
    postPool("/api/pool-table-lights/temp", { colour_temp: pctToTuyaTemp(pct) });
  }, 180);

  // Build static UI skeleton once
  container.innerHTML = "";

  const powerRow = createEl("div", { className: "pt-btn-row" });
  const btnAllOn = createEl("button", { type: "button", className: "ha-btn ha-btn-primary", text: "All On" });
  const btnAllOff = createEl("button", { type: "button", className: "ha-btn ha-btn-ghost", text: "All Off" });
  btnAllOn.addEventListener("click", () => postPool("/api/pool-table-lights/power", { on: true }));
  btnAllOff.addEventListener("click", () => postPool("/api/pool-table-lights/power", { on: false }));
  powerRow.append(btnAllOn, btnAllOff);

  const presetRow = createEl("div", { className: "pt-btn-row pt-presets" });
  const presets = [
    { label: "Warm 25%", bri: 250, ct: 0 },
    { label: "Natural 60%", bri: 600, ct: 500 },
    { label: "Pool Game 100%", bri: 1000, ct: 1000 },
  ];
  for (const p of presets) {
    const b = createEl("button", { type: "button", className: "ha-btn ha-btn-ghost pt-preset-btn", text: p.label });
    b.addEventListener("click", () =>
      postPool("/api/pool-table-lights/white", { brightness: p.bri, colour_temp: p.ct, turn_on: true })
    );
    presetRow.append(b);
  }

  const briVal = createEl("span", { className: "muted small", text: "50%" });
  const briSlider = createEl("input", {
    type: "range",
    min: "1",
    max: "100",
    value: "50",
    className: "pt-slider sb-range sb-range-bri",
    "aria-label": "Pool Table Brightness",
  });
  briSlider.addEventListener("pointerdown", () => { draggingBri = true; });
  briSlider.addEventListener("pointerup", () => { draggingBri = false; });
  briSlider.addEventListener("change", () => { draggingBri = false; });
  briSlider.addEventListener("input", () => {
    briVal.textContent = `${briSlider.value}%`;
    sendBrightness(briSlider.value);
  });

  const tempVal = createEl("span", { className: "muted small", text: "Warm (0%)" });
  const tempSlider = createEl("input", {
    type: "range",
    min: "0",
    max: "100",
    value: "0",
    className: "pt-slider sb-range sb-range-temp",
    "aria-label": "Pool Table Colour Temperature",
  });
  tempSlider.addEventListener("pointerdown", () => { draggingTemp = true; });
  tempSlider.addEventListener("pointerup", () => { draggingTemp = false; });
  tempSlider.addEventListener("change", () => { draggingTemp = false; });
  tempSlider.addEventListener("input", () => {
    const v = Number(tempSlider.value);
    const label = v <= 25 ? "Warm" : v >= 75 ? "Cool" : "Neutral";
    tempVal.textContent = `${label} (${v}%)`;
    sendTemp(v);
  });

  const slidersBox = createEl(
    "div",
    { className: "pt-sliders" },
    createEl("div", { className: "pt-slider-group" },
      createEl("div", { className: "pt-slider-head" }, createEl("span", { text: "Brightness" }), briVal),
      briSlider
    ),
    createEl("div", { className: "pt-slider-group" },
      createEl("div", { className: "pt-slider-head" }, createEl("span", { text: "Colour Temp (Warm → Cool)" }), tempVal),
      tempSlider
    )
  );

  const bulbsList = createEl("div", { className: "pt-bulbs-list" });
  container.append(powerRow, presetRow, slidersBox, bulbsList);

  function render(slice) {
    if (!slice) return;
    latest = slice;
    updateSummaryBadge(slice);

    const bulbs = Array.isArray(slice.bulbs) ? slice.bulbs : [];
    const activeBulbs = bulbs.filter((b) => b.on);
    const refBulbs = activeBulbs.length ? activeBulbs : bulbs;

    if (refBulbs.length && !draggingBri) {
      const avgBri = Math.max(
        1,
        Math.min(100, Math.round(refBulbs.reduce((s, b) => s + Number(b.brightness_pct ?? 50), 0) / refBulbs.length))
      );
      briSlider.value = String(avgBri);
      briVal.textContent = `${avgBri}%`;
    }

    if (refBulbs.length && !draggingTemp) {
      const avgTemp = Math.max(
        0,
        Math.min(100, Math.round(refBulbs.reduce((s, b) => s + Number(b.temp_pct ?? 0), 0) / refBulbs.length))
      );
      tempSlider.value = String(avgTemp);
      const label = avgTemp <= 25 ? "Warm" : avgTemp >= 75 ? "Cool" : "Neutral";
      tempVal.textContent = `${label} (${avgTemp}%)`;
    }

    bulbsList.innerHTML = "";
    for (const b of bulbs) {
      const statusText = !b.online
        ? "Offline"
        : b.on
          ? `On · ${b.brightness_pct ?? 0}%`
          : "Off";
      const pillClass = !b.online ? "ha-pill-warn" : b.on ? "ha-pill-accent" : "ha-pill-muted";

      const toggleBtn = createEl("button", {
        type: "button",
        className: `ha-btn ${b.on ? "ha-btn-primary" : "ha-btn-ghost"} pt-bulb-toggle`,
        text: b.on ? "Turn Off" : "Turn On",
      });
      toggleBtn.disabled = !b.online || busy;
      toggleBtn.addEventListener("click", () =>
        postPool("/api/pool-table-lights/power", { on: !b.on, slots: [b.slot] })
      );

      const row = createEl(
        "div",
        { className: "pt-bulb-row" },
        createEl("div", { className: "pt-bulb-info" },
          createEl("strong", { text: b.label || `Pool Table ${b.slot}` }),
          createEl("span", { className: `ha-pill ${pillClass}`, text: statusText })
        ),
        toggleBtn
      );
      bulbsList.append(row);
    }
  }

  const subscribeFn = dashboard?.subscribe || dashboard?.onDomain || dashboard?.on;
  if (typeof subscribeFn === "function") {
    subscribeFn.call(dashboard, "pool_table_lights", render);
  }

  // Initial state load so bulbs and home tile populate immediately
  if (dashboard?.getState?.()?.pool_table_lights) {
    render(dashboard.getState().pool_table_lights);
  } else {
    apiGet("/api/pool-table-lights")
      .then((res) => {
        if (res && res.pool_table_lights) render(res.pool_table_lights);
      })
      .catch(() => {});
  }
}
