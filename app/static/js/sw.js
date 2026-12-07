// Service worker: только кэш статики сайта (css, js, шрифты, картинки, стикеры), без офлайн-режима.
// Страницы, ответы API и загруженные файлы (/media/ — фото детей) не кэшируются никогда.
// Отдаётся приложением по адресу /sw.js, чтобы управлять всем сайтом (scope "/").
const CACHE = "est-static-v1";
const MAX_ENTRIES = 120; // у статики в адресе ?v=…: после обновления сайта старые копии вытесняются

self.addEventListener("install", () => self.skipWaiting());

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

async function trim(cache) {
  const keys = await cache.keys();
  await Promise.all(keys.slice(0, Math.max(0, keys.length - MAX_ENTRIES)).map((k) => cache.delete(k)));
}

async function cacheFirst(request) {
  const cache = await caches.open(CACHE);
  const hit = await cache.match(request);
  if (hit) return hit;
  const response = await fetch(request);
  if (response.ok && response.type === "basic") {
    await cache.put(request, response.clone());
    trim(cache);
  }
  return response;
}

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET" || url.origin !== self.location.origin || !url.pathname.startsWith("/static/")) {
    return; // всё остальное — как без service worker
  }
  event.respondWith(cacheFirst(event.request));
});

// ---------- Web Push: уведомления о сообщениях и питомцах ----------
self.addEventListener("push", (event) => {
  let payload = {};
  if (event.data) {
    try {
      payload = event.data.json();
    } catch {
      payload = { body: event.data.text() };
    }
  }
  const title = typeof payload.title === "string" && payload.title ? payload.title : "English ST";
  const body = typeof payload.body === "string" ? payload.body : "";
  const url = typeof payload.url === "string" && payload.url.startsWith("/") ? payload.url : "/";
  const tag = typeof payload.tag === "string" && payload.tag ? payload.tag : "english-st";
  event.waitUntil(
    self.registration.showNotification(title, {
      body,
      tag,
      renotify: true,
      icon: "/static/img/icon-192.png",
      badge: "/static/img/icon-192.png",
      data: { url },
    }),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const raw = event.notification.data?.url;
  const target = new URL(typeof raw === "string" && raw.startsWith("/") ? raw : "/", self.location.origin).href;
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((windows) => {
      for (const client of windows) {
        if (!client.url.startsWith(self.location.origin)) continue;
        if ("focus" in client) {
          return client.focus().then((focused) => {
            if (focused && focused.url !== target && "navigate" in focused) return focused.navigate(target);
            return focused;
          });
        }
      }
      return self.clients.openWindow(target);
    }),
  );
});
