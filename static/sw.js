// static/sw.js
// ============================================================
//  Minimal, robust Service Worker – pre-cache only static assets
//  + on-demand page caching via postMessage
// ============================================================

// ⚠️ INCREMENT THIS ON EVERY DEPLOY – forces clients to update
const CACHE_NAME = 'oxsmart-v10.0';

// API responses live in their own cache so they can be wiped on logout
// without touching the static assets.
const API_CACHE_NAME = 'oxsmart-api-v7';

// ----- Only static assets that actually exist -----
const STATIC_ASSETS = [
  '/static/css/style.css',
  '/static/js/offline.js',
  '/static/manifest.json',
  '/static/icons/icon-192.png',
  '/static/icons/icon-512.png',
];

// JSON error returned when the network is down AND nothing is cached.
// (Returning undefined from respondWith() is what causes net::ERR_FAILED.)
function offlineJson() {
  return new Response(
    JSON.stringify({ success: false, error: 'offline', offline: true }),
    { status: 503, headers: { 'Content-Type': 'application/json' } }
  );
}

// ===== INSTALL =====
self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then(cache => {
        console.log('📦 Pre-caching static assets');
        return cache.addAll(STATIC_ASSETS);
      })
      .then(() => self.skipWaiting())
  );
});

// ===== ACTIVATE =====
self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys().then(cacheNames => {
      return Promise.all(
        cacheNames.map(cacheName => {
          if (cacheName !== CACHE_NAME && cacheName !== API_CACHE_NAME) {
            console.log('🗑️ Deleting old cache:', cacheName);
            return caches.delete(cacheName);
          }
        })
      );
    }).then(() => self.clients.claim())
  );
});

// ===== FETCH =====
self.addEventListener('fetch', event => {
  const request = event.request;
  const url = new URL(request.url);

  // Only handle GET requests and same-origin resources
  if (request.method !== 'GET' || url.origin !== location.origin) {
    return;
  }

  // ----- API requests – network first, cache fallback -----
  if (url.pathname.startsWith('/api/')) {
    event.respondWith(
      fetch(request)
        .then(networkResponse => {
          // Cache only successful responses
          if (networkResponse.ok) {
            const clone = networkResponse.clone();
            caches.open(API_CACHE_NAME).then(cache => cache.put(request, clone));
          }
          return networkResponse;
        })
        .catch(async () => {
          const cached = await caches.match(request, { cacheName: API_CACHE_NAME });
          // Never resolve with undefined – fall back to a clean JSON 503
          return cached || offlineJson();
        })
    );
    return;
  }

  // ----- Pages & static assets -----
  event.respondWith(
    caches.match(request)
      .then(cachedResponse => {
        if (cachedResponse) {
          // Stale-while-revalidate – update in background
          event.waitUntil(
            fetch(request)
              .then(networkResponse => {
                if (networkResponse.ok) {
                  return caches.open(CACHE_NAME).then(cache => {
                    cache.put(request, networkResponse.clone());
                    return networkResponse;
                  });
                }
              })
              .catch(() => {})
          );
          return cachedResponse;
        }

        // Not in cache – try network
        return fetch(request)
          .then(networkResponse => {
            if (networkResponse.ok) {
              const clone = networkResponse.clone();
              caches.open(CACHE_NAME).then(cache => cache.put(request, clone));
            }
            return networkResponse;
          })
          .catch(() => {
            const accept = request.headers.get('accept') || '';
            if (accept.includes('text/html')) {
              return new Response(
                `<html><body><h1>You are offline</h1><p>Please reconnect to use the app.</p></body></html>`,
                { status: 503, headers: { 'Content-Type': 'text/html' } }
              );
            }
            return new Response('Offline', { status: 503 });
          });
      })
  );
});

// ===== MESSAGE HANDLER =====
self.addEventListener('message', (event) => {
  const data = event.data || {};

  // Cache protected pages on demand
  if (data.type === 'CACHE_PAGES') {
    const urls = data.urls || [];
    if (urls.length === 0) return;
    event.waitUntil(
      caches.open(CACHE_NAME).then(async (cache) => {
        for (const url of urls) {
          try {
            const response = await fetch(url, { credentials: 'include' });
            if (response.ok) {
              await cache.put(url, response);
              console.log(`📦 Cached: ${url}`);
            } else {
              console.warn(`❌ Failed to cache ${url}: ${response.status}`);
            }
          } catch (err) {
            console.warn(`❌ Error caching ${url}:`, err);
          }
        }
        console.log('✅ All pages cached successfully');
      })
    );
  }

  // Wipe cached API data (call this on logout so the next user on this
  // device can never be served the previous user's cost/profit data)
  if (data.type === 'CLEAR_API_CACHE') {
    event.waitUntil(caches.delete(API_CACHE_NAME));
  }
});