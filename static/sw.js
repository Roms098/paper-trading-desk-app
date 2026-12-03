const CACHE = "paper-desk-shell-v2";
const SHELL = ["/app.css", "/app.js", "/manifest.json", "/icon-192.png", "/icon-512.png", "/apple-touch-icon.png"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

function isApi(url) {
  return url.pathname === "/api/desk" || url.pathname.endsWith("/api/desk") || url.pathname.includes("/api/");
}

function isDocument(request, url) {
  if (request.mode === "navigate" || request.destination === "document") return true;
  if (url.pathname === "/" || url.pathname.endsWith("/") || url.pathname.endsWith(".html")) return true;
  if (url.pathname === "/login" || url.pathname === "/logout") return true;
  return false;
}

self.addEventListener("fetch", (event) => {
  const req = event.request;
  const url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== self.location.origin) return;
  // Never cache API data or HTML that may include the desk or login state.
  if (isApi(url) || isDocument(req, url)) {
    event.respondWith(fetch(req, { cache: "no-store" }));
    return;
  }
  event.respondWith(
    fetch(req).then((res) => {
      if (res.ok) {
        const copy = res.clone();
        caches.open(CACHE).then((c) => c.put(req, copy)).catch(() => {});
      }
      return res;
    }).catch(() => caches.match(req, { ignoreSearch: true }))
  );
});
