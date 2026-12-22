// Service worker Chess Vision AI Mobile.
// Кэширует оболочку приложения и статику для быстрой загрузки и установки PWA.
// API-запросы всегда идут в сеть (анализ и ходы считает сервер).
const CACHE = 'cv-mobile-2.1.0';

const CORE_ASSETS = [
  '/',
  '/manifest.webmanifest',
  '/static/css/app.css',
  '/static/js/app.js',
  '/static/js/core.js',
  '/static/js/game.js',
  '/static/js/analysis.js',
  '/static/js/editor.js',
  '/static/js/scanner.js',
  '/static/icons/favicon.svg',
  '/static/icons/favicon.ico',
  '/static/icons/icon-192.png',
  '/static/icons/icon-512.png',
  '/static/icons/apple-touch-icon.png',
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE)
      .then((cache) => cache.addAll(CORE_ASSETS))
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((key) => key !== CACHE).map((key) => caches.delete(key))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  // Серверная логика и служебные адреса не кэшируются.
  if (url.pathname.startsWith('/api/') || url.pathname === '/healthz') return;

  // Навигация: сеть, при отсутствии связи — кэшированная оболочка.
  if (req.mode === 'navigate') {
    event.respondWith(
      fetch(req)
        .then((resp) => {
          if (resp && resp.ok) {
            const copy = resp.clone();
            caches.open(CACHE).then((cache) => cache.put('/', copy)).catch(() => {});
          }
          return resp;
        })
        .catch(() => caches.match('/')),
    );
    return;
  }

  // Статика и шаблоны фигур: из кэша, с обновлением в фоне.
  event.respondWith(
    caches.match(req).then((cached) => {
      const network = fetch(req)
        .then((resp) => {
          if (resp && resp.ok) {
            const copy = resp.clone();
            caches.open(CACHE).then((cache) => cache.put(req, copy)).catch(() => {});
          }
          return resp;
        })
        .catch(() => cached);
      return cached || network;
    }),
  );
});
