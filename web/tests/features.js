// 사용자 기능 시험 (실서버 v1 에 붙여)
//   BASE=http://127.0.0.1:8787/web/ TOKEN=<관리자 토큰> node web/tests/features.js
// 답장/전체 답장, 상태 open↔done(오프라인 대기열 포함), 일괄 읽음, 최근 활동순, 자동 갱신(장기·짧은 폴링), 긴 본문 접기,
// 옛 서버(contract 없음)의 /v0/boards unread 를 내 수로 믿지 않기.
'use strict';
const { chromium, devices } = require('playwright');
const BASE = process.env.BASE || 'http://127.0.0.1:8787/web/';
const TOKEN = process.env.TOKEN;
if (!TOKEN) { console.error('TOKEN 필요'); process.exit(2); }
const API = BASE.replace(/\/web\/?$/, '');
let fails = 0;
const ok = (c, m) => { if (!c) fails++; console.log((c ? 'PASS ' : 'FAIL ') + m); };
async function api(method, path, body) {
  const r = await fetch(API + path, { method, headers: { Authorization: 'Bearer ' + TOKEN, 'Content-Type': 'application/json' }, body: body ? JSON.stringify(body) : undefined });
  return r.json();
}
const U = 'F' + Date.now().toString(36);
const post = (o) => api('POST', '/v0/letters', Object.assign({ cc: [], impact: 'medium', for_program: '', body_md: 'x' }, o));
const boardLetters = async (b, q) => (await api('GET', '/v0/boards/' + b.replace(':', '__') + '/letters?limit=500' + (q || ''))).letters;

