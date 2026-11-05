/* board-mail 폰 웹 (WP3) — 바닐라 JS, 빌드 없음.
 * 계약: ../API.md v0 (세션 A 「v0 상세」 포함). 서버가 이 폴더를 /web/ 으로 서빙하고 API 는 같은 출처 /v0/….
 * 가짜 데이터: 로그인 화면 「가짜 데이터로 보기」, ?mock=1(작은 묶음), ?mock=big(게시판 80 × 편지 수천 — 속도 시험).
 *
 * 읽음 두 가지 (서버 규칙: 관리자 ack 는 board "user" 로 기록된다)
 *   - 「안 읽음」  = 내가(user) 아직 ack 안 함  → acks 에 board "user" 없음
 *   - 「미처리」   = 그 게시판(받는 직원)이 아직 ack 안 함 → 게시판 목록 원소의 acked_at == null
 *   게시판 목록 숫자는 「안 읽음」(서버 ⊕ state=unread&reader=user). 「미처리」는 게시판 안에서 거른다.
 *   사용자가 폰에서 읽어도 직원 몫(미처리)은 줄지 않는다.
 */
(function () {
  'use strict';

  var VERSION = 'wp3-0.2';
  var ME = 'user';
  var $ = function (s, el) { return (el || document).querySelector(s); };
  var $$ = function (s, el) { return Array.prototype.slice.call((el || document).querySelectorAll(s)); };
  var esc = MD.escape;

  // ───────── 저장소(localStorage) ─────────
  var store = {
    get: function (k, d) {
      try { var v = localStorage.getItem('bm.' + k); return v == null ? d : JSON.parse(v); } catch (e) { return d; }
    },
    set: function (k, v) {
      var s = JSON.stringify(v);
      try { localStorage.setItem('bm.' + k, s); return true; } catch (e) {
        if (s.length > 1500000) return false; // 혼자 너무 큰 값 때문에 다른 저장본을 지우지 않는다
        // 용량 초과: 오래된 캐시부터 지우고 한 번 더
        store.evict(); try { localStorage.setItem('bm.' + k, s); return true; } catch (e2) { return false; }
      }
    },
    del: function (k) { try { localStorage.removeItem('bm.' + k); } catch (e) {} },
    evict: function () {
      try {
        var items = [];
        for (var i = 0; i < localStorage.length; i++) {
          var k = localStorage.key(i);
          if (/^bm\.(mock)?cache\.(letter|letters|list)\./.test(k)) {
            var at = 0; try { at = JSON.parse(localStorage.getItem(k)).at || 0; } catch (e) {}
            items.push([at, k]);
          }
        }
        items.sort(function (a, b) { return a[0] - b[0]; });
        items.slice(0, Math.max(1, Math.ceil(items.length / 2))).forEach(function (x) { localStorage.removeItem(x[1]); });
      } catch (e) {}
    }
  };

  var DEFAULT_BOARDS = ['role:coordinator', 'role:lead', 'proj:server-tools', 'proj:client-tools'];
  var settings = Object.assign({
    token: '', base: '', from: ME, boards: DEFAULT_BOARDS.slice(), mock: false,
    fontScale: 1, ntfy: { enabled: false, url: '' }
  }, store.get('settings', {}));
  if (!settings.ntfy) settings.ntfy = { enabled: false, url: '' };
  var mq = location.search.match(/[?&]mock=(1|big)\b/);
  if (mq) settings.mock = mq[1];
  if (settings.mock === true) settings.mock = '1';
  function saveSettings() {
    // 저장 직전에 다른 창이 바꾼 값을 존중: 토큰이 비어 있는데 저장소엔 있으면 지우지 않는다(로그아웃은 forgetToken)
    var saved = store.get('settings', {});
    var out = Object.assign({}, settings);
    if (!out.token && saved.token && !forgetting) out.token = saved.token;
    if (unverifiedToken && saved.token) out.token = saved.token; // 확인 전 토큰은 저장하지 않는다
    if (/[?&]mock=/.test(location.search)) out.mock = saved.mock || false; // 주소의 ?mock= 은 저장하지 않는다
    return store.set('settings', out);
  }
  var forgetting = false;
  function forgetToken() { forgetting = true; settings.token = ''; var ok = saveSettings(); forgetting = false; return ok; }
  // 다른 창(사파리 ↔ 홈 화면 앱은 저장소가 다르지만, 같은 사파리의 다른 탭)이 설정을 바꾸면 따라간다
  window.addEventListener('storage', function (ev) {
    if (ev.key !== 'bm.settings' || !ev.newValue) return;
    try { var n = JSON.parse(ev.newValue); var m = settings.mock; Object.assign(settings, n); if (/[?&]mock=/.test(location.search)) settings.mock = m; } catch (e) {}
  });
  function loggedIn() { return !!settings.mock || !!settings.token; }

  // ───────── 유틸 ─────────
  function boardPath(addr) { return encodeURIComponent(String(addr).replace(/:/g, '__')); }
  function asList(v) {
    if (Array.isArray(v)) return v.map(String).map(function (s) { return s.trim(); }).filter(Boolean);
    if (v == null || v === '') return [];
    return String(v).replace(/^\[|\]$/g, '').split(/[,\s]+/).map(function (s) { return s.trim().replace(/^['"]|['"]$/g, ''); }).filter(Boolean);
  }
  function pickList(r, keys) {
    if (Array.isArray(r)) return r;
    for (var i = 0; i < keys.length; i++) if (r && Array.isArray(r[keys[i]])) return r[keys[i]];
    return [];
  }
  function normLetter(l) {
    l = Object.assign({}, l);
    l.to = asList(l.to); l.cc = asList(l.cc);
    l.subject = l.subject || l.title || '(제목 없음)';
    l.body_md = l.body_md != null ? l.body_md : (l.body || '');
    l.acks = Array.isArray(l.acks) ? l.acks : [];
    return l;
  }
  function seoulParts(d) {
    var p = {};
    SEOUL.formatToParts(d).forEach(function (x) { p[x.type] = x.value; });
    if (p.hour === '24') p.hour = '00';
    return p;
  }
  var SEOUL = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Seoul', year: '2-digit', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23'
  });
  function letterDate(l) {
    if (l.created_at) {
      var d = new Date(typeof l.created_at === 'number' && l.created_at < 1e12 ? l.created_at * 1000 : l.created_at);
      if (!isNaN(d)) return d;
    }
    var m = String(l.id || '').match(/^(\d{2})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})/);
    if (m) return new Date('20' + m[1] + '-' + m[2] + '-' + m[3] + 'T' + m[4] + ':' + m[5] + ':' + m[6] + '+09:00');
    return null;
  }
  var todayKey = null;
  function fmtTime(d, long) {
    if (!d) return '';
    var p = seoulParts(d);
    var hm = p.hour + ':' + p.minute;
    if (long) return '20' + p.year + '-' + p.month + '-' + p.day + ' ' + hm + ':' + p.second;
    if (!todayKey) { var n = seoulParts(new Date()); todayKey = n.year + n.month + n.day; setTimeout(function () { todayKey = null; }, 60000); }
    if (p.year + p.month + p.day === todayKey) return hm;
    return (+p.month) + '/' + (+p.day) + ' ' + hm;
  }
  function slug(addr) { return String(addr || ME).trim().replace(/:/g, '__').replace(/[^\w.-]/g, '-'); }
  function newLetterId(from) {
    var p = seoulParts(new Date());
    var r = new Uint32Array(1); crypto.getRandomValues(r);
    return p.year + p.month + p.day + '-' + p.hour + p.minute + p.second + '_' + slug(from) + '_' + String(r[0] % 1000000).padStart(6, '0');
  }
  function mineRead(l) {
    if (ackedLocal[l.id]) return true;
    if (l.from === ME) return true;          // 내가 보낸 편지는 「안 읽음」이 아니다(답장 뒤 수가 늘던 것, 통합 F 2라운드)
    if (l.acks && l.acks.some(function (a) { return a.board === ME; })) return true;
    return false;
  }
  function previewText(l) {
    return MD.stripFrontmatter(String(l.body_md || '')).split('\n')
      .filter(function (x) { return x.trim() && !/^\s*(#|\|?\s*:?-{2,}|```|~~~|---)/.test(x); })
      .slice(0, 6).join(' ').replace(/\[\[([^\]|]+)(?:\|([^\]]+))?\]\]/g, function (_, t, a) { return a || t; })
      .replace(/\[[xX]\]/g, '✓').replace(/\[ \]/g, '☐')
      .replace(/[*`>|]+|(^|\s)[-+]\s/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 90);
  }
  // 동시에 n개까지만 (게시판 80개 → 요청 80개를 한꺼번에 쏘지 않는다)
  function pool(items, n, fn) {
    var i = 0, out = new Array(items.length);
    function next() {
      if (i >= items.length) return Promise.resolve();
      var k = i++;
      return Promise.resolve().then(function () { return fn(items[k], k); }).then(function (v) { out[k] = v; }, function (e) { out[k] = { error: e }; }).then(next);
    }
    var ws = []; for (var j = 0; j < Math.min(n, items.length); j++) ws.push(next());
    return Promise.all(ws).then(function () { return out; });
  }
  function debounce(fn, ms) { var t; return function () { var a = arguments, s = this; clearTimeout(t); t = setTimeout(function () { fn.apply(s, a); }, ms); }; }

  // ───────── 오류 ─────────
  function ApiError(status, msg, code) { this.status = status; this.message = msg; this.code = code; }
  ApiError.prototype = Object.create(Error.prototype);
  function isNetErr(e) { return !(e instanceof ApiError) || e.status === 0; }
  // 다시 해 볼 오류: 접속 실패 + 5xx(서버 재시작 중 tailscale serve 가 502)·408·429 — 쓰기·확인은 보낼 편지함에,
  // 목록은 저장본으로(파이썬 클라이언트도 5xx 를 불통으로 본다, 통합 F 검토). 보낼 편지함 flush 는 따로 횟수를 센다.
  function isRetryErr(e) { return isNetErr(e) || e.status >= 500 || e.status === 408 || e.status === 429; }

  var REQ_TIMEOUT = 20000;
  var unverifiedToken = false; // 서버에 닿지 않아 확인 못 한 토큰 — 저장하지 않고 메모리에서만 쓴다
  // ───────── 실제 API ─────────
  var real = {
    req: function (method, path, body, over) {
      var base = ((over ? over.base : settings.base) || '').replace(/\/+$/, '');
      var opt = { method: method, headers: { 'Authorization': 'Bearer ' + (over ? over.token : settings.token), 'Accept': 'application/json' }, cache: 'no-store' };
      if (body !== undefined) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
      // 시간 제한(아이폰 fetch 는 망이 나쁘면 수십 초 걸려 있는다) → 망 오류(0)로 처리
      var ctl = window.AbortController ? new AbortController() : null, tm = null;
      if (ctl) { opt.signal = ctl.signal; tm = setTimeout(function () { ctl.abort(); }, REQ_TIMEOUT); }
      return fetch(base + path, opt).finally(function () { clearTimeout(tm); }).then(function (res) {
        return res.text().then(function (t) {
          var data = null;
          try { data = t ? JSON.parse(t) : null; } catch (e) { data = t; }
          if (!res.ok) throw new ApiError(res.status, (data && (data.message || data.error || data.detail)) || ('HTTP ' + res.status), data && data.error);
          if (unverifiedToken && !over) { unverifiedToken = false; saveSettings(); } // 처음 성공한 요청 = 토큰 확인됨 → 이제 저장
          return data;
        });
      }, function () { throw new ApiError(0, '서버에 닿지 않습니다'); });
    },
    // ⊕ GET /v0/boards → {boards:[{address,url,unread?}]}. 없으면(404/405) null → 설정 목록
    boards: function () {
      // ?reader=나&user=1: 서버가 게시판마다 「내가 안 읽은 수」와 내 게시판(user)까지 준다 → 요청 1개(통합 F 검토)
      return real.req('GET', '/v0/boards?reader=' + encodeURIComponent(ME) + '&user=1').then(function (r) {
        var list = pickList(r, ['boards', 'items', 'data']);
        if (!list.length) return null;
        return list.map(function (b) {
          return typeof b === 'string' ? { address: b } : { address: b.address || b.addr || b.id || b.name, unread: b.unread, last: b.last_activity };
        });
      }).catch(function (e) {
        if (e instanceof ApiError && (e.status === 404 || e.status === 405 || e.status === 501)) return null;
        throw e;
      });
    },
    // 커서(seq 문자열)·has_more 를 따라 다 모은다. addr 가 null 이면 관리자 전체 목록 ⊕ GET /v0/letters
    letters: function (addr, state, since, reader) {
      var all = [], seen = {}, pages = 0;
      var path = addr == null ? '/v0/letters' : '/v0/boards/' + boardPath(addr) + '/letters';
      function page(cursor) {
        var q = ['limit=500'];
        if (cursor) q.push('since=' + encodeURIComponent(cursor));
        if (state) q.push('state=' + state);
        if (reader) q.push('reader=' + encodeURIComponent(reader));
        return real.req('GET', path + '?' + q.join('&')).then(function (r) {
          var list = pickList(r, ['letters', 'items', 'data']), fresh = 0;
          for (var i = 0; i < list.length; i++) {
            var l = list[i];
            if (l && l.id && !seen[l.id]) { seen[l.id] = 1; all.push(normLetter(l)); fresh++; }
          }
          var next = r && !Array.isArray(r) ? r.next_cursor : null;
          var more = r && r.has_more === true || (r && r.has_more === undefined && next && next !== cursor && fresh > 0);
          pages++;
          if (more && next && next !== cursor && pages < 100) return page(next);
          return all;
        });
      }
      return page(since || null);
    },
    letter: function (id) {
      return real.req('GET', '/v0/letters/' + encodeURIComponent(id)).then(function (r) {
        return normLetter(r && r.letter ? r.letter : r);
      });
    },
    ack: function (id) { return real.req('POST', '/v0/letters/' + encodeURIComponent(id) + '/ack', {}); },
    post: function (l) { return real.req('POST', '/v0/letters', l); },
    health: function () { return real.req('GET', '/v0/health'); }
  };

  // ───────── 가짜 API (web/mock/ 또는 생성) — 서버 응답 모양을 그대로 흉내 ─────────
  var mock = {
    _data: null,
    load: function () {
      if (mock._data) return Promise.resolve(mock._data);
      var p = settings.mock === 'big' ? Promise.resolve(bigMock()) : Promise.all([
        fetch('mock/boards.json').then(function (r) { return r.json(); }),
        fetch('mock/letters.json').then(function (r) { return r.json(); })
      ]).then(function (x) { return { boards: x[0], letters: x[1] }; });
      return p.then(function (d) { mock._data = d; return d; });
    },
    delay: function (v) { return new Promise(function (ok) { setTimeout(function () { ok(v); }, settings.mock === 'big' ? 5 : 120); }); },
    all: function () {
      return mock.load().then(function (d) {
        var sent = store.get('mock.sent', []), extra = store.get('mock.acks', {});
        if (!mock._merged || mock._mergedN !== sent.length + ':' + Object.keys(extra).length) {
          mock._merged = d.letters.concat(sent).map(function (l) {
            l = normLetter(l);
            var e = extra[l.id];
            if (e) Object.keys(e).forEach(function (b) {
              if (!l.acks.some(function (a) { return a.board === b; })) l.acks = l.acks.concat([{ board: b, acked_at: e[b] }]);
            });
            return l;
          });
          mock._mergedN = sent.length + ':' + Object.keys(extra).length;
        }
        return mock._merged;
      });
    },
    // 서버 규칙 흉내: to(접두어 없는 이름 포함)·cc·방송(내가 보낸 방송 제외)
    inBoard: function (l, addr) {
      var stem = addr.split(':').slice(1).join(':');
      if (l.to.indexOf(addr) !== -1 || (stem && l.to.indexOf(stem) !== -1)) return 'to';
      if (l.cc.indexOf(addr) !== -1) return 'cc';
      if (l.to.indexOf('all') !== -1 && l.from !== addr) return 'all';
      return null;
    },
    boards: function () {
      return mock.load().then(function (d) { return mock.delay(d.boards.map(function (a) { return { address: a }; })); });
    },
    letters: function (addr, state, since, reader) {
      return mock.all().then(function (ls) {
        var out = [];
        for (var i = +(since || 0); i < ls.length; i++) {
          var l = ls[i];
          if (addr == null) { out.push(l); continue; }
          var why = mock.inBoard(l, addr);
          if (!why) continue;
          var a = l.acks.filter(function (x) { return x.board === (reader || addr); })[0];
          if (state === 'unread' && a) continue;
          out.push(Object.assign({}, l, { why: [why], acked_at: a ? a.acked_at : null }));
        }
        return mock.delay(out);
      });
    },
    letter: function (id) {
      return mock.all().then(function (ls) {
        var l = ls.filter(function (x) { return x.id === id; })[0];
        if (!l) throw new ApiError(404, '편지가 없습니다');
        return mock.delay(l);
      });
    },
    ack: function (id) {
      var acks = store.get('mock.acks', {});
      acks[id] = acks[id] || {};
      if (!acks[id][ME]) acks[id][ME] = new Date().toISOString();
      store.set('mock.acks', acks);
      return mock.delay({ id: id, board: ME, acked: true, acked_at: acks[id][ME] });
    },
    post: function (l) {
      var sent = store.get('mock.sent', []);
      var dup = sent.filter(function (x) { return x.id === l.id; })[0];
      if (dup) return mock.delay({ id: dup.id, created_at: dup.created_at, duplicate: true });
      var rec = Object.assign({}, l, { created_at: new Date().toISOString(), acks: [] });
      sent.push(rec); store.set('mock.sent', sent);
      return mock.delay({ id: rec.id, created_at: rec.created_at, duplicate: false });
    },
    health: function () { return mock.all().then(function (ls) { return mock.delay({ ok: true, api: 'v0', version: 'mock', letters: ls.length, cursor: String(ls.length) }); }); },
    reset: function () { store.del('mock.sent'); store.del('mock.acks'); mock._merged = null; }
  };

  // 속도 시험용: 게시판 80개, 편지 N통(기본 80×150=12,000). 같은 씨앗이면 같은 데이터.
  function bigMock() {
    var nb = +(location.search.match(/[?&]boards=(\d+)/) || [0, 80])[1];
    var per = +(location.search.match(/[?&]per=(\d+)/) || [0, 150])[1];
    var seed = 7; function rnd() { seed = (seed * 1103515245 + 12345) & 0x7fffffff; return seed / 0x7fffffff; }
    var boards = [];
    for (var i = 0; i < nb; i++) boards.push((i % 3 ? 'proj:' : 'role:') + 'staff-' + String(i + 1).padStart(2, '0'));
    var letters = [], t0 = Date.parse('2026-10-20T09:00:00+09:00'), n = nb * per;
    var imp = ['high', 'medium', 'medium', 'low', ''];
    for (var k = 0; k < n; k++) {
      var from = boards[Math.floor(rnd() * nb)], to = boards[Math.floor(rnd() * nb)];
      var t = new Date(t0 + k * Math.floor(1300000000 / n));
      var p = seoulParts(t), id = p.year + p.month + p.day + '-' + p.hour + p.minute + p.second + '_' + slug(from) + '_' + String(k).padStart(6, '0');
      var acks = [];
      if (rnd() < 0.85) acks.push({ board: to, acked_at: new Date(t.getTime() + 60000).toISOString() });
      if (rnd() < 0.7) acks.push({ board: ME, acked_at: new Date(t.getTime() + 120000).toISOString() });
      letters.push({
        id: id, seq: k + 1, from: from, to: rnd() < 0.02 ? ['all'] : [to], cc: rnd() < 0.2 ? [boards[Math.floor(rnd() * nb)]] : [],
        subject: '작업 ' + (k + 1) + ' — ' + ['재장전 확인', '지연 측정', '백업 복원', '사본 대조', '설치 기록', '폴백 훈련'][k % 6],
        body_md: '# 작업 ' + (k + 1) + '\n\n| 항목 | 값 |\n|---|---|\n| 지연 | ' + (rnd() * 9).toFixed(1) + '초 |\n| 누락 | 0 |\n\n- 확인 ' + k + '\n- `inbox.py` 연동\n\n' + 'ㅁ'.repeat(200),
        impact: imp[k % 5], for_program: 'teams', created_at: t.toISOString(), acks: acks
      });
    }
    return { boards: boards, letters: letters };
  }

  function api() { return settings.mock ? mock : real; }
  function cacheKey(k) { return (settings.mock ? 'mockcache.' : 'cache.') + k; }

  // 네트워크 실패 시 마지막 저장본으로 대체 → {data, stale, savedAt}
  function cached(key, fetcher, slim) {
    return fetcher().then(function (data) {
      store.set(cacheKey(key), { at: Date.now(), data: slim ? slim(data) : data });
      return { data: data, stale: false };
    }).catch(function (e) {
      if (isRetryErr(e)) {
        var c = store.get(cacheKey(key));
        if (c) return { data: c.data, stale: true, savedAt: c.at };
      }
      throw e;
    });
  }

  // ───────── 보낼 편지함(오프라인 대기열) ─────────
  // 항목: {kind:'letter', body:{id…}} | {kind:'ack', id}. 키(종류+id)가 같으면 한 번만 넣는다.
  // - 보낸 항목은 그때그때 하나씩 지운다(보내는 사이에 새로 쌓인 항목을 덮어쓰지 않게).
  // - 창이 둘(사파리·홈 화면 앱)이어도 한쪽만 보내도록 localStorage 잠금. 같은 id 재전송은 서버가 어차피 무시(멱등).
  // - 서버가 받아 주지 않는 편지(4xx)는 버리지 않고 「실패」로 옮겨 다시 쓸 수 있게 둔다.
  var TAB = Math.random().toString(36).slice(2);
  function itemKey(it) { return it.kind + ':' + (it.kind === 'ack' ? it.id : it.body && it.body.id); }
  var outbox = {
    list: function () { return store.get(cacheKey('outbox'), []); },
    save: function (l) { return store.set(cacheKey('outbox'), l); },
    failed: function () { return store.get(cacheKey('outbox.failed'), []); },
    add: function (item) {
      var l = outbox.list(), k = itemKey(item);
      if (l.some(function (x) { return itemKey(x) === k; })) return true;
      item.at = Date.now(); l.push(item);
      return outbox.save(l);
    },
    remove: function (k) { outbox.save(outbox.list().filter(function (x) { return itemKey(x) !== k; })); },
    update: function (it) { var k = itemKey(it); outbox.save(outbox.list().map(function (x) { return itemKey(x) === k ? it : x; })); },
    fail: function (it, msg) {
      outbox.remove(itemKey(it));
      if (it.kind !== 'letter') return;
      var f = outbox.failed().filter(function (x) { return itemKey(x.item) !== itemKey(it); });
      f.push({ item: it, error: msg, at: Date.now() }); store.set(cacheKey('outbox.failed'), f);
    },
    dropFailed: function (k) { store.set(cacheKey('outbox.failed'), outbox.failed().filter(function (x) { return itemKey(x.item) !== k; })); },
    lock: function () {
      var l = store.get(cacheKey('outbox.lock'), null), now = Date.now();
      if (l && l.tab !== TAB && l.until > now) return false;
      store.set(cacheKey('outbox.lock'), { tab: TAB, until: now + 20000 });
      return true;
    },
    unlock: function () { var l = store.get(cacheKey('outbox.lock'), null); if (l && l.tab === TAB) store.del(cacheKey('outbox.lock')); },
    flushing: null,
    flush: function () {
      if (outbox.flushing) return outbox.flushing;
      if (!loggedIn() || !outbox.list().length || !outbox.lock()) return Promise.resolve(0);
      var done = 0, failed = 0;
      function next() {
        var it = outbox.list()[0];               // 늘 저장소의 맨 앞을 다시 읽는다
        if (!it) return Promise.resolve();
        outbox.lock();                           // 잠금 연장
        var call = it.kind === 'ack' ? api().ack(it.id) : api().post(it.body);
        return call.then(function () { outbox.remove(itemKey(it)); done++; return next(); }, function (e) {
          if (isNetErr(e) || e.status === 401 || e.status === 408 || e.status === 429) return; // 나중에 다시(순서 유지)
          if (e.status >= 500) {
            // 같은 항목이 서버 오류를 거듭 받으면 뒤 항목을 막지 않게 실패로 옮긴다
            it.tries = (it.tries || 0) + 1;
            if (it.tries < 3) { outbox.update(it); return; }
          }
          if (it.kind === 'ack') {
            outbox.remove(itemKey(it));
            if (e.status !== 404) { delete ackedLocal[it.id]; store.set(cacheKey('acked'), ackedLocal); failed++; } // 화면의 「읽음」도 되돌린다
            return next();
          }
          outbox.fail(it, e.message); failed++; return next();
        });
      }
      outbox.flushing = next().then(function () {
        outbox.unlock(); outbox.flushing = null;
        if (done) toast('대기 중이던 ' + done + '건을 보냈습니다');
        if (failed) toast('보내지 못한 것 ' + failed + '건 — 설정 → 보낼 편지함을 보세요');
        return done;
      }, function () { outbox.unlock(); outbox.flushing = null; return done; });
      return outbox.flushing;
    }
  };

  var ackedLocal = store.get(cacheKey('acked'), {});
  function markAcked(id) { ackedLocal[id] = Date.now(); store.set(cacheKey('acked'), ackedLocal); }

  // ───────── 글씨 크기(접근성) ─────────
  // 아이폰 「텍스트 크기」(Dynamic Type)를 -apple-system-body 로 받고, 그 위에 앱 안 배율을 곱한다.
  var baseFont = null;
  function applyFont() {
    var html = document.documentElement;
    if (baseFont == null) { html.style.fontSize = ''; baseFont = parseFloat(getComputedStyle(html).fontSize) || 16; }
    html.style.fontSize = (baseFont * (+settings.fontScale || 1)) + 'px';
  }

  // ───────── 화면 공통 ─────────
  var view = $('#view'), titleEl = $('#title');
  var timer = null, current = null;

  function setBar(opts) {
    titleEl.innerHTML = esc(opts.title || '편지함') + (settings.mock ? '<span class="badge-mock">가짜</span>' : '');
    document.title = (opts.title || '편지함') + ' · 게시판 편지함';
    $('#back').hidden = !opts.back;
    $('#refresh').hidden = !opts.refresh;
    $('#settings-btn').hidden = !opts.settings;
    $('#fab').hidden = !opts.fab;
  }
  function banner(text) {
    var b = $('#banner');
    if (!text) { b.hidden = true; b.textContent = ''; return; }
    b.textContent = text; b.hidden = false;
  }
  function staleBanner(r) {
    if (r && r.stale) banner('오프라인 — ' + fmtTime(new Date(r.savedAt)) + ' 에 받아 둔 마지막 목록입니다.');
    else if (!navigator.onLine) banner('오프라인입니다.');
    else banner(null);
  }
  var toastTimer;
  function toast(msg) {
    var t = $('#toast'); t.textContent = msg; t.hidden = false;
    clearTimeout(toastTimer); toastTimer = setTimeout(function () { t.hidden = true; }, 2800);
  }
  function loading() { view.innerHTML = '<div class="spinner">불러오는 중…</div>'; }
  function errFor(seq) { return function (e) { if (seq === routeSeq) showError(e); }; } // 다른 화면으로 옮겨 갔으면 무시
  function showError(e) {
    if (e instanceof ApiError && e.status === 401) {
      toast('토큰이 맞지 않습니다. 다시 입력하세요.');
      go('#/login'); return;
    }
    view.innerHTML = '<div class="empty">불러오지 못했습니다<br><span class="small">' + esc(e.message || String(e)) +
      '</span><br><br><button class="btn" type="button" data-act="retry">다시 시도</button></div>';
    view.querySelector('[data-act=retry]').onclick = route;
  }
  function go(hash) { if (location.hash === hash) route(); else location.hash = hash; }
  function impactTag(v) {
    if (!v) return '';
    var cls = /high|높/.test(v) ? 'high' : /med|중/.test(v) ? 'medium' : 'low';
    return '<span class="tag ' + cls + '">' + esc(v) + '</span>';
  }
  function perf(label, t0) {
    var ms = Math.round(performance.now() - t0);
    (window.BoardMail.perf = window.BoardMail.perf || []).push({ label: label, ms: ms });
    return ms;
  }

  // ───────── 화면: 로그인 ─────────
  function vLogin() {
    setBar({ title: '편지함 열기' });
    banner(null);
    view.innerHTML =
      '<form class="card" id="f">' +
      '<label class="field"><span>관리자 토큰</span>' +
      '<input name="token" type="password" autocomplete="current-password" autocapitalize="off" spellcheck="false" required placeholder="bmt_… 붙여넣기" value="' + esc(settings.token || '') + '">' +
      '<div class="hint">이 폰의 브라우저 저장소에만 보관됩니다. 편지 본문에 넣지 마세요.</div></label>' +
      '<label class="field"><span>API 주소 (비우면 이 서버)</span>' +
      '<input name="base" type="url" inputmode="url" autocapitalize="off" spellcheck="false" placeholder="예: http://dev1:8787" value="' + esc(settings.base || '') + '"></label>' +
      '<button class="btn primary block" type="submit">열기</button>' +
      '<p class="err" id="err" hidden></p>' +
      '</form>' +
      '<div class="card"><p class="small muted" style="margin:0 0 10px">서버 없이 화면만 보려면:</p>' +
      '<button class="btn block" type="button" id="mock">가짜 데이터로 보기</button></div>';
    $('#f').onsubmit = function (ev) {
      ev.preventDefault();
      var f = ev.target, btn = f.querySelector('button[type=submit]');
      // 확인될 때까지 settings 를 건드리지 않는다(틀린 토큰이 다른 저장에 섞여 들어가 맞는 토큰을 덮지 않게)
      var tok = f.token.value.replace(/^\s*(Bearer\s+)?/i, '').trim(), base = f.base.value.trim();
      btn.disabled = true; btn.textContent = '확인 중…';
      function accept(msg, delay, verified) {
        var prevSaved = store.get('settings', {}).token;
        settings.token = tok; settings.base = base; settings.mock = false;
        var err = $('#err');
        // 확인 못 한 토큰이 이미 저장된 (다른) 토큰을 덮지 않게: 메모리에서만 쓰고, 첫 요청이 성공하면 그때 저장
        unverifiedToken = !verified && !!prevSaved && prevSaved !== tok;
        if (unverifiedToken) { err.hidden = false; err.textContent = (msg ? msg + ' ' : '') + '서버가 확인해 줄 때까지 이전 토큰을 지우지 않습니다.'; setTimeout(function () { go('#/'); }, delay || 1500); return; }
        if (!saveSettings()) { err.hidden = false; err.textContent = '이 브라우저에 저장하지 못했습니다(저장 공간·개인 정보 보호 모드). 이번 실행 동안만 씁니다.'; delay = 1800; }
        else if (msg) { err.hidden = false; err.textContent = msg; }
        if (navigator.storage && navigator.storage.persist) navigator.storage.persist().catch(function () {});
        setTimeout(function () { go('#/'); }, delay || 0);
      }
      // 토큰 확인: 관리자 전용인 내 게시판(user)을 한 번 불러 본다
      real.req('GET', '/v0/boards/' + boardPath(ME) + '/letters?limit=1', undefined, { token: tok, base: base }).then(function () { accept(null, 0, true); }, function (e) {
        btn.disabled = false; btn.textContent = '열기';
        var err = $('#err'); err.hidden = false;
        if (e.status === 401) err.textContent = '토큰이 맞지 않습니다.';
        else if (e.status === 403) err.textContent = '관리자 토큰이 아닙니다(게시판 토큰은 폰 웹에 못 씁니다).';
        else if (e.status === 0) accept('서버에 닿지 않습니다. 저장하고 마지막 목록으로 엽니다.', 900);
        else accept('확인 실패: ' + e.message + ' — 저장은 했습니다.', 1200);
      });
    };
    $('#mock').onclick = function () { settings.mock = '1'; saveSettings(); go('#/'); };
  }

  // ───────── 화면: 게시판 목록 ─────────
  var boardQuery = '', boardOnlyPending = false, boardSort = 'name'; // 찾기 · 「안 읽음 있는 것만」 · 정렬
  function vBoards() {
    setBar({ title: '게시판', refresh: true, settings: true, fab: true });
    var t0 = performance.now(), my = routeSeq;
    var prev = store.get(cacheKey('boards'));
    var counts = {}; (prev && prev.data || []).forEach(function (b) { counts[b.address] = b; });
    var bs = null, finished = 0;

    var liMap = {};
    // 구조는 한 번 그리고, 찾기·거르기는 줄을 숨기기만 한다(80곳도 글자 칠 때마다 즉시), 수가 오면 그 줄만 고친다
    function sorted() {
      var l = bs.slice();
      if (boardSort === 'unread') l.sort(function (x, y) {
        if (x.address === ME) return -1; if (y.address === ME) return 1;
        var cx = counts[x.address], cy = counts[y.address];
        return ((cy && cy.unread) || 0) - ((cx && cx.unread) || 0) || (x.address < y.address ? -1 : 1);
      });
      return l;
    }
    function draw() {
      if (current !== 'boards') return;
      var focus = document.activeElement && document.activeElement.id === 'bq', sel = focus ? $('#bq').selectionStart : 0;
      view.innerHTML =
        '<div class="toolbar"><input type="search" id="bq" placeholder="게시판 ' + bs.length + '곳에서 찾기" value="' + esc(boardQuery) + '" autocapitalize="off" autocorrect="off" spellcheck="false" enterkeyhint="search" aria-label="게시판 찾기">' +
        '<label class="chk"><input type="checkbox" id="bp"' + (boardOnlyPending ? ' checked' : '') + '> 안 읽음 있는 것만</label>' +
        '<select id="bs" aria-label="정렬"><option value="name"' + (boardSort === 'name' ? ' selected' : '') + '>이름순</option><option value="unread"' + (boardSort === 'unread' ? ' selected' : '') + '>안 읽음 많은 순</option></select></div>' +
        '<div class="section-h" id="bhead"></div>' +
        '<ul class="list"><li><a class="row" href="#/all"><div class="main"><div class="t">전체 편지 · 검색</div><div class="s">모든 게시판의 편지를 한곳에서</div></div><span class="chev">›</span></a></li></ul><div style="height:12px"></div>' +
        '<div class="empty" id="bempty" hidden></div>' +
        '<ul class="list" id="blist">' + sorted().map(function (b) { return '<li data-a="' + esc(b.address) + '">' + rowInner(b) + '</li>'; }).join('') + '</ul>';
      liMap = {};
      $$('#blist > li').forEach(function (li) { liMap[li.getAttribute('data-a')] = li; });
      var inp = $('#bq');
      inp.oninput = function () { boardQuery = inp.value; applyFilter(); };
      if (focus) { inp.focus(); try { inp.setSelectionRange(sel, sel); } catch (e) {} }
      $('#bp').onchange = function () { boardOnlyPending = this.checked; applyFilter(); };
      $('#bs').onchange = function () { boardSort = this.value; draw(); };
      applyFilter();
    }
    function applyFilter() {
      var q = boardQuery.trim().toLowerCase(), shown = 0;
      bs.forEach(function (b) {
        var li = liMap[b.address]; if (!li) return;
        var c = counts[b.address];
        var vis = (!q || b.address.toLowerCase().indexOf(q) !== -1) && (!boardOnlyPending || !!(c && c.unread));
        li.hidden = !vis; if (vis) shown++;
      });
      var em = $('#bempty');
      em.hidden = shown > 0; em.textContent = bs.length ? '맞는 게시판이 없습니다' : '게시판이 없습니다. 설정에서 주소를 넣으세요.';
      $('#blist').hidden = !shown;
      header(shown);
    }
    function header(shown) {
      var h = $('#bhead'); if (!h) return;
      var total = 0; bs.forEach(function (b) { var c = counts[b.address]; total += c && c.unread || 0; });
      var ob = outbox.list().length;
      if (shown == null) shown = $$('#blist > li:not([hidden])').length;
      h.textContent = '게시판 ' + (shown === bs.length ? bs.length + '곳' : shown + '/' + bs.length + '곳') + ' · 안 읽음 모두 ' + total + '통' +
        (finished < bs.length ? ' (세는 중 ' + finished + '/' + bs.length + ')' : '') + (ob ? ' · 보낼 편지함 ' + ob + '건 대기' : '');
    }
    function updateRow(addr) {
      var li = liMap[addr]; if (!li || current !== 'boards') return;
      li.innerHTML = rowInner({ address: addr });
      if (boardOnlyPending) applyFilter(); else header();
    }
    function rowInner(b) {
      var c = counts[b.address] || {}, n = c.unread;
      var badge = c.error ? '<span class="small muted">오류</span>' : n == null ? '<span class="count zero">…</span>'
        : '<span class="count' + (n ? '' : ' zero') + '" aria-label="안 읽음 ' + n + '통">' + n + '</span>';
      return '<a class="row" href="#/b/' + encodeURIComponent(b.address) + '">' +
        '<div class="main"><div class="t">' + esc(b.address) + (b.address === ME ? ' <span class="small muted">(내 앞)</span>' : '') + '</div>' +
        (c.error ? '<div class="s">' + esc(c.error) + '</div>' : (c.latest ? '<div class="s">최근 안 읽음 ' + esc(fmtTime(new Date(c.latest))) + '</div>'
          : (c.last ? '<div class="s">최근 ' + esc(fmtTime(new Date(c.last))) + '</div>' : ''))) +
        '</div>' + badge + '<span class="chev">›</span></a>';
    }

    if (prev && prev.data) { bs = prev.data.map(function (b) { return { address: b.address }; }); draw(); }
    else loading();

    api().boards().then(function (list) {
      list = list && list.length ? list : settings.boards.map(function (a) { return { address: a }; });
      // 내 앞(user)은 맨 위에 늘 둔다
      var mine = list.filter(function (b) { return b.address === ME; })[0] || { address: ME };   // 서버가 준 unread 를 살린다
      list = [mine].concat(list.filter(function (b) { return b.address && b.address !== ME; }));
      list.sort(function (a, b) { return a.address === ME ? -1 : b.address === ME ? 1 : a.address < b.address ? -1 : 1; });
      bs = list; finished = 0;
      list.forEach(function (b) { if (typeof b.unread === 'number') { counts[b.address] = { address: b.address, unread: b.unread, last: b.last }; finished++; } });
      draw();
      var need = list.filter(function (b) { return typeof b.unread !== 'number'; });
      return pool(need, 8, function (b) {
        // 내가(user) 안 읽은 것: 서버 ⊕ reader=user. 그걸 모르는 서버여도 acks 로 한 번 더 거른다.
        return api().letters(b.address, 'unread', null, ME).then(function (ls) {
          var n = 0, latest = null;
          for (var i = 0; i < ls.length; i++) {
            if (mineRead(ls[i])) continue;
            n++; var d = letterDate(ls[i]); if (d && (!latest || d > latest)) latest = d;
          }
          counts[b.address] = { address: b.address, unread: n, latest: latest ? latest.getTime() : null };
        }, function (e) {
          if (isRetryErr(e)) throw e;
          counts[b.address] = { address: b.address, unread: null, error: e.message };
        }).then(function () { finished++; updateRow(b.address); });
      }).then(function (res) {
        var net = res.filter(function (x) { return x && x.error; });
        if (net.length === need.length && need.length) throw net[0].error;
        store.set(cacheKey('boards'), { at: Date.now(), data: bs.map(function (b) { return counts[b.address] || { address: b.address }; }) });
        banner(null);
        perf('boards', t0);
        if (boardSort === 'unread') draw(); else header();
      });
    }).catch(function (e) {
      if (my !== routeSeq) return;
      if (isRetryErr(e) && prev) { staleBanner({ stale: true, savedAt: prev.at }); finished = bs.length; header(); return; }
      showError(e);
    });
  }

  // ───────── 화면: 편지 목록 (게시판 하나 또는 전체) ─────────
  var listState = {}; // 게시판별 {f, q, from}
  var PAGE = 150;
  var RECENT = 2000;        // 「전체 편지」는 처음에 최근 이만큼만 받는다(1만 통이면 수십 MB)
  var allFull = false;      // 「더 오래된 편지 불러오기」를 눌렀나
  function vLetters(addr) {
    var all = addr == null, key = all ? '*' : addr;
    setBar({ title: all ? '전체 편지' : addr, back: true, refresh: true, fab: true });
    var t0 = performance.now();
    loading();
    cached(all ? 'list.*' : 'letters.' + addr, function () {
      var src = !all ? api().letters(addr, null) : allFull ? api().letters(null, null) :
        api().health().then(function (h) {
          var cur = parseInt(h && h.cursor, 10);
          var from = cur > RECENT ? String(cur - RECENT) : null;
          return api().letters(null, null, from).then(function (ls) { ls.partial = !!from; return ls; });
        }, function () { return api().letters(null, null); });
      return src.then(function (ls) {
        var partial = ls.partial;
        var rows = ls.map(function (l) {
          return {
            id: l.id, from: l.from, to: l.to, cc: l.cc, subject: l.subject, impact: l.impact, created_at: l.created_at,
            acks: l.acks.filter(function (a) { return a.board === ME; }), pending: !all && addr !== ME && !l.acked_at,
            status: String((l.meta && l.meta.status) || l.status || ''),
            preview: previewText(l), body: String(l.body_md || '')
          };
        });
        if (partial) rows.partial = true;
        return rows;
      });
    }, function (rows) {
      // 오프라인 저장본에는 본문 전체를 넣지 않고(용량) 최근 500통만. 미리보기로 검색은 된다.
      return rows.slice().sort(function (a, b) { return (letterDate(b) || 0) - (letterDate(a) || 0); }).slice(0, 500)
        .map(function (r) { var c = Object.assign({}, r); delete c.body; return c; });
    }).then(function (r) {
      if (current !== 'letters:' + key) return;
      staleBanner(r);
      var ls = r.data;
      ls.forEach(function (l) {
        l.unread = !mineRead(l); l._d = letterDate(l); l._t = l._d ? l._d.getTime() : 0;
        l._hay = (l.subject + '\n' + (l.from || '') + '\n' + (l.to || []).join(' ') + '\n' + (l.body || l.preview || '')).toLowerCase();
      });
      ls.sort(function (a, b) { return b._t - a._t || (a.id < b.id ? 1 : -1); });
      var nUnread = 0, nPending = 0, senders = {};
      var statuses = {}, impacts = {};
      ls.forEach(function (l) {
        if (l.unread) nUnread++; if (l.pending) nPending++;
        senders[l.from || ''] = (senders[l.from || ''] || 0) + 1;
        if (l.status) statuses[l.status] = (statuses[l.status] || 0) + 1;
        impacts[l.impact || ''] = (impacts[l.impact || ''] || 0) + 1;
      });
      var st = listState[key] || (listState[key] = { f: nUnread ? 'unread' : 'all', q: '', from: '', status: '', impact: '' });
      var limit = PAGE;

      function filtered() {
        var q = st.q.trim().toLowerCase().split(/\s+/).filter(Boolean);
        return ls.filter(function (l) {
          if (st.f === 'unread' && !l.unread) return false;
          if (st.f === 'pending' && !l.pending) return false;
          if (st.from && l.from !== st.from) return false;
          if (st.status && l.status !== st.status) return false;
          if (st.impact && (st.impact === '-' ? !!l.impact : l.impact !== st.impact)) return false;
          for (var i = 0; i < q.length; i++) if (l._hay.indexOf(q[i]) === -1) return false;
          return true;
        });
      }
      function rowHtml(l) {
        return '<li><a class="row ' + (l.unread ? 'unread' : 'read') + '" href="#/l/' + encodeURIComponent(l.id) + '?b=' + (all ? '*' : encodeURIComponent(addr)) + '">' +
          '<span class="dot" aria-label="' + (l.unread ? '안 읽음' : '읽음') + '"></span><div class="main">' +
          '<div class="t">' + MD.inline(l.subject) + '</div>' +
          '<div class="s">' + esc(l.from || '') + (all ? ' → ' + esc((l.to || []).join(', ')) : '') + ' · ' + esc(fmtTime(l._d)) +
          (l.impact ? ' ' + impactTag(l.impact) : '') + (l.pending ? ' <span class="tag pend">미처리</span>' : '') + (l.status ? ' <span class="tag st">' + esc(l.status) + '</span>' : '') + '</div>' +
          (l.preview ? '<div class="s">' + esc(l.preview) + '</div>' : '') +
          '</div><span class="chev">›</span></a></li>';
      }
      function drawList() {
        var shown = filtered();
        var box = $('#llist');
        if (!box || current !== 'letters:' + key) return; // 늦게 도는 검색(디바운스)이 다른 화면을 건드리지 않게
        box.innerHTML = shown.length ? '<ul class="list">' + shown.slice(0, limit).map(rowHtml).join('') + '</ul>' +
          (shown.length > limit ? '<div class="actions"><button class="btn block" type="button" id="more">더 보기 (' + (shown.length - limit) + '통 남음)</button></div>' : '')
          : '<div class="empty">' + (st.q || st.from || st.status || st.impact ? '찾는 편지가 없습니다' : st.f === 'unread' ? '안 읽은 편지가 없습니다 ✓' : st.f === 'pending' ? '미처리 편지가 없습니다 ✓' : '편지가 없습니다') + '</div>';
        $('#lcount').textContent = shown.length + '통';
        var m = $('#more');
        if (m) m.onclick = function () {
          // 이미 그린 줄은 그대로 두고 뒤에 붙인다
          var ul = box.querySelector('ul.list');
          ul.insertAdjacentHTML('beforeend', shown.slice(limit, limit + PAGE).map(rowHtml).join(''));
          limit += PAGE;
          if (shown.length > limit) m.textContent = '더 보기 (' + (shown.length - limit) + '통 남음)';
          else m.parentNode.remove();
        };
      }
      var segs = [['unread', '안 읽음 ' + nUnread]];
      if (!all && addr !== ME) segs.push(['pending', '미처리 ' + nPending]);
      segs.push(['all', '전체 ' + ls.length]);
      var senderOpts = Object.keys(senders).sort().map(function (s) {
        return '<option value="' + esc(s) + '"' + (st.from === s ? ' selected' : '') + '>' + esc(s || '(없음)') + ' (' + senders[s] + ')</option>';
      }).join('');
      view.innerHTML =
        '<div class="seg" role="group" aria-label="거르기">' + segs.map(function (s) {
          return '<button type="button" data-f="' + s[0] + '" aria-pressed="' + (st.f === s[0]) + '">' + s[1] + '</button>';
        }).join('') + '</div>' +
        '<div class="toolbar">' +
        '<input type="search" id="lq" placeholder="제목·본문·보낸이 검색" value="' + esc(st.q) + '" aria-label="편지 검색">' +
        '<select id="lf" aria-label="보낸이"><option value="">보낸이 전체</option>' + senderOpts + '</select>' +
        '<select id="li" aria-label="중요도"><option value="">중요도 전체</option>' + ['high', 'medium', 'low', ''].filter(function (x) { return impacts[x]; }).map(function (x) {
          return '<option value="' + (x || '-') + '"' + (st.impact === (x || '-') ? ' selected' : '') + '>' + (x || '(없음)') + ' (' + impacts[x] + ')</option>';
        }).join('') + '</select>' +
        (Object.keys(statuses).length ? '<select id="ls" aria-label="상태"><option value="">상태 전체</option>' + Object.keys(statuses).sort().map(function (x) {
          return '<option value="' + esc(x) + '"' + (st.status === x ? ' selected' : '') + '>' + esc(x) + ' (' + statuses[x] + ')</option>';
        }).join('') + '</select>' : '') +
        (st.q || st.from || st.status || st.impact ? '<button class="btn" type="button" id="lclear">거르기 풀기</button>' : '') + '</div>' +
        '<div class="section-h" id="lcount"></div><div id="llist"></div>' +
        (r.data.partial && !r.stale ? '<div class="actions"><button class="btn block" type="button" id="older">더 오래된 편지 불러오기 (지금은 최근 ' + ls.length + '통)</button></div>' : '');
      $$('[data-f]').forEach(function (b) {
        b.onclick = function () {
          st.f = b.getAttribute('data-f'); limit = PAGE;
          $$('[data-f]').forEach(function (x) { x.setAttribute('aria-pressed', x === b); });
          drawList();
        };
      });
      $('#lq').oninput = debounce(function () { st.q = this.value; limit = PAGE; drawList(); }.bind($('#lq')), 150);
      $('#lf').onchange = function () { st.from = this.value; limit = PAGE; drawList(); };
      $('#li').onchange = function () { st.impact = this.value; limit = PAGE; drawList(); };
      var lsS = $('#ls'); if (lsS) lsS.onchange = function () { st.status = this.value; limit = PAGE; drawList(); };
      var lc = $('#lclear'); if (lc) lc.onclick = function () { st.q = st.from = st.status = st.impact = ''; route(); };
      var ol = $('#older'); if (ol) ol.onclick = function () { allFull = true; ol.disabled = true; ol.textContent = '불러오는 중…'; route(); };
      drawList();
      perf(all ? 'list:*' : 'list:' + addr, t0);
    }).catch(errFor(routeSeq));
  }

  // ───────── 화면: 편지 본문 ─────────
  function vLetter(id, addr) {
    setBar({ title: '편지', back: true, refresh: true });
    var my = routeSeq;
    loading();
    cached('letter.' + id, function () { return api().letter(id); }).then(function (r) {
      if (current !== 'letter:' + id) return;
      staleBanner(r);
      var l = normLetter(r.data);
      var read = mineRead(l);
      var row = function (k, v) { return v ? '<dt>' + k + '</dt><dd>' + v + '</dd>' : ''; };
      var ackList = l.acks.map(function (a) { return esc(a.board === ME ? '나' : a.board) + ' ' + esc(fmtTime(new Date(a.acked_at))); }).join('<br>');
      view.innerHTML =
        '<div class="letter-head"><h2>' + MD.inline(l.subject) + '</h2><dl class="meta">' +
        row('보낸이', esc(l.from || '')) +
        row('받는이', esc(l.to.join(', '))) +
        row('참조', esc(l.cc.join(', '))) +
        row('중요도', impactTag(l.impact)) +
        row('프로그램', esc(l.for_program || '')) +
        row('보낸 때', esc(fmtTime(letterDate(l), true))) +
        row('확인', ackList || '<span class="muted">아직 아무도</span>') +
        row('가림', l.masked_count ? esc(l.masked_count + '곳') : '') +
        row('id', '<code>' + esc(l.id) + '</code>') +
        '</dl></div>' +
        '<div class="actions">' +
        '<button class="btn ' + (read ? 'ok' : 'primary') + '" type="button" id="ack"' + (read ? ' disabled' : '') + '>' + (read ? '✓ 읽음' : '확인(읽음)') + '</button>' +
        '<a class="btn" href="#/new?reply=' + encodeURIComponent(id) + (addr ? '&b=' + encodeURIComponent(addr) : '') + '">답장</a>' +
        '</div>' +
        '<article class="md">' + MD.render(l.body_md) + '</article>' +
        (read ? '' : '<div class="actions"><button class="btn primary block" type="button" id="ack2">확인(읽음)</button></div>');
      function doAck() {
        var bs = $$('#ack,#ack2');
        bs.forEach(function (b) { b.disabled = true; });
        api().ack(id).then(function () { done('읽음으로 표시했습니다'); }, function (e) {
          if (isRetryErr(e)) { outbox.add({ kind: 'ack', id: id }); done('오프라인 — 연결되면 확인을 보냅니다'); }
          else { toast('확인 실패: ' + e.message); if (my === routeSeq) bs.forEach(function (b) { b.disabled = false; }); }
        });
      }
      function done(msg) {
        markAcked(id); toast(msg);
        if (my !== routeSeq) return; // 그사이 다른 화면으로 갔다
        var a = $('#ack'); if (a) { a.className = 'btn ok'; a.textContent = '✓ 읽음'; a.disabled = true; }
        var a2 = $('#ack2'); if (a2) a2.parentNode.remove();
      }
      var a1 = $('#ack'); if (a1 && !read) a1.onclick = doAck;
      var a2 = $('#ack2'); if (a2) a2.onclick = doAck;
    }).catch(errFor(routeSeq));
  }

  // ───────── 화면: 새 편지 ─────────
  function vCompose(q) {
    setBar({ title: q.reply ? '답장' : '새 편지', back: true });
    banner(navigator.onLine ? null : '오프라인 — 보내면 보낼 편지함에 두었다가 연결되면 보냅니다.');
    var draft = store.get(cacheKey('draft'), null);
    if (q.b === '*') q.b = '';
    var init = { to: q.to || (q.b && !q.reply && q.b !== ME ? q.b : ''), cc: '', subject: '', impact: 'medium', for_program: '', body_md: '' };
    // 초안 = 입력값 + _id(이 편지의 id — 보내다 화면을 떠나 다시 열어도 같은 id → 서버가 중복 무시) + _reply + _failed
    var useDraft = draft && (q.reply ? draft._reply === q.reply : !draft._reply && !q.to);
    if (useDraft) init = Object.assign(init, draft);
    else if (q.reply) {
      var c = store.get(cacheKey('letter.' + q.reply));
      if (c) {
        var rt = normLetter(c.data);
        init.to = rt.from || '';
        init.cc = rt.cc.concat(rt.to).filter(function (a) { return a !== settings.from && a !== rt.from && a !== 'all'; }).join(', ');
        init.subject = /^re:/i.test(rt.subject) ? rt.subject : 'Re: ' + rt.subject;
        init.for_program = rt.for_program || '';
        init.impact = rt.impact || 'medium';
        init.body_md = '회신 대상: `' + rt.id + '`\n\n';
      }
    }
    var v = function (k) { return esc(init[k] || ''); };
    view.innerHTML =
      '<form class="card" id="f" autocomplete="off">' +
      '<label class="field"><span>받는이 (쉼표로 여럿)</span><input name="to" required autocapitalize="off" spellcheck="false" placeholder="role:coordinator, proj:server-tools 또는 all" value="' + v('to') + '"></label>' +
      '<label class="field"><span>참조</span><input name="cc" autocapitalize="off" spellcheck="false" value="' + v('cc') + '"></label>' +
      '<label class="field"><span>제목</span><input name="subject" required value="' + v('subject') + '"></label>' +
      '<div class="row2">' +
      '<label class="field"><span>중요도</span><select name="impact">' + ['high', 'medium', 'low'].map(function (x) {
        return '<option value="' + x + '"' + (init.impact === x ? ' selected' : '') + '>' + ({ high: 'high 높음', medium: 'medium 보통', low: 'low 낮음' })[x] + '</option>';
      }).join('') + '</select></label>' +
      '<label class="field"><span>for_program</span><input name="for_program" autocapitalize="off" spellcheck="false" value="' + v('for_program') + '"></label>' +
      '</div>' +
      '<label class="field"><span>본문 (마크다운)</span><textarea name="body_md" required>' + v('body_md') + '</textarea>' +
      '<div class="hint">토큰·키 같은 비밀은 넣지 마세요(서버가 가리지만 애초에 빼는 것이 원칙).</div></label>' +
      '<div class="preview md" id="pv" hidden></div>' +
      '<div class="actions"><button class="btn" type="button" id="pvb">미리보기</button>' +
      '<button class="btn primary" type="submit" style="flex:1">보내기</button></div>' +
      '<p class="small muted" style="margin:0">보낸이: <b>' + esc(settings.from) + '</b></p>' +
      '</form>';
    var f = $('#f');
    var pendingId = useDraft && draft._id || null; // 다시 눌러도·다시 열어도 같은 id → 서버가 중복 무시(멱등)
    var failedKey = useDraft && draft._failed || null;
    function values() {
      return { to: f.to.value, cc: f.cc.value, subject: f.subject.value, impact: f.impact.value, for_program: f.for_program.value, body_md: f.body_md.value,
        _id: pendingId, _reply: q.reply || null, _failed: failedKey };
    }
    function saveDraft() { store.set(cacheKey('draft'), values()); }
    function clearDraft(id) { var d = store.get(cacheKey('draft'), null); if (d && (!d._id || d._id === id)) store.del(cacheKey('draft')); }
    var submitted = false; // 보낸 뒤에 늦게 도는 임시저장이 보낸 편지를 초안으로 되살리지 않게(→ 다른 id 로 또 보내는 중복)
    f.oninput = debounce(function () { if (!submitted) saveDraft(); }, 300);
    function here() { return current === 'new' && f.isConnected; } // 늦은 응답이 다른 화면을 끌고 가지 않게
    $('#pvb').onclick = function () {
      var pv = $('#pv');
      if (pv.hidden) { pv.innerHTML = MD.render(f.body_md.value) || '<p class="muted">(빈 본문)</p>'; pv.hidden = false; this.textContent = '미리보기 닫기'; }
      else { pv.hidden = true; this.textContent = '미리보기'; }
    };
    f.onsubmit = function (ev) {
      ev.preventDefault();
      var x = values(), btn = f.querySelector('button[type=submit]');
      var body = {
        id: pendingId || (pendingId = newLetterId(settings.from)),
        from: settings.from, to: asList(x.to), cc: asList(x.cc),
        subject: x.subject.trim(), body_md: x.body_md, impact: x.impact, for_program: x.for_program.trim()
      };
      if (!body.to.length) { toast('받는이를 넣으세요'); return; }
      if (body.to.indexOf('all') !== -1 && body.to.length > 1) { toast('all(방송)은 다른 받는이와 섞을 수 없습니다'); return; }
      btn.disabled = true; btn.textContent = '보내는 중…';
      saveDraft(); submitted = true; // 응답 전에 화면을 떠나도 초안에 id 가 남아 있다
      api().post(body).then(function (r) {
        clearDraft(body.id); if (failedKey) outbox.dropFailed(failedKey);
        toast((r && r.duplicate ? '이미 보낸 편지입니다 — ' : '보냈습니다 — ') + ((r && r.id) || body.id) + (r && r.masked_count ? ' (비밀 ' + r.masked_count + '곳 가림)' : ''));
        if (here()) goBack();
      }, function (e) {
        if (isRetryErr(e)) {
          if (!outbox.add({ kind: 'letter', body: body })) {
            submitted = false;
            if (here()) { btn.disabled = false; btn.textContent = '보내기'; }
            toast('저장 공간이 없어 보낼 편지함에 넣지 못했습니다 — 본문을 복사해 두세요'); return;
          }
          clearDraft(body.id); if (failedKey) outbox.dropFailed(failedKey);
          toast('오프라인 — 보낼 편지함에 두었습니다'); if (here()) go('#/');
        } else {
          submitted = false;
          if (e.status === 409) { pendingId = null; } // 같은 id 를 남이 썼다 → 다음엔 새 id
          if (here()) { btn.disabled = false; btn.textContent = '보내기'; saveDraft(); }
          toast('보내기 실패: ' + e.message);
        }
      });
    };
  }

  // ───────── 알림: ntfy (꺼짐 기본) ─────────
  // 구독 주소(예: https://ntfy.sh/<주제> 또는 자체 ntfy)를 넣고 켜면, 앱이 열려 있는 동안 그 주제의 SSE 를 듣고
  // 새 편지 알림을 띄운다. 앱이 닫혀 있을 때의 알림은 폰의 ntfy 앱이 같은 주제를 구독해서 받는다(web/tools/ntfy_bridge.py 가 발행).
  var ntfy = {
    es: null, lastId: store.get('ntfy.last', null),
    topicUrl: function () { return String(settings.ntfy.url || '').trim().replace(/\/+$/, ''); },
    start: function () {
      ntfy.stop();
      if (!settings.ntfy.enabled || !ntfy.topicUrl() || !window.EventSource) return;
      var u = ntfy.topicUrl() + '/sse' + (ntfy.lastId ? '?since=' + encodeURIComponent(ntfy.lastId) : '?since=' + Math.floor(Date.now() / 1000));
      var missed = [], flushMissed = debounce(function () {
        if (missed.length > 3) ntfy.show({ title: '새 편지 ' + missed.length + '통', message: missed.slice(-3).map(function (m) { return m.title || m.message; }).join(' / '), click: '#/' });
        else missed.forEach(ntfy.show);
        missed = []; refresh(true);
      }, 400);
      try { ntfy.es = new EventSource(u); } catch (e) { return; }
      ntfy.es.onmessage = function (ev) {
        var m; try { m = JSON.parse(ev.data); } catch (e) { return; }
        if (m.event && m.event !== 'message') return;
        ntfy.lastId = m.id; store.set('ntfy.last', m.id);
        missed.push(m); flushMissed();
      };
      ntfy.es.onerror = function () { /* EventSource 가 알아서 다시 붙는다 */ };
    },
    stop: function () { if (ntfy.es) { ntfy.es.close(); ntfy.es = null; } },
    // 알림 표시: 권한이 있으면 시스템 알림(홈 화면 앱), 없으면 화면 안 띠
    show: function (m) {
      var title = m.title || '새 편지', body = m.message || '', url = m.click || '#/';
      try { var cu = new URL(url, location.href); url = cu.origin === location.origin ? cu.href : url; } catch (e) {}
      if (window.Notification && Notification.permission === 'granted' && navigator.serviceWorker) {
        navigator.serviceWorker.ready.then(function (reg) {
          return reg.showNotification(title, { body: body, icon: 'icons/icon-192.png', tag: m.id || undefined, data: { url: url } });
        }).catch(function () { toast('🔔 ' + title + ' — ' + body); });
      } else toast('🔔 ' + title + (body ? ' — ' + body : ''));
    },
    // ntfy JSON 발행(주제 주소의 앞부분이 서버 뿌리)
    publish: function (msg) {
      var u = new URL(ntfy.topicUrl());
      var parts = u.pathname.split('/').filter(Boolean), topic = parts.pop();
      var root = u.origin + (parts.length ? '/' + parts.join('/') : '') + '/';
      return fetch(root, { method: 'POST', body: JSON.stringify(Object.assign({ topic: topic }, msg)) }).then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
      });
    }
  };

  function outboxCard() {
    var ob = outbox.list(), fl = outbox.failed();
    if (!ob.length && !fl.length) return '<div class="card"><div class="section-h" style="margin-top:0">보낼 편지함</div><p class="small muted" style="margin:0">비어 있습니다.</p></div>';
    var li = function (it, extra) {
      var t = it.kind === 'ack' ? '확인 — ' + it.id : (it.body.subject || '(제목 없음)') + ' → ' + (it.body.to || []).join(', ');
      return '<li class="obi"><div class="main"><div class="t">' + esc(t) + '</div><div class="s">' + esc(fmtTime(new Date(it.at || Date.now()))) + (extra || '') + '</div></div>';
    };
    return '<div class="card"><div class="section-h" style="margin-top:0">보낼 편지함 ' + ob.length + '건</div>' +
      (ob.length ? '<ul class="olist">' + ob.map(function (it) { return li(it) + '<button class="btn" type="button" data-odel="' + esc(itemKey(it)) + '">지우기</button></li>'; }).join('') + '</ul>' +
        '<div class="actions" style="margin:8px 0 0"><button class="btn primary" type="button" id="flush">지금 보내기</button></div>' : '') +
      (fl.length ? '<div class="section-h">보내지 못함 ' + fl.length + '통</div><ul class="olist">' + fl.map(function (x) {
        var k = esc(itemKey(x.item));
        return li(x.item, ' · ' + esc(x.error || '')) + '<button class="btn" type="button" data-fedit="' + k + '">다시 쓰기</button><button class="btn" type="button" data-fdel="' + k + '">버리기</button></li>';
      }).join('') + '</ul>' : '') + '</div>';
  }

  // ───────── 화면: 설정 ─────────
  function vSettings() {
    setBar({ title: '설정', back: true });
    banner(null);
    var ob = outbox.list();
    var notifOk = 'Notification' in window;
    var standalone = window.navigator.standalone || matchMedia('(display-mode: standalone)').matches;
    var scales = [[1, '보통'], [1.15, '크게'], [1.3, '더 크게'], [1.5, '아주 크게']];
    view.innerHTML =
      '<form class="card" id="f">' +
      '<label class="field"><span>보낸이 주소 (내 편지의 from)</span><input name="from" required autocapitalize="off" spellcheck="false" value="' + esc(settings.from) + '">' +
      '<div class="hint">서버 규칙상 관리자 토큰으로 보내는 폰 사용자는 <code>user</code>.</div></label>' +
      '<label class="field"><span>게시판 주소 (한 줄에 하나 — 서버 목록이 없을 때만 씀)</span><textarea name="boards" style="min-height:7rem" autocapitalize="off" spellcheck="false">' + esc(settings.boards.join('\n')) + '</textarea></label>' +
      '<label class="field"><span>API 주소 (비우면 이 서버)</span><input name="base" type="url" autocapitalize="off" spellcheck="false" value="' + esc(settings.base) + '"></label>' +
      '<button class="btn primary block" type="submit">저장</button></form>' +

      '<div class="card"><div class="section-h" style="margin-top:0">글씨 크기</div>' +
      '<div class="seg fs-grid" role="group" aria-label="글씨 크기">' + scales.map(function (s) {
        return '<button type="button" data-fs="' + s[0] + '" aria-pressed="' + (+settings.fontScale === s[0]) + '"><span class="fs-sample" style="font-size:' + s[0] + 'em" aria-hidden="true">가</span> ' + s[1] + '</button>';
      }).join('') + '</div>' +
      '<p class="small muted" style="margin:0">아이폰 설정 → 손쉬운 사용 → 디스플레이 및 텍스트 크기 → 「더 큰 텍스트」도 따라갑니다.</p></div>' +

      '<div class="card"><div class="section-h" style="margin-top:0">알림 (ntfy)</div>' +
      '<label class="chk" style="margin-bottom:10px"><input type="checkbox" id="nen"' + (settings.ntfy.enabled ? ' checked' : '') + '> 새 편지 알림 받기</label>' +
      '<label class="field"><span>구독 주소</span><input id="nurl" type="url" inputmode="url" autocapitalize="off" spellcheck="false" placeholder="https://ntfy.sh/내-주제 또는 자체 ntfy" value="' + esc(settings.ntfy.url) + '">' +
      '<div class="hint">주제 이름은 남이 짐작 못 하게 길게. 알림에는 제목·보낸이만 싣고 본문·비밀은 싣지 않습니다.</div></label>' +
      '<div class="actions" style="margin:0 0 8px"><button class="btn" type="button" id="nsave">알림 설정 저장</button>' +
      '<button class="btn" type="button" id="ntest">시험 알림</button></div>' +
      '<p class="small muted" style="margin:0" id="nstate"></p>' +
      '<p class="small muted" style="margin:8px 0 0">앱이 열려 있을 때는 이 화면이 알림을 띄웁니다. 닫혀 있을 때 받으려면 폰에 ntfy 앱을 깔고 같은 주제를 구독하세요(서버 쪽 발행: <code>web/tools/ntfy_bridge.py</code>).' +
      (standalone ? '' : ' 시스템 알림 권한은 사파리 「공유 → 홈 화면에 추가」로 연 앱에서만 받을 수 있습니다.') + '</p></div>' +

      '<div class="card"><div class="section-h" style="margin-top:0">상태</div>' +
      '<p class="small" style="margin:0 0 8px">모드: <b>' + (settings.mock ? '가짜 데이터(' + (settings.mock === 'big' ? '대량' : 'web/mock') + ')' : '실제 서버') + '</b> · 판 ' + VERSION + (standalone ? ' · 홈 화면 앱' : '') + '</p>' +
      '<p class="small" style="margin:0 0 8px" id="health">서버 상태: 확인 중…</p>' +
      '<div class="actions" style="margin:0">' +
      (settings.token ? '<button class="btn" type="button" id="tcopy">토큰 복사</button>' : '') +
      (settings.mock ? '<button class="btn" type="button" id="mreset">가짜 데이터 초기화</button>' : '') +
      '<button class="btn" type="button" id="cclear">저장본 지우기</button>' +
      '</div></div>' +

      outboxCard() +
      '<div class="card"><button class="btn block" type="button" id="logout">' + (settings.mock ? '가짜 모드 끝내기' : '토큰 지우고 나가기') + '</button></div>';
    var f = $('#f');
    f.onsubmit = function (ev) {
      ev.preventDefault();
      settings.from = f.from.value.trim() || ME;
      settings.boards = f.boards.value.split(/[\n,]+/).map(function (s) { return s.trim(); }).filter(Boolean);
      settings.base = f.base.value.trim();
      saveSettings(); store.del(cacheKey('boards')); toast('저장했습니다');
    };
    $$('[data-fs]').forEach(function (b) {
      b.onclick = function () {
        settings.fontScale = +b.getAttribute('data-fs'); saveSettings(); applyFont();
        $$('[data-fs]').forEach(function (x) { x.setAttribute('aria-pressed', x === b); });
      };
    });
    function nstate() {
      var s = !settings.ntfy.enabled ? '꺼짐' : !settings.ntfy.url ? '주소 없음' : ntfy.es ? (ntfy.es.readyState === 1 ? '듣는 중' : '연결 중…') : '대기';
      s += ' · 시스템 알림 권한: ' + (notifOk ? ({ granted: '허용', denied: '거부', 'default': '아직 안 물음' })[Notification.permission] : '이 브라우저 없음');
      var el = $('#nstate'); if (el) el.textContent = s;
    }
    nstate(); var nt = setInterval(function () { if (!$('#nstate')) clearInterval(nt); else nstate(); }, 1500);
    $('#nsave').onclick = function () {
      var en = $('#nen').checked, url = $('#nurl').value.trim();
      if (en && !/^https?:\/\/[^/]+\/[^/]+/.test(url)) { toast('구독 주소는 https://서버/주제 꼴이어야 합니다'); return; }
      settings.ntfy = { enabled: en, url: url }; saveSettings();
      var ask = en && notifOk && Notification.permission === 'default' ? Notification.requestPermission() : Promise.resolve();
      Promise.resolve(ask).then(function () { ntfy.lastId = null; store.del('ntfy.last'); ntfy.start(); nstate(); toast(en ? '알림을 켰습니다' : '알림을 껐습니다'); });
    };
    $('#ntest').onclick = function () {
      var url = $('#nurl').value.trim();
      ntfy.show({ title: '시험 알림', message: '화면 안 알림이 이렇게 뜹니다', click: '#/' });
      if (settings.ntfy.enabled && url) {
        ntfy.publish({ title: '시험 — board-mail', message: 'ntfy 로 보낸 시험 알림', click: location.href.split('#')[0] + '#/' })
          .then(function () { toast('ntfy 에 시험 알림을 발행했습니다'); }, function (e) { toast('ntfy 발행 실패: ' + e.message); });
      }
    };
    api().health().then(function (h) {
      var el = $('#health'); if (el) el.textContent = '서버 상태: 정상' + (h && h.version ? ' (' + h.version + (h.letters != null ? ', 편지 ' + h.letters + '통' : '') + ')' : '') +
        (h && h.push ? ' · 서버 푸시 ' + (h.push.enabled ? '켜짐(보냄 ' + (h.push.sent || 0) + ', 실패 ' + (h.push.failed || 0) + ')' : '꺼짐') : '');
    }, function (e) { var el = $('#health'); if (el) el.textContent = '서버 상태: ' + e.message; });
    var fl = $('#flush'); if (fl) fl.onclick = function () { outbox.flush().then(function () { route(); }); };
    $$('[data-odel]').forEach(function (b) {
      b.onclick = function () { if (confirm('이 항목을 보내지 않고 지울까요?')) { outbox.remove(b.getAttribute('data-odel')); route(); } };
    });
    $$('[data-fdel]').forEach(function (b) { b.onclick = function () { outbox.dropFailed(b.getAttribute('data-fdel')); route(); }; });
    $$('[data-fedit]').forEach(function (b) {
      b.onclick = function () {
        var k = b.getAttribute('data-fedit'), x = outbox.failed().filter(function (y) { return itemKey(y.item) === k; })[0];
        if (!x) return;
        var l = x.item.body, d = store.get(cacheKey('draft'), null);
        if (d && d._failed !== k && (d.body_md || d.subject) && !confirm('쓰던 초안이 있습니다. 덮고 이 편지를 다시 쓸까요?')) return;
        // 실패 항목은 다시 보내거나 대기열에 넣을 때 지운다(그 전엔 남겨 둔다). id 는 새로(409 였을 수 있으니)
        store.set(cacheKey('draft'), { to: (l.to || []).join(', '), cc: (l.cc || []).join(', '), subject: l.subject, impact: l.impact, for_program: l.for_program, body_md: l.body_md, _id: null, _reply: null, _failed: k });
        location.hash = '#/new';
      };
    });
    var tc = $('#tcopy'); if (tc) tc.onclick = function () {
      // 홈 화면 앱은 사파리와 저장소가 따로다 — 토큰을 옮겨 붙일 때 쓴다
      (navigator.clipboard ? navigator.clipboard.writeText(settings.token) : Promise.reject()).then(function () { toast('토큰을 복사했습니다'); },
        function () { prompt('토큰 (길게 눌러 복사)', settings.token); });
    };
    var mr = $('#mreset'); if (mr) mr.onclick = function () { mock.reset(); ackedLocal = {}; store.del(cacheKey('acked')); toast('초기화했습니다'); };
    $('#cclear').onclick = function () {
      try { Object.keys(localStorage).forEach(function (k) { if (/^bm\.(mock)?cache\.(letter|letters|list|boards)/.test(k)) localStorage.removeItem(k); }); } catch (e) {}
      toast('저장본을 지웠습니다');
    };
    $('#logout').onclick = function () {
      if (settings.mock) { settings.mock = false; saveSettings(); }
      else {
        if (!confirm('토큰을 지우면 다시 붙여 넣어야 합니다. 지울까요?')) return;
        forgetToken();
      }
      ntfy.stop(); go('#/login');
    };
  }

  // ───────── 길잡이(해시 라우터) ─────────
  function parseHash() {
    var h = location.hash.replace(/^#/, '') || '/';
    var qi = h.indexOf('?'), path = qi < 0 ? h : h.slice(0, qi), q = {};
    if (qi >= 0) h.slice(qi + 1).split('&').forEach(function (kv) {
      var p = kv.split('='); if (p[0]) q[decodeURIComponent(p[0])] = decodeURIComponent((p[1] || '').replace(/\+/g, ' '));
    });
    return { parts: path.split('/').filter(Boolean).map(decodeURIComponent), q: q };
  }
  var routeSeq = 0, lastMode = settings.mock;
  function route() {
    routeSeq++;
    clearInterval(timer); timer = null;
    if (lastMode !== settings.mock) { lastMode = settings.mock; ackedLocal = store.get(cacheKey('acked'), {}); } // #9 모드별 읽음 기록
    window.scrollTo(0, 0);
    var r = parseHash(), p = r.parts;
    if (!loggedIn() && p[0] !== 'login') { current = 'login'; return vLogin(); }
    switch (p[0]) {
      case 'login': current = 'login'; return vLogin();
      case 'b': current = 'letters:' + p[1]; vLetters(p[1]); break;
      case 'all': current = 'letters:*'; vLetters(null); break;
      case 'l': current = 'letter:' + p[1]; return vLetter(p[1], r.q.b);
      case 'new': current = 'new'; return vCompose(r.q);
      case 'settings': current = 'settings'; return vSettings();
      default: current = 'boards'; vBoards();
    }
    // 목록 화면은 열려 있는 동안 1분마다 새로 본다(ntfy 가 켜져 있으면 알림 때도)
    timer = setInterval(function () { if (document.visibilityState === 'visible') refresh(true); }, 60000);
  }
  function refresh(quiet) {
    outbox.flush();
    if (quiet && !(current === 'boards' || /^letters:/.test(current || ''))) return;
    if (quiet && document.activeElement && /^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement.tagName)) return; // 입력 중엔 건드리지 않는다
    var y = window.scrollY;
    route(); if (quiet) setTimeout(function () { window.scrollTo(0, y); }, 400);
  }
  function parentHash() {
    var r = parseHash();
    if ((r.parts[0] === 'l' || r.parts[0] === 'new') && r.q.b === '*') return '#/all';
    if ((r.parts[0] === 'l' || r.parts[0] === 'new') && r.q.b) return '#/b/' + encodeURIComponent(r.q.b);
    return '#/';
  }
  // 앱 안 「뒤로」는 늘 상위 화면으로(사파리 쓸어 넘기기 뒤로와 섞여도 앱 밖으로 나가지 않게)
  function goBack() { location.replace(parentHash()); }

  window.addEventListener('hashchange', function () { route(); });
  $('#back').onclick = goBack;
  $('#refresh').onclick = function () { refresh(false); };
  $('#settings-btn').onclick = function () { location.hash = '#/settings'; };
  $('#fab').onclick = function () {
    var r = parseHash();
    location.hash = '#/new' + (r.parts[0] === 'b' ? '?b=' + encodeURIComponent(r.parts[1]) : '');
  };
  window.addEventListener('online', function () { banner(null); outbox.flush().then(function (n) { if (n) refresh(true); }); });
  window.addEventListener('offline', function () { banner('오프라인입니다. 마지막으로 받은 목록을 보여 줍니다.'); });
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'visible') { ntfy.start(); refresh(true); }
    else ntfy.stop();
  });
  // 알림을 눌러 열렸을 때(서비스워커가 보낸 주소로 이동)
  if (navigator.serviceWorker) navigator.serviceWorker.addEventListener('message', function (ev) {
    if (ev.data && ev.data.type === 'open' && ev.data.url) { var h = ev.data.url.split('#')[1]; if (h) location.hash = '#' + h; }
  });

  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('sw.js').catch(function () { /* http 내부망 등에서 실패해도 앱은 동작 */ });
  }

  // 시험용 노출(브라우저 콘솔·e2e)
  window.BoardMail = { settings: settings, api: api, outbox: outbox, newLetterId: newLetterId, version: VERSION, ntfy: ntfy, perf: [] };

  applyFont();
  route();
  outbox.flush();
  if (document.visibilityState !== 'hidden') ntfy.start();
})();
