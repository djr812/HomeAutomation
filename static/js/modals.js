// Zero-scroll launcher modal controller + 3-tier modal switching + live tile badge mirroring
function syncBadge(srcId, dstId) {
  const src = document.getElementById(srcId);
  const dst = document.getElementById(dstId);
  if (!src || !dst) return;
  const copy = () => {
    dst.textContent = src.textContent;
    dst.className = src.className;
  };
  copy();
  const obs = new MutationObserver(copy);
  obs.observe(src, { childList: true, characterData: true, subtree: true, attributes: true, attributeFilter: ["class"] });
}

function openModal(id) {
  const modal = document.getElementById(id);
  if (!modal) return;
  modal.hidden = false;
  document.body.classList.add("ha-modal-open");
}

function closeModal(modal) {
  if (!modal) return;
  modal.hidden = true;
  if (!document.querySelector(".ha-modal:not([hidden])")) {
    document.body.classList.remove("ha-modal-open");
  }
}

document.addEventListener("click", (e) => {
  const switcher = e.target.closest("[data-modal-switch]");
  if (switcher) {
    const current = switcher.closest(".ha-modal");
    const targetId = switcher.getAttribute("data-modal-switch");
    if (current) current.hidden = true;
    openModal(targetId);
    return;
  }
  const opener = e.target.closest("[data-modal-open]");
  if (opener) {
    openModal(opener.getAttribute("data-modal-open"));
    return;
  }
  const closer = e.target.closest("[data-modal-close]");
  if (closer) {
    closeModal(closer.closest(".ha-modal"));
  }
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    document.querySelectorAll(".ha-modal:not([hidden])").forEach(closeModal);
  }
});

syncBadge("bar-summary-badge", "tile-bar-status");
syncBadge("pool-table-summary-badge", "tile-pool-table-status");
syncBadge("plugs-summary-badge", "tile-plugs-status");
syncBadge("plugs-power-badge", "tile-plugs-power");
syncBadge("aircon-summary-badge", "tile-aircon-status");
syncBadge("yamaha-summary-badge", "tile-yamaha-status");

// Auto-open a modal when navigated with /?open=modal-spotify or /?open=modal-navidrome
(() => {
  const params = new URLSearchParams(window.location.search);
  const target = params.get("open");
  if (!target || !document.getElementById(target)) return;
  const run = () => {
    window.setTimeout(() => {
      if (typeof openModal === "function") openModal(target);
      params.delete("open");
      const qs = params.toString();
      const cleanUrl = window.location.pathname + (qs ? `?${qs}` : "") + window.location.hash;
      window.history.replaceState({}, "", cleanUrl);
    }, 150);
  };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", run, { once: true });
  } else {
    run();
  }
})();
