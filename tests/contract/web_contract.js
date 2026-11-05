// 폰 웹(web/) × 실제 서버 계약 시험 — Playwright(Chromium). test_web.py 가 부른다.
// 쓰는 법: node web_contract.js <서버 URL> <관리자 토큰> <미리 올린 편지 id> <그 편지 게시판>
// 결과: 마지막 줄에 JSON {ok, steps:[...], sent_id, error?}
const { chromium } = require('playwright');
const [, , base, token, lid, board] = process.argv;
const steps = [];
const step = (s) => steps.push(s);

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  const apiErrors = [];
  page.on('response', (r) => { if (r.url().includes('/v0/') && r.status() >= 400) apiErrors.push(r.status() + ' ' + r.url()); });
  let sentId = null;
  try {
    // 1) 틀린 토큰 → 오류 문구, 화면 그대로
    await page.goto(base + '/web/');
    await page.fill('input[name=token]', 'wrong-token');
    await page.click('button[type=submit]');
    await page.waitForSelector('#err:not([hidden])');
    const err = await page.textContent('#err');
    if (!/토큰이 맞지 않습니다/.test(err)) throw new Error('틀린 토큰 문구: ' + err);
    step('wrong-token');
    apiErrors.length = 0;          // 틀린 토큰의 401 은 기대한 것 — 여기부터는 오류 응답 0

    // 2) 관리자 토큰 → 게시판 목록(GET /v0/boards)
    await page.fill('input[name=token]', token);
    await page.click('button[type=submit]');
    await page.waitForSelector('a.row[href^="#/b/"]');
    const boards = await page.$$eval('a.row[href^="#/b/"] .t', (els) => els.map((e) => e.textContent));
    for (const b of ['role:coordinator', 'role:lead', 'proj:client-tools']) if (!boards.includes(b)) throw new Error('게시판 없음 ' + b + ' / ' + boards);
    step('boards');

    // 3) 게시판 → 편지 목록
    await page.click('a.row[href="#/b/' + encodeURIComponent(board) + '"]');
    const sel = 'a.row[href^="#/l/' + encodeURIComponent(lid) + '"]';
    await page.waitForSelector(sel);
    step('letters');

    // 4) 본문 → 확인(ack)
    await page.click(sel);
    await page.waitForSelector('#ack');
    const body = await page.textContent('#view');
    if (!body.includes('폰 계약 본문')) throw new Error('본문 안 보임');
    await page.click('#ack');
    await page.waitForSelector('#ack[disabled]');
    step('ack');

    // 5) 다시 열어도 확인함(서버 acks[] 의 board "user")
    await page.evaluate(() => { for (const k of Object.keys(localStorage)) if (k.includes('acked') || k.includes('letter.')) localStorage.removeItem(k); });
    await page.reload();
    await page.waitForSelector('#ack');
    const label = await page.textContent('#ack');
    const disabled = await page.$eval('#ack', (b) => b.disabled);
    if (!/확인함|읽음/.test(label) || !disabled) throw new Error('새로 열면 확인 상태가 사라짐: ' + label);
    step('ack-persist');

    // 6) 새 편지 쓰기 → POST /v0/letters (from user)
    await page.goto(base + '/web/#/new');
    await page.waitForSelector('form#f input[name=to]');
    await page.fill('input[name=to]', 'role:coordinator');
    await page.fill('input[name=subject]', '폰에서 보냄');
    await page.fill('textarea[name=body_md]', '폰 본문');
    const [resp] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith('/v0/letters') && r.request().method() === 'POST'),
      page.click('form#f button[type=submit]'),
    ]);
    const j = await resp.json();
    if (resp.status() !== 201) throw new Error('보내기 ' + resp.status() + ' ' + JSON.stringify(j));
    sentId = j.id;
    step('compose');
    const bad = apiErrors;
    if (bad.length) throw new Error('API 오류 응답: ' + bad.join(', '));
    console.log(JSON.stringify({ ok: true, steps, sent_id: sentId }));
  } catch (e) {
    console.log(JSON.stringify({ ok: false, steps, error: String(e && e.message || e), apiErrors }));
  } finally {
    await browser.close();
  }
})();
