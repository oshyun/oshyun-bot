// oshyun-bot PWA Service Worker
const CACHE_NAME = 'oshyun-hub-v28';
const MAX_CACHE_ENTRIES = 60;
const CORE_ASSETS = [
  '/manifest.json',
  '/favicon.svg',
  '/favicon.ico',
  '/icons/favicon.svg',
  '/icons/icon-192.png',
  '/icons/icon-512.png'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => {
      return cache.addAll(CORE_ASSETS).catch(() => {});
    }).then(() => self.skipWaiting())
  );
});

self.addEventListener('message', (event) => {
  if (event.data && event.data.type === 'SKIP_WAITING') {
    self.skipWaiting();
  }
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) => {
      return Promise.all(
        keys.map((key) => {
          if (key !== CACHE_NAME) {
            return caches.delete(key);
          }
        })
      );
    }).then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);

  // WebSocket(/ws), API(/api/*), 인증(/login, /logout), 루트 HTML(/), JS/CSS 코드는 캐시하지 않고 항상 네트워크 직접 전달
  if (
    url.pathname === '/' ||
    url.pathname.endsWith('.html') ||
    url.pathname.startsWith('/js/') ||
    url.pathname.startsWith('/css/') ||
    url.pathname.endsWith('.js') ||
    url.pathname.endsWith('.css') ||
    url.pathname.startsWith('/ws') ||
    url.pathname.startsWith('/api/') ||
    url.pathname.startsWith('/login') ||
    url.pathname.startsWith('/logout') ||
    event.request.method !== 'GET'
  ) {
    return;
  }

  // 아이콘 및 manifest 등 정적 에셋: 네트워크 우선, 실패 시 캐시 폴백
  event.respondWith(
    fetch(event.request)
      .then((response) => {
        if (response && response.status === 200 && response.type === 'basic') {
          const contentLen = Number(response.headers.get('content-length') || 0);
          if (!contentLen || contentLen <= 2 * 1024 * 1024) {
            const responseClone = response.clone();
            caches.open(CACHE_NAME).then(async (cache) => {
              await cache.put(event.request, responseClone);
              const keys = await cache.keys();
              if (keys.length > MAX_CACHE_ENTRIES) {
                await Promise.all(keys.slice(0, keys.length - MAX_CACHE_ENTRIES).map((k) => cache.delete(k)));
              }
            }).catch(() => {});
          }
        }
        return response;
      })
      .catch(async () => {
        const cached = await caches.match(event.request);
        return cached || new Response('', { status: 503, statusText: 'Offline' });
      })
  );
});

// Web Push 수신 (모바일/백그라운드/WS 단절 시 OS 레벨 알림 표시)
self.addEventListener('push', (event) => {
  let payload = {};
  try {
    payload = event.data ? event.data.json() : {};
  } catch (_) {
    try {
      payload = { body: event.data ? event.data.text() : '' };
    } catch (__) {
      payload = {};
    }
  }

  const title = payload.title || '[Second Bot] 알림';
  const roomId = payload.roomId || '';
  const targetUrl = payload.url || (roomId ? `/?room=${encodeURIComponent(roomId)}` : '/');
  const tag = payload.tag || (payload.msgId ? `msg-${payload.msgId}` : `room-${roomId || 'general'}`);

  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((clientList) => {
      // 이미 포커스된 활성 창이 있으면 WS 핸들러(settings.js)가 사용자 설정(background/always/off)에 따라 처리함
      const hasFocusedClient = clientList.some((c) => c && c.focused);
      if (hasFocusedClient) return;

      return self.registration.showNotification(title, {
        body: payload.body || '답변이 도착했습니다.',
        icon: '/icons/icon-192.png',
        badge: '/icons/icon-192.png',
        tag,
        renotify: true,
        data: {
          roomId,
          url: targetUrl,
        },
      });
    })
  );
});

// 브라우저 및 시스템 알림 클릭 시 대화방으로 포커스/이동
self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const rawData = event.notification.data || {};
  const roomId = rawData.roomId || '';
  const targetUrl = rawData.url || (roomId ? `/?room=${encodeURIComponent(roomId)}` : '/');

  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((clientList) => {
      for (const client of clientList) {
        if (!('focus' in client)) continue;
        try {
          const cUrl = new URL(client.url);
          if (cUrl.origin !== self.location.origin || cUrl.pathname.startsWith('/login')) continue;
        } catch (_) {
          continue;
        }
        return client.focus().then(() => {
          if (roomId) {
            client.postMessage({ type: 'NAVIGATE_ROOM', roomId });
          }
        });
      }
      if (self.clients.openWindow) {
        return self.clients.openWindow(targetUrl);
      }
    })
  );
});
