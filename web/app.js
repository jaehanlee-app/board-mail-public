/* board-mail 폰 웹 (WP3) — 바닐라 JS, 빌드 없음.
 * 계약: ../API.md v0. 서버가 /web/ 으로 이 폴더를 서빙하고, API 는 같은 출처의 /v0/… 라고 본다
 * (설정에서 API 주소를 바꿀 수 있다).
 * 가짜 데이터 모드: 로그인 화면의 「가짜 데이터로 보기」 또는 주소 끝 ?mock=1 → web/mock/*.json 사용.
 */
(function () {
  'use strict';

  var VERSION = 'wp3-0.1';
  var $ = function (s, el) { return (el || document).querySelector(s); };
  var esc = MD.escape;

  // ───────── 저장소(localStorage) ─────────
  var store = {
    get: function (k, d) {
      try { var v = localStorage.getItem('bm.' + k); return v == null ? d : JSON.parse(v); } catch (e) { return d; }
    },
    set: function (k, v) { try { localStorage.setItem('bm.' + k, JSON.stringify(v)); } catch (e) { /* 용량 초과 등 무시 */ } },
    del: function (k) { try { localStorage.removeItem('bm.' + k); } catch (e) {} }
  };

  var DEFAULT_BOARDS = ['role:coordinator', 'role:lead', 'proj:server-tools', 'proj:client-tools'];
  var settings = Object.assign({
    token: '', base: '', from: 'user', boards: DEFAULT_BOARDS.slice(), mock: false
  }, store.get('settings', {}));
  if (/[?&]mock=1\b/.test(location.search)) settings.mock = true;
  function saveSettings() { store.set('settings', settings); }
  function loggedIn() { return settings.mock || !!settings.token; }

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
    return l;
  }
  function seoulParts(d) {
    var p = {};
    new Intl.DateTimeFormat('en-GB', {
      timeZone: 'Asia/Seoul', year: '2-digit', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23'
    }).formatToParts(d).forEach(function (x) { p[x.type] = x.value; });
    if (p.hour === '24') p.hour = '00';
    return p;
  }
  function letterDate(l) {
    if (l.created_at) {
      var d = new Date(typeof l.created_at === 'number' && l.created_at < 1e12 ? l.created_at * 1000 : l.created_at);
      if (!isNaN(d)) return d;
    }
    var m = String(l.id || '').match(/^(\d{2})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})/);
    if (m) return new Date('20' + m[1] + '-' + m[2] + '-' + m[3] + 'T' + m[4] + ':' + m[5] + ':' + m[6] + '+09:00');
    return null;
  }
  function fmtTime(d, long) {
    if (!d) return '';
    var p = seoulParts(d), n = seoulParts(new Date());
    var hm = p.hour + ':' + p.minute;
    if (long) return '20' + p.year + '-' + p.month + '-' + p.day + ' ' + hm + ':' + p.second;
    if (p.year === n.year && p.month === n.month && p.day === n.day) return hm;
    return (+p.month) + '/' + (+p.day) + ' ' + hm;
  }
  function slug(addr) { return String(addr || 'user').trim().replace(/:/g, '__').replace(/[^\w.-]/g, '-'); }
  function newLetterId(from) {
    var p = seoulParts(new Date());
    var r = new Uint32Array(1); crypto.getRandomValues(r);
    return p.year + p.month + p.day + '-' + p.hour + p.minute + p.second + '_' + slug(from) + '_' + String(r[0] % 1000000).padStart(6, '0');
  }
  // 목록 미리보기 한 줄: 머리줄·표 구분줄·서식 기호를 뺀 본문 앞부분
  function previewText(l) {
    return MD.stripFrontmatter(String(l.body_md || '')).split('\n')
      .filter(function (x) { return x.trim() && !/^\s*(#|\|?\s*:?-{2,}|```|~~~|---)/.test(x) && x.trim() !== '# ' + l.subject; })
      .join(' ').replace(/\[\[([^\]|]+)(?:\|([^\]]+))?\]\]/g, function (_, t, a) { return a || t; })
      .replace(/[*`>|]+|^\s*[-+]\s/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 90);
  }
  function isReadField(l) {
    if (l.acked || l.acked_at || l.read === true || l.read_at || l.state === 'read' || l.state === 'acked') return true;
    // API v1: 편지 객체의 acks[] — 폰(관리자 토큰)이 확인하면 서버가 board "user" 로 기록한다
    return Array.isArray(l.acks) && l.acks.some(function (a) { return a && a.board === (settings.from || 'user'); });
  }

  // ───────── 오류 ─────────
  function ApiError(status, msg) { this.status = status; this.message = msg; }
  ApiError.prototype = Object.create(Error.prototype);
  function isNetErr(e) { return !(e instanceof ApiError) || e.status === 0; }

  // ───────── 실제 API ─────────
  var real = {
    req: function (method, path, body) {
      var base = (settings.base || '').replace(/\/+$/, '');
      var opt = { method: method, headers: { 'Authorization': 'Bearer ' + settings.token, 'Accept': 'application/json' }, cache: 'no-store' };
      if (body !== undefined) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
      return fetch(base + path, opt).then(function (res) {
        return res.text().then(function (t) {
          var data = null;
          try { data = t ? JSON.parse(t) : null; } catch (e) { data = t; }
          if (!res.ok) throw new ApiError(res.status, (data && (data.error || data.detail || data.message)) || ('HTTP ' + res.status));
          return data;
        });
      }, function () { throw new ApiError(0, '서버에 닿지 않습니다'); });
    },
    // 게시판 목록: API v1 GET /v0/boards → {boards:[{address,url}]}. 404 등 옛 서버면 설정의 목록을 쓴다.
    boards: function () {
      return real.req('GET', '/v0/boards').then(function (r) {
        var list = pickList(r, ['boards', 'items', 'data']);
        if (!list.length) return null;
        return list.map(function (b) {
          return typeof b === 'string' ? { address: b } : { address: b.address || b.addr || b.id || b.name, unread: b.unread };
        });
      }).catch(function (e) {
        if (e instanceof ApiError && (e.status === 404 || e.status === 405 || e.status === 501)) return null;
        throw e;
      });
    },
    // 커서를 따라가며 다 모은다(시제품 규모라 상한 20쪽)
    letters: function (addr, state) {
      var all = [], seen = {}, pages = 0;
      function page(cursor) {
        var q = [];
        if (cursor) q.push('since=' + encodeURIComponent(cursor));
        if (state) q.push('state=' + state);
        return real.req('GET', '/v0/boards/' + boardPath(addr) + '/letters' + (q.length ? '?' + q.join('&') : '')).then(function (r) {
          var list = pickList(r, ['letters', 'items', 'data']), fresh = 0;
          list.forEach(function (l) { if (l && l.id && !seen[l.id]) { seen[l.id] = 1; all.push(normLetter(l)); fresh++; } });
          var next = r && !Array.isArray(r) ? r.next_cursor : null;
          pages++;
          if (next && next !== cursor && fresh > 0 && pages < 20) return page(next);
          return all;
        });
      }
      return page(null);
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

  // ───────── 가짜 API (web/mock/) ─────────
  var mock = {
    _data: null,
    load: function () {
      if (mock._data) return Promise.resolve(mock._data);
      return Promise.all([
        fetch('mock/boards.json').then(function (r) { return r.json(); }),
        fetch('mock/letters.json').then(function (r) { return r.json(); })
      ]).then(function (x) { mock._data = { boards: x[0], letters: x[1] }; return mock._data; });
    },
    delay: function (v) { return new Promise(function (ok) { setTimeout(function () { ok(v); }, 150); }); },
    all: function () {
      return mock.load().then(function (d) {
        var sent = store.get('mock.sent', []);
        var acks = store.get('mock.acks', {});
        return d.letters.concat(sent).map(function (l) {
          l = normLetter(l); l.acked_at = l.acked_at || acks[l.id] || null; return l;
        });
      });
    },
    boards: function () {
      return mock.load().then(function (d) { return mock.delay(d.boards.map(function (a) { return { address: a }; })); });
    },
    letters: function (addr, state) {
      return mock.all().then(function (ls) {
        return mock.delay(ls.filter(function (l) {
          var mine = l.to.indexOf(addr) !== -1 || l.cc.indexOf(addr) !== -1 || l.to.indexOf('all') !== -1;
          return mine && (state !== 'unread' || !l.acked_at);
        }));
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
      if (!acks[id]) acks[id] = new Date().toISOString();
      store.set('mock.acks', acks);
      return mock.delay({ id: id, acked_at: acks[id] });
    },
    post: function (l) {
      var sent = store.get('mock.sent', []);
      var dup = sent.filter(function (x) { return x.id === l.id; })[0];
      if (dup) return mock.delay({ id: dup.id, created_at: dup.created_at, duplicate: true });
      var rec = Object.assign({}, l, { created_at: new Date().toISOString() });
      sent.push(rec); store.set('mock.sent', sent);
      return mock.delay({ id: rec.id, created_at: rec.created_at });
    },
    health: function () { return mock.delay({ ok: true, mock: true }); },
    reset: function () { store.del('mock.sent'); store.del('mock.acks'); }
  };

  function api() { return settings.mock ? mock : real; }
  function cacheKey(k) { return (settings.mock ? 'mockcache.' : 'cache.') + k; }

  // 네트워크 실패 시 마지막 저장본으로 대체한다 → {data, stale, savedAt}
  function cached(key, fetcher) {
    return fetcher().then(function (data) {
      store.set(cacheKey(key), { at: Date.now(), data: data });
      return { data: data, stale: false };
    }).catch(function (e) {
      if (isNetErr(e)) {
        var c = store.get(cacheKey(key));
        if (c) return { data: c.data, stale: true, savedAt: c.at };
      }
      throw e;
    });
  }

  // ───────── 보낼 편지함(오프라인 대기열) ─────────
  // 항목: {kind:'letter', body:{…id 포함…}} | {kind:'ack', id}. 같은 id 재전송은 서버가 무시(멱등).
  var outbox = {
    list: function () { return store.get(cacheKey('outbox'), []); },
    save: function (l) { store.set(cacheKey('outbox'), l); },
    add: function (item) { var l = outbox.list(); l.push(item); outbox.save(l); },
    flushing: false,
    flush: function () {
      if (outbox.flushing || !loggedIn()) return Promise.resolve(0);
      var items = outbox.list();
      if (!items.length) return Promise.resolve(0);
      outbox.flushing = true;
      var done = 0, left = [];
      return items.reduce(function (p, it) {
        return p.then(function () {
          if (left.length) { left.push(it); return; }  // 한 번 막히면 순서 유지를 위해 나머지는 남긴다
          var call = it.kind === 'ack' ? api().ack(it.id) : api().post(it.body);
          return call.then(function () { done++; }, function (e) {
            if (isNetErr(e)) left.push(it);
            else if (e.status === 401 || e.status === 403) left.push(it);
            else { done++; toast('보내지 못한 항목을 버렸습니다: ' + e.message); }
          });
        });
      }, Promise.resolve()).then(function () {
        outbox.save(left); outbox.flushing = false;
        if (done) toast('대기 중이던 ' + done + '건을 보냈습니다');
        return done;
      });
    }
  };

  // 이번 실행에서 확인(ack)한 편지 — 서버 목록이 늦게 반영돼도 화면은 맞게 보이도록
  var ackedLocal = store.get(cacheKey('acked'), {});
  function markAcked(id) { ackedLocal[id] = Date.now(); store.set(cacheKey('acked'), ackedLocal); }
  var unreadKnown = {}; // id → true/false (게시판 목록에서 알게 된 것)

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
    clearTimeout(toastTimer); toastTimer = setTimeout(function () { t.hidden = true; }, 2600);
  }
  function loading() { view.innerHTML = '<div class="spinner">불러오는 중…</div>'; }
  function showError(e) {
    if (e instanceof ApiError && e.status === 403) e.message = '이 토큰으로는 볼 수 없습니다(관리자 토큰이 필요합니다) — ' + e.message;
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

  // ───────── 화면: 로그인 ─────────
  function vLogin() {
    setBar({ title: '편지함 열기' });
    banner(null);
    view.innerHTML =
      '<form class="card" id="f">' +
      '<label class="field"><span>관리자 토큰</span>' +
      '<input name="token" type="password" autocomplete="current-password" autocapitalize="off" spellcheck="false" required placeholder="토큰 붙여넣기" value="' + esc(settings.token || '') + '">' +
      '<div class="hint">이 폰의 브라우저 저장소에만 보관됩니다. 편지 본문에 넣지 마세요.</div></label>' +
      '<label class="field"><span>API 주소 (비우면 이 서버)</span>' +
      '<input name="base" type="url" inputmode="url" autocapitalize="off" spellcheck="false" placeholder="예: http://dev1:8080" value="' + esc(settings.base || '') + '"></label>' +
      '<button class="btn primary block" type="submit">열기</button>' +
      '<p class="err" id="err" hidden></p>' +
      '</form>' +
      '<div class="card"><p class="small muted" style="margin:0 0 10px">서버 없이 화면만 보려면:</p>' +
      '<button class="btn block" type="button" id="mock">가짜 데이터로 보기</button></div>';
    $('#f').onsubmit = function (ev) {
      ev.preventDefault();
      var f = ev.target, btn = f.querySelector('button[type=submit]');
      settings.token = f.token.value.trim(); settings.base = f.base.value.trim(); settings.mock = false;
      btn.disabled = true; btn.textContent = '확인 중…';
      // 토큰 확인: 첫 게시판(또는 /v0/boards)을 한 번 불러 본다
      // 토큰 확인: GET /v0/boards (API v1 — 관리자는 전체, 게시판 토큰은 자기 것). 401 이면 토큰 틀림
      var probe = real.boards();
      probe.then(function () { saveSettings(); go('#/'); }, function (e) {
        btn.disabled = false; btn.textContent = '열기';
        var err = $('#err'); err.hidden = false;
        if (e.status === 401 || e.status === 403) err.textContent = '토큰이 맞지 않습니다.';
        else if (e.status === 0) {
          err.textContent = '서버에 닿지 않습니다. 그래도 저장하고 열었습니다(마지막 목록 표시).';
          saveSettings(); setTimeout(function () { go('#/'); }, 900);
        } else { err.textContent = '확인 실패: ' + e.message + ' — 저장은 했습니다.'; saveSettings(); setTimeout(function () { go('#/'); }, 1200); }
      });
    };
    $('#mock').onclick = function () { settings.mock = true; saveSettings(); go('#/'); };
  }

  // ───────── 화면: 게시판 목록 ─────────
  function boardList() {
    return api().boards().then(function (bs) {
      if (bs && bs.length) return bs;
      return settings.boards.map(function (a) { return { address: a }; });
    });
  }
  function vBoards() {
    setBar({ title: '게시판', refresh: true, settings: true, fab: true });
    loading();
    cached('boards', function () {
      return boardList().then(function (bs) {
        return Promise.all(bs.map(function (b) {
          if (typeof b.unread === 'number') return b;
          return api().letters(b.address, 'unread').then(function (ls) {
            var n = ls.filter(function (l) { return !ackedLocal[l.id]; }).length;
            return { address: b.address, unread: n, latest: ls[0] ? ls.reduce(function (a, l) {
              var d = letterDate(l); return d && (!a || d > a) ? d : a; }, null) : null };
          }, function (e) {
            if (isNetErr(e)) throw e;
            return { address: b.address, unread: null, error: e.message };
          });
        }));
      });
    }).then(function (r) {
      if (current !== 'boards') return;
      staleBanner(r);
      var bs = r.data, total = bs.reduce(function (s, b) { return s + (b.unread || 0); }, 0);
      var ob = outbox.list().length;
      var html = '<div class="section-h">안 읽음 모두 ' + total + '통' + (ob ? ' · 보낼 편지함 ' + ob + '건 대기' : '') + '</div>';
      if (!bs.length) html += '<div class="empty">게시판이 없습니다. 설정에서 주소를 넣으세요.</div>';
      else html += '<ul class="list">' + bs.map(function (b) {
        var n = b.unread;
        var badge = n == null ? '<span class="small muted">' + esc(b.error ? '오류' : '?') + '</span>'
          : '<span class="count' + (n ? '' : ' zero') + '">' + n + '</span>';
        return '<li><a class="row" href="#/b/' + encodeURIComponent(b.address) + '">' +
          '<div class="main"><div class="t">' + esc(b.address) + '</div>' +
          (b.error ? '<div class="s">' + esc(b.error) + '</div>' : (b.latest ? '<div class="s">최근 안 읽음 ' + esc(fmtTime(new Date(b.latest))) + '</div>' : '')) +
          '</div>' + badge + '<span class="chev">›</span></a></li>';
      }).join('') + '</ul>';
      view.innerHTML = html;
    }).catch(showError);
  }

  // ───────── 화면: 편지 목록 ─────────
  var listFilter = {}; // 게시판별 '안 읽음/전체' 선택 기억
  function vLetters(addr) {
    setBar({ title: addr, back: true, refresh: true, fab: true });
    loading();
    cached('letters.' + addr, function () {
      return Promise.all([api().letters(addr, null), api().letters(addr, 'unread')]).then(function (x) {
        var unread = {}; x[1].forEach(function (l) { unread[l.id] = 1; });
        var byId = {};
        x[0].concat(x[1]).forEach(function (l) {
          // 목록에는 본문을 다 담지 않는다(저장 용량)
          byId[l.id] = { id: l.id, from: l.from, to: l.to, cc: l.cc, subject: l.subject, impact: l.impact,
            created_at: l.created_at, unread: !!unread[l.id],
            preview: previewText(l) };
        });
        return Object.keys(byId).map(function (k) { return byId[k]; }).sort(function (a, b) {
          var da = letterDate(a), db = letterDate(b);
          return (db ? db.getTime() : 0) - (da ? da.getTime() : 0) || (a.id < b.id ? 1 : -1);
        });
      });
    }).then(function (r) {
      if (current !== 'letters:' + addr) return;
      staleBanner(r);
      var ls = r.data;
      ls.forEach(function (l) { if (ackedLocal[l.id]) l.unread = false; unreadKnown[l.id] = l.unread; });
      var nUnread = ls.filter(function (l) { return l.unread; }).length;
      var f = listFilter[addr] || (nUnread ? 'unread' : 'all');
      function draw() {
        var shown = f === 'unread' ? ls.filter(function (l) { return l.unread; }) : ls;
        view.innerHTML =
          '<div class="seg" role="group">' +
          '<button type="button" data-f="unread" aria-pressed="' + (f === 'unread') + '">안 읽음 ' + nUnread + '</button>' +
          '<button type="button" data-f="all" aria-pressed="' + (f === 'all') + '">전체 ' + ls.length + '</button></div>' +
          (shown.length ? '<ul class="list">' + shown.map(function (l) {
            return '<li><a class="row ' + (l.unread ? 'unread' : 'read') + '" href="#/l/' + encodeURIComponent(l.id) + '?b=' + encodeURIComponent(addr) + '">' +
              '<span class="dot"></span><div class="main">' +
              '<div class="t">' + MD.inline(l.subject) + '</div>' +
              '<div class="s">' + esc(l.from || '') + ' · ' + esc(fmtTime(letterDate(l))) + (l.impact ? ' · ' : '') + impactTag(l.impact) + '</div>' +
              (l.preview ? '<div class="s">' + esc(l.preview) + '</div>' : '') +
              '</div><span class="chev">›</span></a></li>';
          }).join('') + '</ul>' : '<div class="empty">' + (f === 'unread' ? '안 읽은 편지가 없습니다 ✓' : '편지가 없습니다') + '</div>');
        Array.prototype.forEach.call(view.querySelectorAll('[data-f]'), function (b) {
          b.onclick = function () { f = listFilter[addr] = b.getAttribute('data-f'); draw(); };
        });
      }
      draw();
    }).catch(showError);
  }

  // ───────── 화면: 편지 본문 ─────────
  function vLetter(id, addr) {
    setBar({ title: '편지', back: true, refresh: true });
    loading();
    cached('letter.' + id, function () { return api().letter(id); }).then(function (r) {
      if (current !== 'letter:' + id) return;
      staleBanner(r);
      var l = normLetter(r.data);
      var read = ackedLocal[id] ? true : (id in unreadKnown ? !unreadKnown[id] : isReadField(l));
      var row = function (k, v) { return v ? '<dt>' + k + '</dt><dd>' + v + '</dd>' : ''; };
      view.innerHTML =
        '<div class="letter-head"><h2>' + MD.inline(l.subject) + '</h2><dl class="meta">' +
        row('보낸이', esc(l.from || '')) +
        row('받는이', esc(l.to.join(', '))) +
        row('참조', esc(l.cc.join(', '))) +
        row('중요도', impactTag(l.impact)) +
        row('프로그램', esc(l.for_program || '')) +
        row('보낸 때', esc(fmtTime(letterDate(l), true))) +
        row('확인', l.acked_at ? esc(fmtTime(new Date(l.acked_at), true)) : '') +
        row('가림', l.masked_count ? esc(l.masked_count + '곳') : '') +
        row('id', '<code>' + esc(l.id) + '</code>') +
        '</dl></div>' +
        '<div class="actions">' +
        '<button class="btn ' + (read ? 'ok' : 'primary') + '" type="button" id="ack"' + (read ? ' disabled' : '') + '>' + (read ? '✓ 확인함' : '확인(읽음)') + '</button>' +
        '<a class="btn" href="#/new?reply=' + encodeURIComponent(id) + (addr ? '&b=' + encodeURIComponent(addr) : '') + '">답장</a>' +
        '</div>' +
        '<article class="md">' + MD.render(l.body_md) + '</article>' +
        (read ? '' : '<div class="actions"><button class="btn primary block" type="button" id="ack2">확인(읽음)</button></div>');
      function doAck() {
        var bs = view.querySelectorAll('#ack,#ack2');
        Array.prototype.forEach.call(bs, function (b) { b.disabled = true; });
        api().ack(id).then(function () {
          done('확인했습니다');
        }, function (e) {
          if (isNetErr(e)) { outbox.add({ kind: 'ack', id: id }); done('오프라인 — 연결되면 확인을 보냅니다'); }
          else { toast('확인 실패: ' + e.message); Array.prototype.forEach.call(bs, function (b) { b.disabled = false; }); }
        });
      }
      function done(msg) {
        markAcked(id); unreadKnown[id] = false; toast(msg);
        var a = $('#ack'); if (a) { a.className = 'btn ok'; a.textContent = '✓ 확인함'; a.disabled = true; }
        var a2 = $('#ack2'); if (a2) a2.parentNode.remove();
      }
      var a1 = $('#ack'); if (a1 && !read) a1.onclick = doAck;
      var a2 = $('#ack2'); if (a2) a2.onclick = doAck;
    }).catch(showError);
  }

  // ───────── 화면: 새 편지 ─────────
  function vCompose(q) {
    setBar({ title: q.reply ? '답장' : '새 편지', back: true });
    banner(navigator.onLine ? null : '오프라인 — 보내면 보낼 편지함에 두었다가 연결되면 보냅니다.');
    var draft = store.get(cacheKey('draft'), null);
    var init = { to: q.to || (q.b && !q.reply ? q.b : ''), cc: '', subject: '', impact: 'medium', for_program: '', body_md: '' };
    var replyTo = null;
    if (q.reply) {
      var c = store.get(cacheKey('letter.' + q.reply));
      if (c) {
        replyTo = normLetter(c.data);
        init.to = replyTo.from || '';
        init.cc = replyTo.cc.concat(replyTo.to).filter(function (a) { return a !== settings.from && a !== replyTo.from && a !== 'all'; }).join(', ');
        init.subject = /^re:/i.test(replyTo.subject) ? replyTo.subject : 'Re: ' + replyTo.subject;
        init.for_program = replyTo.for_program || '';
        init.impact = replyTo.impact || 'medium';
        init.body_md = '회신 대상: `' + replyTo.id + '`\n\n';
      }
    } else if (draft && !q.to) init = Object.assign(init, draft);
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
      '<p class="small muted" style="margin:0">보낸이: <b>' + esc(settings.from) + '</b> (설정에서 바꿈)</p>' +
      '</form>';
    var f = $('#f');
    function values() {
      return {
        to: f.to.value, cc: f.cc.value, subject: f.subject.value, impact: f.impact.value,
        for_program: f.for_program.value, body_md: f.body_md.value
      };
    }
    if (!q.reply) f.oninput = function () { store.set(cacheKey('draft'), values()); };
    $('#pvb').onclick = function () {
      var pv = $('#pv');
      if (pv.hidden) { pv.innerHTML = MD.render(f.body_md.value) || '<p class="muted">(빈 본문)</p>'; pv.hidden = false; this.textContent = '미리보기 닫기'; }
      else { pv.hidden = true; this.textContent = '미리보기'; }
    };
    var pendingId = null; // 같은 화면에서 다시 눌러도 같은 id → 서버가 중복 무시
    f.onsubmit = function (ev) {
      ev.preventDefault();
      var x = values(), btn = f.querySelector('button[type=submit]');
      var body = {
        id: pendingId || (pendingId = newLetterId(settings.from)),
        from: settings.from, to: asList(x.to), cc: asList(x.cc),
        subject: x.subject.trim(), body_md: x.body_md, impact: x.impact, for_program: x.for_program.trim()
      };
      if (!body.to.length) { toast('받는이를 넣으세요'); return; }
      btn.disabled = true; btn.textContent = '보내는 중…';
      api().post(body).then(function (r) {
        store.del(cacheKey('draft'));
        toast('보냈습니다 — ' + ((r && r.id) || body.id));
        goBack();
      }, function (e) {
        if (isNetErr(e)) {
          outbox.add({ kind: 'letter', body: body }); store.del(cacheKey('draft'));
          toast('오프라인 — 보낼 편지함에 두었습니다'); go('#/');
        } else {
          btn.disabled = false; btn.textContent = '보내기';
          toast('보내기 실패: ' + e.message);
        }
      });
    };
  }

  // ───────── 화면: 설정 ─────────
  function vSettings() {
    setBar({ title: '설정', back: true });
    banner(null);
    var ob = outbox.list();
    var pushOk = 'PushManager' in window && 'serviceWorker' in navigator;
    view.innerHTML =
      '<form class="card" id="f">' +
      '<label class="field"><span>보낸이 주소 (내 편지의 from)</span><input name="from" required autocapitalize="off" spellcheck="false" value="' + esc(settings.from) + '"></label>' +
      '<label class="field"><span>게시판 주소 (한 줄에 하나)</span><textarea name="boards" style="min-height:120px" autocapitalize="off" spellcheck="false">' + esc(settings.boards.join('\n')) + '</textarea>' +
      '<div class="hint">서버에 게시판 목록 끝점(/v0/boards)이 있으면 그것을 먼저 쓰고, 없으면 이 목록을 씁니다.</div></label>' +
      '<label class="field"><span>API 주소 (비우면 이 서버)</span><input name="base" type="url" autocapitalize="off" spellcheck="false" value="' + esc(settings.base) + '"></label>' +
      '<button class="btn primary block" type="submit">저장</button></form>' +

      '<div class="card"><div class="section-h" style="margin-top:0">상태</div>' +
      '<p class="small" style="margin:0 0 8px">모드: <b>' + (settings.mock ? '가짜 데이터(web/mock)' : '실제 서버') + '</b> · 판 ' + VERSION + '</p>' +
      '<p class="small" style="margin:0 0 8px" id="health">서버 상태: 확인 중…</p>' +
      '<p class="small" style="margin:0 0 10px">보낼 편지함: ' + ob.length + '건</p>' +
      '<div class="actions" style="margin:0">' +
      (ob.length ? '<button class="btn" type="button" id="flush">지금 보내기</button>' : '') +
      (settings.mock ? '<button class="btn" type="button" id="mreset">가짜 데이터 초기화</button>' : '') +
      '</div></div>' +

      '<div class="card"><div class="section-h" style="margin-top:0">알림(푸시) — 준비 중</div>' +
      '<p class="small muted" style="margin:0 0 10px">푸시 경로(텔레그램 또는 자체 ntfy)는 사용자 결정 대기입니다. 아이폰은 사파리 「공유 → 홈 화면에 추가」로 설치한 뒤에만 웹 푸시를 받을 수 있습니다.' +
      (pushOk ? '' : ' (이 브라우저는 지금 웹 푸시를 지원하지 않습니다 — 홈 화면 앱에서 열어 보세요.)') + '</p>' +
      '<button class="btn block" type="button" disabled>알림 켜기 (준비 중)</button></div>' +

      '<div class="card"><button class="btn block" type="button" id="logout">' + (settings.mock ? '가짜 모드 끝내기' : '토큰 지우고 나가기') + '</button></div>';
    var f = $('#f');
    f.onsubmit = function (ev) {
      ev.preventDefault();
      settings.from = f.from.value.trim() || 'user';
      settings.boards = f.boards.value.split(/[\n,]+/).map(function (s) { return s.trim(); }).filter(Boolean);
      settings.base = f.base.value.trim();
      saveSettings(); store.del(cacheKey('boards')); toast('저장했습니다');
    };
    api().health().then(function (h) {
      $('#health') && ($('#health').textContent = '서버 상태: 정상' + (h && h.version ? ' (' + h.version + ')' : ''));
    }, function (e) { $('#health') && ($('#health').textContent = '서버 상태: ' + e.message); });
    var fl = $('#flush'); if (fl) fl.onclick = function () { outbox.flush().then(function () { route(); }); };
    var mr = $('#mreset'); if (mr) mr.onclick = function () { mock.reset(); ackedLocal = {}; store.del(cacheKey('acked')); toast('초기화했습니다'); };
    $('#logout').onclick = function () {
      if (settings.mock) settings.mock = false; else settings.token = '';
      saveSettings(); go('#/login');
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
  var depth = 0; // 앱 안에서 몇 번 들어왔는지 — 뒤로 단추가 앱 밖으로 나가지 않게
  function route() {
    clearInterval(timer); timer = null;
    window.scrollTo(0, 0);
    var r = parseHash(), p = r.parts;
    if (!loggedIn() && p[0] !== 'login') { current = 'login'; return vLogin(); }
    switch (p[0]) {
      case 'login': current = 'login'; return vLogin();
      case 'b': current = 'letters:' + p[1]; vLetters(p[1]); break;
      case 'l': current = 'letter:' + p[1]; return vLetter(p[1], r.q.b);
      case 'new': current = 'new'; return vCompose(r.q);
      case 'settings': current = 'settings'; return vSettings();
      default: current = 'boards'; vBoards();
    }
    // 목록 화면은 열려 있는 동안 1분마다 새로 본다
    timer = setInterval(function () { if (document.visibilityState === 'visible') refresh(true); }, 60000);
  }
  function refresh(quiet) {
    outbox.flush();
    var y = window.scrollY;
    if (quiet && (current === 'new' || current === 'settings' || current === 'login')) return;
    route(); if (quiet) setTimeout(function () { window.scrollTo(0, y); }, 400);
  }
  function parentHash() {
    var r = parseHash();
    if (r.parts[0] === 'l' && r.q.b) return '#/b/' + encodeURIComponent(r.q.b);
    if (r.parts[0] === 'new' && r.q.b) return '#/b/' + encodeURIComponent(r.q.b);
    return '#/';
  }

  var replacing = false;
  window.addEventListener('hashchange', function () { if (replacing) replacing = false; else depth++; route(); });
  function goBack() {
    if (depth > 0) { depth -= 2; history.back(); }
    else { replacing = true; location.replace(parentHash()); }
  }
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
    if (document.visibilityState === 'visible' && (current === 'boards' || /^letters:/.test(current || ''))) refresh(true);
  });

  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('sw.js').catch(function () { /* http 내부망 등에서 실패해도 앱은 동작 */ });
  }

  // 시험용 노출(브라우저 콘솔·e2e)
  window.BoardMail = { settings: settings, api: api, outbox: outbox, newLetterId: newLetterId, version: VERSION };

  route();
  outbox.flush();
})();
