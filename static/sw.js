// PyFediverse service worker — version-bumped caching for static assets, media and feeds.
// Bump CACHE_VERSION to invalidate everything; open tabs then refresh themselves.
const CACHE_VERSION = 'pyfed-v11';
const STATIC_CACHE = `${CACHE_VERSION}-static`;
const MEDIA_CACHE = `${CACHE_VERSION}-media`;
const FEED_CACHE = `${CACHE_VERSION}-feed`;

const PRECACHE = [
'/',
'/static/js/app.js?v=20261130a',
'/static/default-avatar.svg',
];

self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(STATIC_CACHE).then(cache => cache.addAll(PRECACHE)).catch(() => {})
  );
  self.skipWaiting();
});

self.addEventListener('activate', event => {
  event.waitUntil((async () => {
    const keys = await caches.keys();
    const stale = keys.filter(key => !key.startsWith(CACHE_VERSION));
    await Promise.all(stale.map(key => caches.delete(key)));
    await self.clients.claim();
    // Only a real upgrade leaves stale caches behind. A first install must not
    // reload the page: it would tear down the app mid-boot.
    if (!stale.length) return;
    const clients = await self.clients.matchAll({ type: 'window' });
    clients.forEach(c => c.postMessage('NEW_VERSION'));
  })());
});

// Cache-first for immutable static assets and media; network-first for API/timeline data.
self.addEventListener('fetch', event => {
  const { request } = event;
  if (request.method !== 'GET') return;

  const url = new URL(request.url);

  // Never intercept auth or mutation endpoints.
  if (url.pathname.startsWith('/api/auth') || url.pathname.startsWith('/api/admin')) return;

  // Range requests (video scrubbing) must hit the network; a cached 206 is unusable.
  if (request.headers.has('range')) return;

const isStatic = url.pathname.startsWith('/static/');
// JavaScript must stay network-first: a stale cached app.js against a newer
// index.html is how "setFeedScope is not defined" style breakages happen.
const isScript = url.pathname.startsWith('/static/js/');
  const isMedia = url.pathname.startsWith('/static/uploads/') ||
    url.pathname.startsWith('/proxy/image') ||
    /\.(png|jpe?g|gif|webp|svg|mp4|webm|mov|mp3|ogg)$/i.test(url.pathname);
  const isFeed = url.pathname.startsWith('/api/timelines/') || url.pathname.startsWith('/api/instance');

  if (isMedia) {
    event.respondWith(cacheFirst(request, MEDIA_CACHE));
    return;
  }
if (isStatic) {
  event.respondWith(isScript ? networkFirst(request, STATIC_CACHE, 3000) : cacheFirst(request, STATIC_CACHE));
  return;
}
  if (isFeed) {
    event.respondWith(networkFirst(request, FEED_CACHE, 3000));
  }
});

// Set when the page asks for a purge; stops this worker repopulating caches
// until the next reload installs a fresh worker.
let cachingDisabled = false;

async function cacheFirst(request, cacheName) {
  if (cachingDisabled) return fetch(request);
  const cache = await caches.open(cacheName);
  const cached = await cache.match(request);
  if (cached) return cached;
  try {
    const response = await fetch(request);
    if (response.ok && !cachingDisabled) cache.put(request, response.clone());
    return response;
  } catch (err) {
    return cached || Response.error();
  }
}

async function networkFirst(request, cacheName, timeoutMs) {
  if (cachingDisabled) return fetch(request);
  const cache = await caches.open(cacheName);
  try {
    const response = await Promise.race([
      fetch(request),
      new Promise((_, reject) => setTimeout(() => reject(new Error('timeout')), timeoutMs)),
    ]);
    if (response.ok && !cachingDisabled) cache.put(request, response.clone());
    return response;
  } catch (err) {
    const cached = await cache.match(request);
    if (cached) return cached;
    return new Response(JSON.stringify({ detail: 'Offline and no cached copy available' }), {
      status: 503,
      headers: { 'Content-Type': 'application/json' },
    });
  }
}

// Allow the Settings panel to purge caches without unregistering.
self.addEventListener('message', event => {
  if (event.data === 'CLEAR_CACHES') {
    cachingDisabled = true;
    event.waitUntil(
      caches.keys().then(keys => Promise.all(keys.map(key => caches.delete(key))))
        .then(() => event.source && event.source.postMessage('CACHES_CLEARED'))
    );
  }
});

// --- Web Push notifications ---
self.addEventListener('push', event => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } catch (e) {}
  const title = data.title || 'PyFediverse';
  const options = {
    body: data.body || '',
    icon: data.icon || '/static/default-avatar.svg',
    badge: '/static/default-avatar.svg',
    data: { url: data.data && data.data.url || '/' },
  };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  const url = (event.notification.data && event.notification.data.url) || '/';
  event.waitUntil(
    clients.matchAll({ type: 'window', includeUncontrolled: true }).then(windowClients => {
      for (const client of windowClients) {
        if ('focus' in client) { client.navigate(url); return client.focus(); }
      }
      return clients.openWindow(url);
    })
  );
});
