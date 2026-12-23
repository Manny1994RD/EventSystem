// Lets the app open from the phone's home screen and shows a friendly page when there's no internet.
const CACHE = "church-events-v2";
const OFFLINE = "{{ offline_url }}";
const ASSETS = [OFFLINE{% for a in assets %}, "{{ a }}"{% endfor %}];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(ASSETS)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  // Pages: always try the network first, so statuses are never stale.
  if (req.mode === "navigate") {
    event.respondWith(fetch(req).catch(() => caches.match(OFFLINE)));
    return;
  }
  // Styles and scripts: use the saved copy, refresh it in the background.
  if (ASSETS.includes(new URL(req.url).pathname)) {
    event.respondWith(
      caches.match(req).then((hit) => {
        const fresh = fetch(req).then((res) => {
          caches.open(CACHE).then((c) => c.put(req, res.clone()));
          return res;
        });
        return hit || fresh;
      })
    );
  }
});

// A notification from the server. It must always show something, or the phone stops allowing them.
self.addEventListener("push", (event) => {
  let m = {};
  try { m = event.data.json(); } catch (e) { /* shown without text */ }
  event.waitUntil(self.registration.showNotification(m.title || "{{ brand_name|escapejs }}", {
    body: m.body || "", icon: "{% url 'app_icon' 192 %}", data: { url: m.url || "/" },
  }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = new URL(event.notification.data.url, self.location.origin);
  if (url.origin !== self.location.origin) return;
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((open) => {
      for (const c of open) if ("navigate" in c) return c.navigate(url.href).then((w) => (w || c).focus()).catch(() => self.clients.openWindow(url.href));
      return self.clients.openWindow(url.href);
    })
  );
});
