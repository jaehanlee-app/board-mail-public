// 느린 망·끊김·복귀 시험 (실서버에 붙여)
//   BASE=http://127.0.0.1:8787/web/ TOKEN=<관리자 토큰> node web/tests/network.js
// ① 느린 3G 로 게시판→목록→본문→확인→쓰기  ② 20초 넘는 응답 → 시간 제한 → 대기열 → 같은 id 로 다시(서버 1통)
// ③ 오프라인 중 새로고침(서비스워커 껍데기) → 읽음·상태·쓰기 대기 → 복귀하면 자동 전송·띠 사라짐
// ④ 서버가 잠시 안 됨(모든 /v0 실패) → 마지막 목록 → 살아나면 자동 갱신이 다시 붙어 새 편지 알아챔  ⑤ 절반이 실패하는 망
'use strict';
const { chromium, devices } = require('playwright');
const BASE = process.env.BASE || 'http://127.0.0.1:8787/web/';
const TOKEN = process.env.TOKEN;
if (!TOKEN) { console.error('TOKEN 필요'); process.exit(2); }
const API = BASE.replace(/\/web\/?$/, '');
let fails = 0;
const ok = (c, m) => { if (!c) fails++; console.log((c ? 'PASS ' : 'FAIL ') + m); };
const api = async (method, path, body) => (await fetch(API + path, { method, headers: { Authorization: 'Bearer ' + TOKEN, 'Content-Type': 'application/json' }, body: body ? JSON.stringify(body) : undefined })).json();
const U = 'N' + Date.now().toString(36);
const post = o => api('POST', '/v0/letters', Object.assign({ cc: [], impact: 'medium', for_program: '', body_md: 'x', from: 'role:coordinator' }, o));
const allLetters = async () => { let out = [], since = '0'; for (;;) { const r = await api('GET', '/v0/letters?limit=500&since=' + since); out = out.concat(r.letters); if (!r.has_more) return out; since = r.next_cursor; } };

