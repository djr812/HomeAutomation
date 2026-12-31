// Minimal service worker for installability and versioned static asset caching ONLY.
// Never caches HTML documents, authenticated routes, /api/*, /ws, or /sw.js itself.

const CACHE_PREFIX = "ha-static-";
const CACHE_NAME = "ha-static-v1798761217";

const PRECACHE_URLS = [
  "/static/style.css?v=18",
  "/static/js/api.js?v=1",
  "/static/js/app.js?v=1798567424",
  "/static/js/scenes_lightning.js?v=2",
  "/static/js/bar_lights.js?v=1",
  "/static/js/aircon.js?v=1",
  "/static/js/plugs.js?v=1",
  "/static/manifest.json?v=1",
  "/static/icons/icon.svg",
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
];

function isCacheableStaticRequest(request, url) {
  if (request.method !== "GET") {
    return false;
  }
  if (url.origin !== self.location.origin) {
    return false;
  }
  if (request.mode === "navigate" || request.destination === "document") {
    return false;
  }
  const accept = (request.headers.get("accept") || "").toLowerCase();
  if (accept.includes("text/html")) {
    return false;
  }
  const path = url.pathname;
  if (!path.startsWith("/static/") || path.toLowerCase().endsWith(".html")) {
    return false;
  }
  return url.searchParams.has("v") || path.startsWith("/static/icons/");
}

function isCacheableResponse(response) {
  if (!response || response.status !== 200 || response.type !== "basic") {
    return false;
  }
  const contentType = (response.headers.get("content-type") || "").toLowerCase();
  if (contentType.includes("text/html")) {
    return false;
  }
  const cacheControl = (response.headers.get("cache-control") || "").toLowerCase();
  if (cacheControl.includes("no-store")) {
    return false;
  }
  return true;
}

self.addEventListener("install", (event) => {
  event.waitUntil(
    (async () => {
      const cache = await caches.open(CACHE_NAME);
      const requests = PRECACHE_URLS.map(
        (url) => new Request(url, { cache: "no-cache", credentials: "same-origin" })
      );
      await cache.addAll(requests);
      await self.skipWaiting();
    })()
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      const keys = await caches.keys();
      await Promise.all(
        keys
          .filter((key) => key.startsWith(CACHE_PREFIX) && key !== CACHE_NAME)
          .map((key) => caches.delete(key))
      );
      await self.clients.claim();
    })()
  );
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  const url = new URL(request.url);
  if (!isCacheableStaticRequest(request, url)) {
    return;
  }

  event.respondWith(
    (async () => {
      const cache = await caches.open(CACHE_NAME);
      const cached = await cache.match(request);
      if (cached) {
        return cached;
      }
      const response = await fetch(request);
      if (isCacheableResponse(response)) {
        cache.put(request, response.clone()).catch(() => {});
      }
      return response;
    })()
  );
});