(async () => {
  const b = await chromium.launch();
  const ctx = await b.newContext({ ...devices['iPhone 13'] });
  const p = await ctx.newPage();
  p.on('pageerror', e => { fails++; console.log('pageerror', e.message); });
  p.on('dialog', d => d.accept());
  await p.goto(BASE);
  await p.evaluate(t => { localStorage.clear(); localStorage.setItem('bm.settings', JSON.stringify({ token: t, refresh: { mode: 'long' } })); }, TOKEN);

  // 준비: 편지 몇 통
  const L1 = (await post({ from: 'role:coordinator', to: ['user'], cc: ['role:lead', 'proj:server-tools'], subject: U + ' 답장 시험' })).id;
  const L2 = (await post({ from: 'user', to: ['proj:client-tools'], cc: ['role:coordinator'], subject: U + ' 내가 보낸 것' })).id;
  const long = '# 긴 편지\n\n' + Array.from({ length: 300 }, (_, i) => '- 줄 ' + (i + 1)).join('\n');
  const L3 = (await post({ from: 'role:lead', to: ['user'], subject: U + ' 긴 본문', body_md: long })).id;
  for (let i = 0; i < 3; i++) await post({ from: 'proj:e2e', to: ['role:coordinator'], subject: U + ' 일괄 ' + i });

  // ① 답장: 보낸이에게 / 전체 답장: 나머지를 참조로 / 내가 보낸 편지의 답장은 원래 받는이에게
  await p.goto(BASE + '#/l/' + encodeURIComponent(L1) + '?b=user'); await p.reload(); await p.waitForSelector('.md');
  await p.click('a.btn:has-text("답장") >> nth=0'); await p.waitForSelector('textarea[name=body_md]');
  ok((await p.inputValue('input[name=to]')) === 'role:coordinator' && (await p.inputValue('input[name=cc]')) === '', '답장 → 받는이 = 원 보낸이, 참조 없음');
  ok((await p.inputValue('input[name=subject]')).startsWith('Re: '), '답장 제목 Re:');
  await p.goto(BASE + '#/l/' + encodeURIComponent(L1) + '?b=user'); await p.waitForSelector('.md');
  await p.click('a.btn:has-text("전체 답장")'); await p.waitForSelector('textarea[name=body_md]');
  ok((await p.inputValue('input[name=to]')) === 'role:coordinator' && (await p.inputValue('input[name=cc]')) === 'role:lead, proj:server-tools', '전체 답장 → 참조 = 나머지(나 빼고): ' + await p.inputValue('input[name=cc]'));
  await p.goto(BASE + '#/l/' + encodeURIComponent(L2) + '?b=*'); await p.waitForSelector('.md');
  await p.click('a.btn:has-text("답장") >> nth=0'); await p.waitForSelector('textarea[name=body_md]');
  ok((await p.inputValue('input[name=to]')) === 'proj:client-tools', '내가 보낸 편지의 답장 → 원래 받는이');
  await p.click('#back'); await p.waitForTimeout(200);
  ok(await p.evaluate(() => location.hash) === '#/all', '전체에서 연 편지의 답장 「뒤로」 → 전체');

  // ② 상태 open → done → open, 서버 반영·이력
  await p.goto(BASE + '#/l/' + encodeURIComponent(L1) + '?b=user'); await p.waitForSelector('#stbtn');
  ok((await p.textContent('#stv')) === 'open', '처음 상태 open');
  await p.click('#stbtn'); await p.waitForFunction(() => document.querySelector('#stv').textContent === 'done');
  let srv = await api('GET', '/v0/letters/' + encodeURIComponent(L1));
  ok(srv.status === 'done' && srv.status_by === 'user', '「처리 완료」 → 서버 status done, by user');
  await p.reload(); await p.waitForSelector('#stbtn');
  ok((await p.textContent('#stv')) === 'done' && /다시 열기/.test(await p.textContent('#stbtn')), '다시 열어도 done, 단추는 「다시 열기」');
  ok(/done user/.test(await p.textContent('.meta')), '상태 이력 표시');
  await p.click('#stbtn'); await p.waitForFunction(() => document.querySelector('#stv').textContent === 'open');
  ok((await api('GET', '/v0/letters/' + encodeURIComponent(L1))).status === 'open', '「다시 열기」 → 서버 open');
  // 오프라인에서 상태 바꾸기 → 대기열 → 연결되면 반영(같은 편지 두 번 바꾸면 마지막 값만)
  await ctx.setOffline(true);
  await p.click('#stbtn'); await p.waitForTimeout(300);
  await p.click('#stbtn'); await p.waitForTimeout(300);
  await p.click('#stbtn'); await p.waitForTimeout(300);
  const q = await p.evaluate(() => BoardMail.outbox.list().filter(x => x.kind === 'status'));
  ok(q.length === 1 && q[0].status === 'done', '오프라인 상태 3번 → 대기열 1건(마지막 값 done)');
  await ctx.setOffline(false); await p.evaluate(() => window.dispatchEvent(new Event('online'))); await p.waitForTimeout(1500);
  ok((await api('GET', '/v0/letters/' + encodeURIComponent(L1))).status === 'done', '연결되면 서버 done');

  // ②-2 상태를 바꾼 직후 답장해도 받는이가 채워짐 / 저장본이 없어도 서버에서 받아 채움
  await p.goto(BASE + '#/l/' + encodeURIComponent(L1) + '?b=user'); await p.waitForSelector('#stbtn');
  await p.click('#stbtn'); await p.waitForTimeout(500);
  await p.click('a.btn:has-text("답장") >> nth=0'); await p.waitForSelector('textarea[name=body_md]');
  ok((await p.inputValue('input[name=to]')) === 'role:coordinator', '상태 바꾼 직후 답장 → 받는이 채워짐');
  await p.evaluate(id => localStorage.removeItem('bm.cache.letter.' + id), L1);
  await p.goto(BASE + '#/new?reply=' + encodeURIComponent(L1) + '&all=1'); await p.reload();
  await p.waitForFunction(() => document.querySelector('input[name=to]') && document.querySelector('input[name=to]').value, null, { timeout: 5000 }).catch(() => {});
  ok((await p.inputValue('input[name=to]')) === 'role:coordinator' && /role:lead/.test(await p.inputValue('input[name=cc]')), '저장본 없이 연 답장 → 서버에서 받아 채움');

  // ③ 안 읽음 일괄 읽음(게시판 하나 → v1 한 번 요청)
  const before = (await boardLetters('role:coordinator', '&state=unread&reader=user')).length;
  const reqs = [];
  p.on('request', r => { if (r.method() === 'POST' && /\/ack$/.test(r.url())) reqs.push(r.url()); });
  await p.goto(BASE + '#/b/role%3Ameta'); await p.waitForSelector('#ackall');
  await p.click('#ackall'); await p.click('.sheet [data-a="1"]'); await p.waitForFunction(() => !document.querySelector('#ackall'), null, { timeout: 8000 });
  const after = (await boardLetters('role:coordinator', '&state=unread&reader=user')).length;
  ok(before > 0 && after === 0, '일괄 읽음 → 서버 내 기준 안 읽음 ' + before + ' → ' + after);
  ok(reqs.length === 1 && /\/boards\/role__coordinator\/ack$/.test(reqs[0]), '요청 1번(POST /v0/boards/role__coordinator/ack)');
  ok((await boardLetters('role:coordinator', '&state=unread')).length > 0, '직원(role:coordinator) 쪽 미처리는 그대로');

  // ④ 최근 활동순: 방금 편지 받은 게시판이 user 다음 첫째
  await post({ from: 'role:coordinator', to: ['proj:p29'], subject: U + ' 활동' });
  await p.goto(BASE + '#/'); await p.waitForSelector('#bs');
  await p.selectOption('#bs', 'activity'); await p.waitForTimeout(300);
  let order = await p.$$eval('#blist > li', l => l.map(x => x.getAttribute('data-a')));
  ok(order[0] === 'user' && order[1] === 'proj:p29', '최근 활동순: ' + order.slice(0, 3).join(', '));
  ok(/최근 활동 \d/.test(await p.textContent('#blist')), '게시판 줄에 최근 활동 시각');

  // ⑤ 자동 갱신 — 장기 폴링: 게시판 목록을 보는 중 user 앞 편지 → 2초 안에 수가 바뀜
  await p.reload(); await p.waitForFunction(() => document.querySelector('#bhead') && !/세는 중/.test(document.querySelector('#bhead').textContent));
  await p.waitForTimeout(800);
  const n0 = +(await p.$eval('li[data-a="user"] .count', e => e.textContent));
  const t0 = Date.now();
  await post({ from: 'role:coordinator', to: ['user'], subject: U + ' 장기 폴링' });
  await p.waitForFunction(n => +(document.querySelector('li[data-a="user"] .count') || {}).textContent === n + 1, n0, { timeout: 8000 }).catch(() => {});
  const n1 = +(await p.$eval('li[data-a="user"] .count', e => e.textContent));
  ok(n1 === n0 + 1, '장기 폴링: 새 편지 → ' + (Date.now() - t0) + 'ms 뒤 user ' + n0 + ' → ' + n1);
  // 장기 폴링 중 다른 게시판 앞 편지 → 그 게시판을 보고 있으면 바로
  await p.goto(BASE + '#/b/proj%3Aboard-client'); await p.waitForSelector('#llist'); await p.waitForTimeout(800);
  const c0 = (await p.$$('#llist .row')).length;
  await post({ from: 'role:coordinator', to: ['proj:client-tools'], subject: U + ' 보는 게시판' });
  await p.click('[data-f=all]').catch(() => {});
  await p.waitForFunction(c => document.querySelectorAll('#llist .row').length > c || /보는 게시판/.test(document.body.innerText), c0, { timeout: 8000 }).catch(() => {});
  ok(/보는 게시판/.test(await p.textContent('#view')), '장기 폴링: 보고 있는 게시판의 새 편지 바로 보임');
  // 짧은 폴링(5초)
  await p.goto(BASE + '#/settings'); await p.waitForSelector('#rmode');
  await p.evaluate(() => { BoardMail.settings.refresh = { mode: 'short', sec: 5 }; BoardMail.watcher.cursor = null; BoardMail.watcher.start(); });
  await p.goto(BASE + '#/'); await p.waitForSelector('#blist'); await p.waitForTimeout(1500);
  const e0 = await p.evaluate(() => BoardMail.events.length);
  await post({ from: 'role:coordinator', to: ['proj:e2e'], subject: U + ' 짧은 폴링' });
  await p.waitForFunction(e => BoardMail.events.length > e, e0, { timeout: 9000 }).catch(() => {});
  ok((await p.evaluate(() => BoardMail.events.length)) > e0, '짧은 폴링(5초): 아무 게시판의 새 편지도 알아챔');
  // 끔
  await p.evaluate(() => { BoardMail.settings.refresh = { mode: 'off' }; BoardMail.watcher.start(); });
  ok((await p.evaluate(() => BoardMail.watcher.state)) === '꺼짐', '자동 갱신 끔');

  // ⑥ 긴 본문 접기
  await p.goto(BASE + '#/l/' + encodeURIComponent(L3) + '?b=user'); await p.waitForSelector('.md');
  ok(await p.$('#fold.folded') !== null && /전체 보기 \(\d+줄\)/.test(await p.textContent('#unfold')), '긴 본문 → 접힘 + 「' + await p.textContent('#unfold') + '」');
  const h0 = await p.$eval('#fold', e => e.getBoundingClientRect().height);
  await p.click('#unfold');
  const h1 = await p.$eval('#fold', e => e.getBoundingClientRect().height);
  ok(h1 > h0 * 1.5 && !(await p.$('#fold.folded')), '「전체 보기」 → 펼침 (' + Math.round(h0) + ' → ' + Math.round(h1) + 'px)');
  await p.goto(BASE + '#/l/' + encodeURIComponent(L1) + '?b=user'); await p.waitForSelector('.md');
  ok(!(await p.$('#fold.folded')), '짧은 본문은 안 접음');

  // ⑦ 옛 서버(health 에 contract 없음)가 /v0/boards 에 직원 기준 unread 를 주면 그 수를 믿지 않고 내 기준으로 센다
  const p2 = await (await b.newContext({ ...devices['iPhone 13'] })).newPage();
  await p2.route('**/v0/health', async r => { const res = await r.fetch(); const j = await res.json(); delete j.contract; r.fulfill({ response: res, json: j }); });
  await p2.route('**/v0/boards?*', async r => { const res = await r.fetch(); const j = await res.json(); j.boards.forEach(x => x.unread = 999); r.fulfill({ response: res, json: j }); });
  await p2.goto(BASE); await p2.evaluate(t => localStorage.setItem('bm.settings', JSON.stringify({ token: t, refresh: { mode: 'off' } })), TOKEN);
  await p2.goto(BASE + '#/'); await p2.reload();
  await p2.waitForFunction(() => document.querySelector('#bhead') && !/세는 중/.test(document.querySelector('#bhead').textContent), null, { timeout: 15000 });
  const cnts = await p2.$$eval('#blist .count', l => l.map(x => x.textContent));
  ok(cnts.length && !cnts.includes('999'), '옛 서버의 unread(999) 를 내 수로 안 씀 → ' + cnts.slice(0, 4).join(','));

  await b.close();
  console.log(fails ? `\n실패 ${fails}` : '\n모두 통과');
  process.exit(fails ? 1 : 0);
})();