(async () => {
  const b = await chromium.launch();
  const ctx = await b.newContext({ ...devices['iPhone 13'] });
  const p = await ctx.newPage();
  p.on('pageerror', e => { fails++; console.log('pageerror', e.message); });
  const cdp = await ctx.newCDPSession(p);
  const net = (o) => cdp.send('Network.emulateNetworkConditions', Object.assign({ offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1 }, o));
  await cdp.send('Network.enable');
  await p.goto(BASE);
  await p.evaluate(t => { localStorage.clear(); localStorage.setItem('bm.settings', JSON.stringify({ token: t, refresh: { mode: 'long' } })); }, TOKEN);
  const L = (await post({ to: ['user'], subject: U + ' 느린 망 편지', body_md: '# 느린 망\n\n' + 'ㅁ'.repeat(3000) })).id;
  await p.goto(BASE + '#/'); await p.reload(); await p.waitForSelector('#blist'); await p.waitForTimeout(1500); // 서비스워커 설치

  // ① 느린 3G(왕복 400ms+, 400kbps)
  await net({ latency: 400, downloadThroughput: 50 * 1024, uploadThroughput: 25 * 1024 });
  let t0 = Date.now();
  await p.goto(BASE + '#/'); await p.reload();
  const sawLoading = await p.waitForSelector('.spinner, #blist', { timeout: 30000 }).then(() => true);
  await p.waitForFunction(() => document.querySelector('#bhead') && !/세는 중/.test(document.querySelector('#bhead').textContent), null, { timeout: 60000 });
  ok(sawLoading, '느린 3G: 게시판 목록 ' + (Date.now() - t0) + 'ms (중간에 빈 화면 없음)');
  t0 = Date.now(); await p.goto(BASE + '#/b/user'); await p.waitForSelector('#llist .row', { timeout: 60000 });
  ok(true, '느린 3G: 편지 목록 ' + (Date.now() - t0) + 'ms');
  t0 = Date.now(); await p.goto(BASE + '#/l/' + encodeURIComponent(L) + '?b=user'); await p.waitForSelector('#ack', { timeout: 60000 });
  ok(true, '느린 3G: 본문 ' + (Date.now() - t0) + 'ms');
  t0 = Date.now(); await p.click('#ack'); await p.waitForFunction(() => /✓ 읽음/.test(document.querySelector('#ack').textContent), null, { timeout: 30000 });
  ok((await api('GET', '/v0/letters/' + encodeURIComponent(L))).acks.some(a => a.board === 'user'), '느린 3G: 확인 ' + (Date.now() - t0) + 'ms → 서버 기록');
  await p.goto(BASE + '#/new'); await p.waitForSelector('textarea[name=body_md]');
  await p.fill('input[name=to]', 'role:coordinator'); await p.fill('input[name=subject]', U + ' 느린 망 쓰기'); await p.fill('textarea[name=body_md]', '느림');
  t0 = Date.now(); await p.click('button[type=submit]'); await p.waitForFunction(() => location.hash !== '#/new', null, { timeout: 30000 });
  ok((await allLetters()).filter(l => l.subject === U + ' 느린 망 쓰기').length === 1, '느린 3G: 쓰기 ' + (Date.now() - t0) + 'ms → 서버 1통');
  await net({});

  // ② 응답이 20초를 넘김 → 시간 제한 → 대기열 → 다시 보내도 같은 id → 서버 1통
  let hold = true;
  await ctx.route('**/v0/letters', async (route, req) => {
    if (req.method() === 'POST' && hold && /시간 초과/.test(req.postData() || '')) {
      const resp = await route.fetch();                     // 서버엔 닿았다(저장됨)
      await new Promise(r => setTimeout(r, 24000));         // 그런데 답이 늦게 온다
      try { await route.fulfill({ response: resp }); } catch (e) {}
      return;
    }
    route.fallback();
  });
  await p.goto(BASE + '#/new'); await p.waitForSelector('textarea[name=body_md]');
  await p.fill('input[name=to]', 'role:coordinator'); await p.fill('input[name=subject]', U + ' 시간 초과'); await p.fill('textarea[name=body_md]', '늦은 답');
  t0 = Date.now(); await p.click('button[type=submit]');
  await p.waitForFunction(() => BoardMail.outbox.list().some(x => x.kind === 'letter'), null, { timeout: 30000 });
  ok(Date.now() - t0 >= 19000, '20초 시간 제한 → 보낼 편지함으로 (' + Math.round((Date.now() - t0) / 1000) + '초)');
  hold = false;
  await p.evaluate(() => BoardMail.outbox.flush()); await p.waitForTimeout(1500);
  const same = (await allLetters()).filter(l => l.subject === U + ' 시간 초과');
  ok(same.length === 1 && (await p.evaluate(() => BoardMail.outbox.list().length)) === 0, '다시 보내도 서버 1통(같은 id, duplicate) · 대기열 비움');
  await ctx.unroute('**/v0/letters');

  // ③ 오프라인 중 새로고침 → 화면은 서비스워커로 뜨고 마지막 목록 → 읽음·상태·쓰기 대기 → 복귀하면 자동 전송
  const L2 = (await post({ to: ['user'], subject: U + ' 오프라인 복귀' })).id;
  await p.goto(BASE + '#/b/user'); await p.reload(); await p.waitForSelector('#llist .row');
  await p.goto(BASE + '#/l/' + encodeURIComponent(L2) + '?b=user'); await p.waitForSelector('#ack');
  await ctx.setOffline(true);
  await p.reload(); await p.waitForSelector('#ack', { timeout: 10000 });
  ok(/오프라인/.test(await p.textContent('#banner')), '오프라인 새로고침 → 저장본 + 「오프라인」 띠');
  await p.click('#ack'); await p.waitForTimeout(300);
  await p.click('#stbtn'); await p.waitForTimeout(300);
  await p.goto(BASE + '#/new'); await p.waitForSelector('textarea[name=body_md]');
  await p.fill('input[name=to]', 'role:coordinator'); await p.fill('input[name=subject]', U + ' 오프라인에서 씀'); await p.fill('textarea[name=body_md]', '복귀 시험');
  await p.click('button[type=submit]'); await p.waitForFunction(() => location.hash !== '#/new', null, { timeout: 30000 });
  const kinds = (await p.evaluate(() => BoardMail.outbox.list().map(x => x.kind))).sort().join(',');
  ok(kinds === 'ack,letter,status', '오프라인: 대기열 = ' + kinds);
  await ctx.setOffline(false);
  await p.evaluate(() => window.dispatchEvent(new Event('online')));
  await p.waitForFunction(() => BoardMail.outbox.list().length === 0, null, { timeout: 15000 }).catch(() => {});
  const srv2 = await api('GET', '/v0/letters/' + encodeURIComponent(L2));
  ok(srv2.acks.some(a => a.board === 'user') && srv2.status === 'done' && (await allLetters()).some(l => l.subject === U + ' 오프라인에서 씀'),
    '복귀 → 읽음·상태(done)·편지 모두 서버에 반영');
  ok(!(await p.isVisible('#banner')), '복귀 → 「오프라인」 띠 사라짐');

  // ④ 서버가 잠시 안 됨 → 마지막 목록 → 살아나면 자동 갱신이 다시 붙어 새 편지를 알아챔
  await p.goto(BASE + '#/'); await p.reload(); await p.waitForFunction(() => document.querySelector('#bhead') && !/세는 중/.test(document.querySelector('#bhead').textContent));
  await ctx.route('**/v0/**', r => r.abort('connectionrefused'));
  await p.click('#refresh'); await p.waitForTimeout(1500);
  ok(/오프라인/.test(await p.textContent('#banner').catch(() => '')) && (await p.$$('#blist li[data-a]')).length > 3, '서버 다운 → 마지막 게시판 목록 + 띠');
  await p.waitForTimeout(3000);
  await ctx.unroute('**/v0/**');
  const e0 = await p.evaluate(() => BoardMail.events.length);
  await p.waitForTimeout(6000); // 장기 폴링은 실패하면 5초 뒤 다시 붙는다
  await post({ to: ['user'], subject: U + ' 살아난 뒤' });
  await p.waitForFunction(e => BoardMail.events.length > e, e0, { timeout: 15000 }).catch(() => {});
  ok((await p.evaluate(() => BoardMail.events.length)) > e0, '서버가 살아나면 자동 갱신이 다시 붙어 새 편지 알아챔');

  // ⑤ 절반이 실패하는 망에서 편지 5통 쓰기 → 결국 5통, 중복 없음
  let n = 0;
  await ctx.route('**/v0/letters', r => (r.request().method() === 'POST' && (n++ % 2 === 0)) ? r.abort('connectionreset') : r.fallback());
  for (let i = 0; i < 5; i++) {
    await p.goto(BASE + '#/new'); await p.waitForSelector('textarea[name=body_md]');
    await p.fill('input[name=to]', 'role:coordinator'); await p.fill('input[name=subject]', U + ' 불안정 ' + i); await p.fill('textarea[name=body_md]', 'x');
    await p.click('button[type=submit]'); await p.waitForFunction(() => location.hash !== '#/new', null, { timeout: 30000 });
  }
  for (let k = 0; k < 6 && (await p.evaluate(() => BoardMail.outbox.list().length)); k++) { await p.evaluate(() => BoardMail.outbox.flush()); await p.waitForTimeout(400); }
  await ctx.unroute('**/v0/letters');
  await p.evaluate(() => BoardMail.outbox.flush()); await p.waitForTimeout(800);
  const flaky = (await allLetters()).filter(l => l.subject.startsWith(U + ' 불안정 '));
  ok(flaky.length === 5 && new Set(flaky.map(l => l.subject)).size === 5, '절반 실패하는 망: 5통 쓰기 → 서버 ' + flaky.length + '통, 중복 없음');

  await b.close();
  console.log(fails ? `\n실패 ${fails}` : '\n모두 통과');
  process.exit(fails ? 1 : 0);
})();
