/* board-mail 서비스워커 — 앱 껍데기(화면 파일)만 저장한다.
 * API 응답(/v0/…)은 여기서 건드리지 않는다: 오프라인 시 「마지막 목록」은 app.js 가 localStorage 에 둔 것을 보여 준다
 * (토큰이 붙은 응답을 Cache Storage 에 두지 않기 위해서).
 * 판을 올릴 때 CACHE 이름을 바꾼다.
 */
var CACHE = 'board-mail-shell-v5';
var SHELL = [
  './', 'index.html', 'app.css', 'app.js', 'md.js', 'manifest.webmanifest',
  'icons/icon.svg', 'icons/icon-192.png', 'icons/icon-512.png', 'icons/apple-touch-icon.png',
  'mock/boards.json', 'mock/letters.json'
];

self.addEventListener('install', function (e) {
  e.waitUntil(caches.open(CACHE).then(function (c) { return c.addAll(SHELL); }).then(function () { return self.skipWaiting(); }));
});

self.addEventListener('activate', function (e) {
  e.waitUntil(caches.keys().then(function (keys) {
    return Promise.all(keys.filter(function (k) { return k.indexOf('board-mail-shell-') === 0 && k !== CACHE; })
      .map(function (k) { return caches.delete(k); }));
  }).then(function () { return self.clients.claim(); }));
});

// 같은 출처의 화면 파일: 네트워크 먼저(새 판을 바로 받음), 안 되면 저장본.
self.addEventListener('fetch', function (e) {
  var req = e.request, url = new URL(req.url);
  if (req.method !== 'GET' || url.origin !== self.location.origin) return;
  var scope = new URL(self.registration.scope).pathname;
  if (url.pathname.indexOf(scope) !== 0) return; // /v0/… API 는 통과
  e.respondWith(
    fetch(req).then(function (res) {
      if (res.ok) { var copy = res.clone(); caches.open(CACHE).then(function (c) { c.put(req, copy); }); }
      return res;
    }).catch(function () {
      return caches.match(req, { ignoreSearch: true }).then(function (hit) {
        return hit || (req.mode === 'navigate' ? caches.match('index.html') : Response.error());
      });
    })
  );
});

// ── 푸시: Web Push 자리 ── (지금 쓰는 알림은 ntfy: app.js 의 ntfy 와 tools/ntfy_bridge.py)
// 푸시 경로(텔레그램 / 자체 ntfy / Web Push)는 사용자 결정 대기(SPEC 「사용자 결정 사항」).
// Web Push 로 정해지면 서버가 보낼 내용은 {title, body, url} JSON 을 가정한다. 본문엔 비밀·편지 전문을 싣지 않는다.
self.addEventListener('push', function (e) {
  var d = {};
  try { d = e.data ? e.data.json() : {}; } catch (_) { d = { body: e.data && e.data.text() }; }
  e.waitUntil(self.registration.showNotification(d.title || '새 편지', {
    body: d.body || '', icon: 'icons/icon-192.png', badge: 'icons/icon-192.png', data: { url: d.url || './' }
  }));
});

self.addEventListener('notificationclick', function (e) {
  e.notification.close();
  var target = (e.notification.data && e.notification.data.url) || './';
  e.waitUntil(self.clients.matchAll({ type: 'window' }).then(function (cs) {
    for (var i = 0; i < cs.length; i++) if ('focus' in cs[i]) { cs[i].postMessage({ type: 'open', url: target }); return cs[i].focus(); }
    return self.clients.openWindow(target);
  }));
});
