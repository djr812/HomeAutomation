// Shared CSRF-aware fetch helpers, toast banners, and formatting utilities.

const BRISBANE_TZ = "Australia/Brisbane";

const timeFmt = new Intl.DateTimeFormat("en-AU", {
  timeZone: BRISBANE_TZ,
  hour: "numeric",
  minute: "2-digit",
  second: "2-digit",
  hour12: true,
});

const dateTimeFmt = new Intl.DateTimeFormat("en-AU", {
  timeZone: BRISBANE_TZ,
  day: "numeric",
  month: "short",
  hour: "numeric",
  minute: "2-digit",
  hour12: true,
});

let redirectingToLogin = false;

export class ApiError extends Error {
  constructor(message, { status = 0, data = null, isNetwork = false, isPartial = false } = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.data = data;
    this.isNetwork = isNetwork;
    this.isPartial = isPartial;
  }
}

export function getCsrfToken() {
  const meta = document.querySelector('meta[name="csrf-token"]');
  return meta ? meta.getAttribute("content") || "" : "";
}

export function redirectToLogin() {
  if (redirectingToLogin || window.location.pathname === "/login") {
    return;
  }
  redirectingToLogin = true;
  const next = `${window.location.pathname}${window.location.search}`;
  const target = next && next !== "/" ? `/login?next=${encodeURIComponent(next)}` : "/login";
  window.location.assign(target);
}

async function request(method, path, body = undefined, options = {}) {
  const headers = { Accept: "application/json" };
  const init = {
    method,
    credentials: "same-origin",
    cache: "no-store",
    headers,
  };

  if (method !== "GET" && method !== "HEAD") {
    headers["X-CSRF-Token"] = getCsrfToken();
  }

  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }

  let res;
  try {
    res = await fetch(path, init);
  } catch {
    throw new ApiError("Cannot reach the server. Check your connection.", {
      status: 0,
      isNetwork: true,
    });
  }

  let data = null;
  const contentType = res.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    try {
      data = await res.json();
    } catch {
      data = null;
    }
  }

  if (res.status === 401) {
    redirectToLogin();
    const message = (data && data.error) || "Session expired. Please sign in again.";
    throw new ApiError(message, { status: 401, data });
  }

  if (Array.isArray(options.allowStatuses) && options.allowStatuses.includes(res.status)) {
    return { status: res.status, ok: res.ok, data };
  }

  if (!res.ok || (data && data.ok === false)) {
    const message = (data && data.error) || `Request failed (HTTP ${res.status}).`;
    throw new ApiError(message, {
      status: res.status,
      data,
      isPartial: res.status === 502,
    });
  }

  return data;
}

export function apiGet(path, options = {}) {
  return request("GET", path, undefined, options);
}

export function apiPost(path, body = undefined, options = {}) {
  return request("POST", path, body, options);
}

const DEFAULT_TOAST_MS = {
  info: 3200,
  ok: 3200,
  warn: 5000,
  error: 6500,
};

export function showToast(message, variant = "info", options = {}) {
  const region = document.getElementById("toast-region");
  if (!region || !message) {
    return;
  }

  const level = DEFAULT_TOAST_MS[variant] ? variant : "info";
  const timeoutMs = typeof options.timeoutMs === "number" ? options.timeoutMs : DEFAULT_TOAST_MS[level];

  while (region.children.length >= 4) {
    region.firstElementChild.remove();
  }

  const item = document.createElement("div");
  item.className = `toast-item toast-${level}`;
  item.setAttribute("role", level === "error" || level === "warn" ? "alert" : "status");

  const text = document.createElement("span");
  text.textContent = String(message);

  let timer = null;
  const dismiss = () => {
    if (timer !== null) {
      window.clearTimeout(timer);
      timer = null;
    }
    item.remove();
  };

  const closeBtn = document.createElement("button");
  closeBtn.type = "button";
  closeBtn.className = "toast-close";
  closeBtn.setAttribute("aria-label", "Dismiss notification");
  closeBtn.textContent = "\u00d7";
  closeBtn.addEventListener("click", dismiss);

  item.append(text, closeBtn);
  region.append(item);

  if (timeoutMs > 0) {
    timer = window.setTimeout(dismiss, timeoutMs);
  }
}

export function setButtonBusy(button, busy) {
  if (!button) {
    return;
  }
  const active = Boolean(busy);
  button.disabled = active;
  button.classList.toggle("is-busy", active);
  button.setAttribute("aria-busy", active ? "true" : "false");
}

export function debounce(fn, delayMs) {
  let timer = null;
  let lastArgs = null;

  function debounced(...args) {
    lastArgs = args;
    if (timer !== null) {
      window.clearTimeout(timer);
    }
    timer = window.setTimeout(() => {
      timer = null;
      const argsToRun = lastArgs;
      lastArgs = null;
      fn(...argsToRun);
    }, delayMs);
  }

  debounced.cancel = () => {
    if (timer !== null) {
      window.clearTimeout(timer);
      timer = null;
    }
    lastArgs = null;
  };

  debounced.flush = () => {
    if (timer !== null) {
      window.clearTimeout(timer);
      timer = null;
      const argsToRun = lastArgs;
      lastArgs = null;
      fn(...argsToRun);
    }
  };

  return debounced;
}

export function formatBrisbaneTime(isoString) {
  if (!isoString) {
    return "—";
  }
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) {
    return "—";
  }
  return timeFmt.format(date);
}

export function formatBrisbaneDateTime(isoString) {
  if (!isoString) {
    return "—";
  }
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) {
    return "—";
  }
  return dateTimeFmt.format(date);
}

export function formatDuration(totalSeconds) {
  const value = Number(totalSeconds);
  if (!Number.isFinite(value) || value <= 0) {
    return "0s";
  }
  const rounded = Math.round(value);
  const hours = Math.floor(rounded / 3600);
  const minutes = Math.floor((rounded % 3600) / 60);
  const seconds = rounded % 60;
  if (hours > 0) {
    return minutes > 0 ? `${hours}h ${minutes}m` : `${hours}h`;
  }
  if (minutes > 0) {
    return seconds > 0 ? `${minutes}m ${seconds}s` : `${minutes}m`;
  }
  return `${seconds}s`;
}

export function createEl(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  if (attrs) {
    for (const [key, value] of Object.entries(attrs)) {
      if (value === null || value === undefined || value === false) {
        continue;
      }
      if (key === "className") {
        el.className = value;
      } else if (key === "text") {
        el.textContent = String(value);
      } else if (key === "dataset" && typeof value === "object") {
        for (const [dKey, dVal] of Object.entries(value)) {
          if (dVal !== null && dVal !== undefined) {
            el.dataset[dKey] = String(dVal);
          }
        }
      } else if (key === "style" && typeof value === "object") {
        Object.assign(el.style, value);
      } else if (key.startsWith("on") && typeof value === "function") {
        el.addEventListener(key.slice(2).toLowerCase(), value);
      } else if (key === "disabled" || key === "checked" || key === "hidden" || key === "selected") {
        el[key] = Boolean(value);
      } else if (value === true) {
        el.setAttribute(key, "");
      } else {
        el.setAttribute(key, String(value));
      }
    }
  }
  for (const child of children) {
    if (child === null || child === undefined || child === false) {
      continue;
    }
    if (Array.isArray(child)) {
      for (const nested of child) {
        if (nested !== null && nested !== undefined && nested !== false) {
          el.append(nested instanceof Node ? nested : document.createTextNode(String(nested)));
        }
      }
    } else {
      el.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
  }
  return el;
}
