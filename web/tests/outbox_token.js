// 오프라인 대기열 중복·유실, 토큰 유실 시험 (실서버에 붙여)
//   BASE=http://127.0.0.1:8787/web/ TOKEN=<관리자 토큰> node web/tests/outbox_token.js
'use strict';
const { chromium, devices } = require('playwright');
const BASE = process.env.BASE || 'http://127.0.0.1:8787/web/';
const TOKEN = process.env.TOKEN;
if (!TOKEN) { console.error('TOKEN 필요'); process.exit(2); }
let fails = 0;
const ok = (c, m) => { if (!c) fails++; console.log((c ? 'PASS ' : 'FAIL ') + m); };

(async () => {
  const b = await chromium.launch();
  const ctx = await b.newContext({ ...devices['iPhone 13'] });
  const posts = [];
  let OFF = false;
  const setOff = async v => { OFF = v; await ctx.setOffline(v); };
  await ctx.route('**/v0/letters', async (route, req) => {
    if (req.method() !== 'POST') return route.continue();
    if (OFF) return route.abort('internetdisconnected');
    const body = JSON.parse(req.postData());
    if (body.subject && body.subject.includes('느림')) await new Promise(r => setTimeout(r, 1500));
    try { const resp = await route.fetch(); posts.push(body.id); await route.fulfill({ response: resp }); } // 서버에 닿은 것만 센다
    catch (e) { await route.abort('internetdisconnected'); }
  });
  const p = await ctx.newPage();
  p.on('pageerror', e => { fails++; console.log('pageerror', e.message); });
  p.on('dialog', d => d.dismiss()); // 확인 창은 「취소」
  await p.goto(BASE);
  await p.evaluate(t => { localStorage.clear(); localStorage.setItem('bm.settings', JSON.stringify({ token: t })); }, TOKEN);
  await p.goto(BASE + '#/'); await p.reload(); await p.waitForSelector('#blist');
  const ob = () => p.evaluate(() => BoardMail.outbox.list());
  const uniq = 'T' + Date.now();

  // ① 오프라인 ack 두 번 → 대기열 1건
  await p.goto(BASE + '#/b/user'); await p.waitForSelector('#llist');
  await setOff(true);
  await p.evaluate(() => { BoardMail.outbox.add({ kind: 'ack', id: 'X1' }); BoardMail.outbox.add({ kind: 'ack', id: 'X1' }); });
  ok((await ob()).filter(x => x.id === 'X1').length === 1, '같은 편지 ack 두 번 → 대기열 1건');
  await p.evaluate(() => BoardMail.outbox.save([]));

  // ② 오프라인 편지 → 대기열, 연결되면 한 번만 보냄(같은 id)
  await p.goto(BASE + '#/new'); await p.waitForSelector('textarea');
  await p.fill('input[name=to]', 'role:coordinator'); await p.fill('input[name=subject]', uniq + ' 오프라인 느림'); await p.fill('textarea', '본문');
  await p.click('button[type=submit]');
  await p.waitForFunction(() => location.hash !== '#/new', null, { timeout: 8000 }).catch(() => {});
  const q = await ob(); ok(q.length === 1 && q[0].kind === 'letter', '오프라인 편지 → 대기열 1건 (toast: ' + await p.textContent('#toast') + ', hash ' + await p.evaluate(() => location.hash) + ')');
  if (!q.length) { await b.close(); process.exit(1); }
  const lid = q[0].body.id;
  await setOff(false);
  // 보내는 도중(느린 POST)에 새 항목이 쌓여도 지워지면 안 된다
  const fl = p.evaluate(() => BoardMail.outbox.flush());
  await p.waitForTimeout(300);
  await p.evaluate(u => BoardMail.outbox.add({ kind: 'letter', body: { id: u + '-later', from: 'user', to: ['role:coordinator'], cc: [], subject: u + ' 나중', body_md: 'x', impact: '', for_program: '' } }), uniq);
  // 같은 때 online 이벤트·두 번째 flush 가 겹쳐도 한 번만
  await p.evaluate(() => { window.dispatchEvent(new Event('online')); BoardMail.outbox.flush(); });
  await fl; await p.waitForTimeout(2500);
  ok(posts.filter(x => x === lid).length === 1, '느린 전송 중 겹친 flush → 같은 편지 POST 1번 (' + posts.filter(x => x === lid).length + ')');
  ok(posts.includes(uniq + '-later'), '보내는 중에 쌓인 항목도 보냄(유실 없음)');
  ok((await ob()).length === 0, '대기열 비움');

  // ②-2 입력 직후(임시저장 0.3초 전) 보내도, 다음 「새 편지」에 보낸 내용이 되살아나지 않는다(다른 id 로 또 보내는 중복 방지)
  await p.goto(BASE + '#/new'); await p.waitForSelector('textarea[name=body_md]');
  await p.fill('input[name=to]', 'role:coordinator'); await p.fill('input[name=subject]', uniq + ' 빠른 전송'); await p.fill('textarea[name=body_md]', '빠르게');
  await p.click('button[type=submit]'); await p.waitForFunction(() => location.hash !== '#/new', null, { timeout: 8000 }); await p.waitForTimeout(600);
  await p.goto(BASE + '#/new'); await p.waitForSelector('textarea[name=body_md]');
  ok((await p.inputValue('input[name=subject]')) === '', '보낸 뒤 새 편지 화면은 비어 있음(되살아난 초안 없음)');

  // ③ 창 둘이 동시에 flush → 같은 id 를 두 번 보내지 않음
  const p2 = await ctx.newPage(); await p2.goto(BASE + '#/settings'); await p2.waitForSelector('#nen');
  await p.evaluate(u => BoardMail.outbox.add({ kind: 'letter', body: { id: u + '-tabs', from: 'user', to: ['role:coordinator'], cc: [], subject: u + ' 창둘 느림', body_md: 'x', impact: '', for_program: '' } }), uniq);
  await Promise.all([p.evaluate(() => BoardMail.outbox.flush()), p2.evaluate(() => BoardMail.outbox.flush())]);
  await p.waitForTimeout(2000);
  ok(posts.filter(x => x === uniq + '-tabs').length === 1, '창 둘 동시 flush → POST 1번 (' + posts.filter(x => x === uniq + '-tabs').length + ')');
  await p2.close();

  // ④ 서버가 거절(400)한 편지는 버리지 않고 「보내지 못함」으로
  await p.evaluate(u => BoardMail.outbox.add({ kind: 'letter', body: { id: u + '-bad', from: 'user', to: ['all', 'role:coordinator'], cc: [], subject: u + ' 거절될 편지', body_md: '지키고 싶은 본문', impact: '', for_program: '' } }), uniq);
  await p.evaluate(() => BoardMail.outbox.flush()); await p.waitForTimeout(500);
  const failed = await p.evaluate(() => BoardMail.outbox.failed());
  ok(failed.some(x => x.item.body.body_md === '지키고 싶은 본문'), '400 거절 → 보내지 못함에 본문 보관: ' + (failed[0] && failed[0].error));
  await p.goto(BASE + '#/settings'); await p.waitForSelector('[data-fedit]');
  await p.click('[data-fedit]'); await p.waitForSelector('textarea[name=body_md]');
  const tv = await p.inputValue('textarea[name=body_md]');
  ok(tv === '지키고 싶은 본문', '「다시 쓰기」 → 쓰기 화면에 본문 복원' + (tv === '지키고 싶은 본문' ? '' : ' (지금: ' + JSON.stringify(tv) + ', 받는이 ' + await p.inputValue('input[name=to]') + ')'));

  // ⑤ 토큰: 틀린 토큰으로 로그인 시도해도 저장된 토큰은 그대로
  await p.goto(BASE + '#/login'); await p.waitForSelector('input[name=token]');
  await p.fill('input[name=token]', 'bmt_wrong'); await p.click('button[type=submit]'); await p.waitForSelector('#err:not([hidden])');
  const st1 = await p.evaluate(() => JSON.parse(localStorage.getItem('bm.settings')).token);
  ok(st1 === TOKEN, '틀린 토큰 시도 뒤 저장 토큰 유지');
  await p.goto(BASE + '#/settings'); await p.waitForSelector('[data-fs]');
  await p.click('[data-fs="1.15"]');
  ok(await p.evaluate(() => JSON.parse(localStorage.getItem('bm.settings')).token) === TOKEN, '그 뒤 다른 설정 저장해도 토큰 유지');
  ok(await p.evaluate(() => BoardMail.settings.token) === null || await p.evaluate(t => BoardMail.settings.token === t, TOKEN), '메모리 토큰도 맞는 것');
  // 「토큰 지우고 나가기」에서 취소 → 유지
  await p.click('#logout'); await p.waitForSelector('.sheet'); await p.click('.sheet [data-a="0"]'); await p.waitForTimeout(200);
  ok(await p.evaluate(() => JSON.parse(localStorage.getItem('bm.settings')).token) === TOKEN, '나가기 확인 창에서 취소 → 토큰 유지');
  // 다른 창에서 가짜 모드 주소(?mock=1)로 열고 설정 저장해도 실제 토큰·모드는 그대로
  const p3 = await ctx.newPage(); await p3.goto(BASE + '?mock=1#/settings'); await p3.waitForSelector('[data-fs]');
  await p3.click('[data-fs="1"]');
  const st3 = await p.evaluate(() => JSON.parse(localStorage.getItem('bm.settings')));
  ok(st3.token === TOKEN && !st3.mock, '?mock=1 창에서 설정 저장 → 토큰 유지, 가짜 모드 저장 안 됨');
  await p3.close();
  // 401 이 나도 토큰은 지우지 않고 다시 입력 화면(미리 채움)
  await ctx.route('**/v0/boards/**', r => r.fulfill({ status: 401, contentType: 'application/json', body: '{"error":"unauthorized","message":"x"}' }));
  await p.goto(BASE + '#/b/role%3Ameta'); await p.reload(); await p.waitForSelector('input[name=token]');
  ok((await p.inputValue('input[name=token]')) === TOKEN && await p.evaluate(() => JSON.parse(localStorage.getItem('bm.settings')).token) === TOKEN, '401 → 토큰 화면, 토큰은 미리 채워짐·저장 유지');

  // ── 검토 2회차에서 고친 것 ──
  await ctx.unroute('**/v0/boards/**');
  // ⑥ 보내다가(느린 응답) 화면을 떠났다 다시 열면 같은 id, 늦은 응답이 다른 화면을 끌고 가지 않음
  await p.goto(BASE + '#/new'); await p.waitForSelector('textarea[name=body_md]');
  await p.fill('input[name=to]', 'role:coordinator'); await p.fill('input[name=subject]', uniq + ' 떠남 느림'); await p.fill('textarea[name=body_md]', '떠남');
  await p.click('button[type=submit]'); await p.waitForTimeout(200);
  await p.goto(BASE + '#/settings'); await p.waitForSelector('#nen');
  const d1 = await p.evaluate(() => JSON.parse(localStorage.getItem('bm.cache.draft') || 'null'));
  await p.waitForTimeout(1800); // 첫 요청 응답 도착
  ok((await p.evaluate(() => location.hash)) === '#/settings', '늦은 전송 응답이 설정 화면을 끌고 가지 않음');
  await p.goto(BASE + '#/new'); await p.waitForSelector('textarea[name=body_md]');
  const sub2 = await p.inputValue('input[name=subject]');
  if (sub2) { await p.click('button[type=submit]'); await p.waitForTimeout(2200); }
  const sentIds = posts.filter(x => d1 && x === d1._id);
  ok(d1 && d1._id && posts.filter(x => x.includes('떠남')).length === 0 && sentIds.length >= 1 && new Set(posts.filter(x => x === d1._id)).size === 1,
    '떠났다 다시 와도 같은 id (' + (d1 && d1._id) + ', POST ' + sentIds.length + '번, 초안 재표시=' + !!sub2 + ')');

  // ⑦ 늦은 ack 응답이 다른 편지 화면을 「읽음」으로 바꾸지 않음
  await ctx.route('**/ack', async r => { await new Promise(x => setTimeout(x, 1200)); r.continue(); });
  await p.goto(BASE + '#/b/role%3Ateam-infra'); await p.waitForSelector('#llist'); await p.click('[data-f=all]');
  const hrefs = await p.$$eval('#llist .row', r => r.map(a => a.getAttribute('href')));
  await p.goto(BASE + hrefs[0]); await p.waitForSelector('#ack');
  if (await p.isEnabled('#ack')) await p.click('#ack');
  await p.goto(BASE + hrefs[1]); await p.waitForSelector('#ack');
  const before = await p.textContent('#ack'); await p.waitForTimeout(1600);
  ok((await p.textContent('#ack')) === before, '늦은 ack 응답이 다른 편지의 단추를 안 바꿈 (' + before.trim() + ')');
  await ctx.unroute('**/ack');

  // ⑧ 바로 연 깊은 주소 → 편지 → 쓸어 넘기기 뒤로 → 앱 「뒤로」 = 게시판 목록(앱 밖으로 안 나감)
  const p4 = await ctx.newPage(); p4.on('dialog', d => d.dismiss());
  await p4.goto(BASE + '#/b/role%3Ameta'); await p4.waitForSelector('#llist .row, #llist .empty');
  await p4.click('[data-f=all]'); await p4.click('#llist .row'); await p4.waitForSelector('.md');
  await p4.goBack(); await p4.waitForSelector('#llist');
  await p4.click('#back'); await p4.waitForTimeout(400);
  ok(p4.url().startsWith(BASE) && (await p4.evaluate(() => location.hash)) === '#/', '쓸어 넘기기 뒤 앱 「뒤로」 → ' + await p4.evaluate(() => location.hash));
  await p4.close();

  // ⑨ 같은 항목이 5xx 를 3번 받으면 「보내지 못함」으로 옮기고 뒤 항목은 나간다
  await ctx.route('**/v0/letters', async (route, req) => {
    if (req.method() === 'POST' && JSON.parse(req.postData()).subject.includes('서버오류')) return route.fulfill({ status: 500, contentType: 'application/json', body: '{"error":"x","message":"서버 오류"}' });
    route.fallback();
  });
  await p.evaluate(u => {
    BoardMail.outbox.add({ kind: 'letter', body: { id: u + '-5xx', from: 'user', to: ['role:coordinator'], cc: [], subject: u + ' 서버오류', body_md: 'x', impact: '', for_program: '' } });
    BoardMail.outbox.add({ kind: 'letter', body: { id: u + '-after5xx', from: 'user', to: ['role:coordinator'], cc: [], subject: u + ' 뒤 항목', body_md: 'x', impact: '', for_program: '' } });
  }, uniq);
  for (let k = 0; k < 4; k++) { await p.evaluate(() => BoardMail.outbox.flush()); await p.waitForTimeout(150); }
  ok((await p.evaluate(() => BoardMail.outbox.failed())).some(x => x.item.body.id.endsWith('-5xx')) && posts.includes(uniq + '-after5xx'), '5xx 3번 → 보내지 못함, 뒤 항목은 보냄');

  // ⑩ 서버에 닿지 않을 때 넣은 다른 토큰은 저장된 토큰을 덮지 않음
  await setOff(true);
  await p.goto(BASE + '#/login'); await p.waitForSelector('input[name=token]');
  await p.fill('input[name=token]', 'bmt_typo'); await p.click('button[type=submit]'); await p.waitForTimeout(2500);
  ok(await p.evaluate(() => JSON.parse(localStorage.getItem('bm.settings')).token) === TOKEN, '오프라인에서 넣은 다른 토큰 → 저장 토큰 유지');
  await setOff(false);
  await b.close();
  console.log(fails ? `\n실패 ${fails}` : '\n모두 통과');
  process.exit(fails ? 1 : 0);
})();
