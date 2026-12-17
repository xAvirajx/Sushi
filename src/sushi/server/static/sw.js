const CACHE_NAME = "sushi-pwa-shell-v6";
const LEGACY_CACHE_NAMES = ["sushi-pwa-shell-v5"];
const SHELL_ASSETS = [
  "/",
  "/manifest.json",
  "/static/styles.css?v=6",
  "/static/app.js?v=6",
  "/static/icon.svg?v=6",
  "/static/icon-192.png",
  "/static/icon-512.png"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL_ASSETS))
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(
        keys
          .filter((k) => k !== CACHE_NAME || LEGACY_CACHE_NAMES.includes(k))
          .map((k) => caches.delete(k))
      )
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET") {
    return;
  }
  // Never cache dynamic API or WebSocket endpoints
  if (url.pathname.startsWith("/api/") || url.pathname.startsWith("/ws")) {
    return;
  }

  const networkReq =
    url.origin === self.location.origin
      ? new Request(event.request.url, { cache: "no-cache", credentials: "same-origin" })
      : event.request;

  event.respondWith(
    fetch(networkReq)
      .then((response) => {
        if (response && response.ok && url.origin === self.location.origin) {
          const clone = response.clone();
          event.waitUntil(
            caches.open(CACHE_NAME).then((cache) => cache.put(event.request, clone))
          );
        }
        return response;
      })
      .catch(() => caches.match(event.request))
  );
});
