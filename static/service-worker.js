const CACHE_NAME = "kingons-shell-v4";
const SHELL_URLS = [
  "/",
  "/static/css/app.css",
  "/static/js/app.js",
  "/static/manifest.webmanifest"
];

self.addEventListener("install", event => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then(cache => cache.addAll(SHELL_URLS))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", event => {
  event.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys
        .filter(key => key.startsWith("kingons-shell-") && key !== CACHE_NAME)
        .map(key => caches.delete(key))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", event => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== self.location.origin || url.pathname.startsWith("/api/")) return;

  if (request.mode === "navigate") {
    event.respondWith(
      fetch(request).then(response => {
        if (response.ok) {
          const copy = response.clone();
          caches.open(CACHE_NAME).then(cache => cache.put("/", copy));
        }
        return response;
      }).catch(() => caches.match("/"))
    );
    return;
  }

  if (url.pathname.startsWith("/static/")) {
    const fresh = fetch(request).then(response => {
      if (response.ok) {
        const copy = response.clone();
        return caches.open(CACHE_NAME).then(cache => cache.put(request, copy)).then(() => response);
      }
      return response;
    });
    event.waitUntil(fresh.then(
      () => undefined,
      error => console.warn("[service-worker] Asset refresh failed.", error)
    ));
    event.respondWith(
      caches.match(request).then(cached => cached || fresh)
    );
  }
});

self.addEventListener("push", event => {
  let payload = {};
  try {
    payload = event.data ? event.data.json() : {};
  } catch (error) {
    console.warn("[service-worker] Push payload was invalid.", error);
  }
  const title = String(payload.title || "KINGONS community update").slice(0, 80);
  const body = String(payload.body || "There is a new community update.").slice(0, 240);
  let url = `${self.location.origin}/`;
  try {
    const target = new URL(payload.url || "/", self.location.origin);
    if (target.origin === self.location.origin) url = target.href;
  } catch (error) {
    console.warn("[service-worker] Push destination was invalid.", error);
  }
  event.waitUntil(
    self.registration.showNotification(title, {
      body,
      icon: "/static/images/kingons-app-icon-192.png",
      badge: "/static/images/kingons-app-icon-192.png",
      data: { url }
    })
  );
});

self.addEventListener("notificationclick", event => {
  event.notification.close();
  let url = `${self.location.origin}/`;
  try {
    const target = new URL(event.notification.data?.url || "/", self.location.origin);
    if (target.origin === self.location.origin) url = target.href;
  } catch (error) {
    console.warn("[service-worker] Notification destination was invalid.", error);
  }
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(clients => {
      const existing = clients.find(client => new URL(client.url).origin === self.location.origin);
      if (existing) {
        return existing.navigate(url).then(() => existing.focus(), () => existing.focus());
      }
      return self.clients.openWindow(url);
    })
  );
});
