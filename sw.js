/* 삼호교회 2027 — 설치용 최소 Service Worker
 *
 * 목적은 하나입니다. 크롬(안드로이드)이 '앱 바로 설치하기'(beforeinstallprompt)를
 * 주려면 fetch 이벤트를 듣는 서비스 워커가 있어야 합니다.
 *
 * 그래서 캐시는 하지 않습니다. 모든 요청은 브라우저 기본 처리(네트워크)로 그대로
 * 흘려보내므로, index.html의 version.json 자동 업데이트가 구버전 캐시에 막히지
 * 않습니다. respondWith()를 쓰지 않는 빈 fetch 리스너 하나면 충분합니다.
 */
self.addEventListener("install", function () {
  /* 새 워커가 기다리지 않고 바로 활성화된다. */
  self.skipWaiting();
});

self.addEventListener("activate", function (event) {
  event.waitUntil(
    (async function () {
      try {
        /* 이전에 혹시 남았을지 모르는 이 앱의 캐시만 정리한다.
           (같은 출처를 쓰는 다른 GitHub Pages 앱의 캐시는 건드리지 않는다.) */
        var keys = await caches.keys();
        await Promise.all(
          keys
            .filter(function (k) { return k.indexOf("samho-2027") === 0; })
            .map(function (k) { return caches.delete(k); })
        );
      } catch (e) { }
      try { await self.clients.claim(); } catch (e) { }
    })()
  );
});

/* 설치 조건을 채우는 fetch 핸들러 — 기본 패스스루(캐시 없음). */
self.addEventListener("fetch", function () { });
