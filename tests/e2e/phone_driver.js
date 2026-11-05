// 폰 웹 조종기 — 아이폰 13 크기(390×844, 터치, 모바일 UA) Chromium 한 세션을 표준입력 명령으로 움직인다.
// phone_e2e.py 가 띄운다. 한 줄 = JSON 명령 {cmd, ...} → 한 줄 = JSON 답 {ok, ...}.
// 같은 브라우저 문맥을 끝까지 쓴다(localStorage 토큰·보낼 편지함이 실제 폰처럼 남는다).
const { chromium, devices } = require('playwright');
const readline = require('readline');
const path = require('path');
const [, , base, shotDir] = process.argv;

(async () => {
  const browser = await chromium.launch(process.env.PW_CHROMIUM ? { executablePath: process.env.PW_CHROMIUM } : {});
  const dev = devices['iPhone 13'];
  const ctx = await browser.newContext({ ...dev, viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, locale: 'ko-KR', timezoneId: 'Asia/Seoul' });
  const page = await ctx.newPage();
  const consoleErr = [], apiErr = [];
  page.on('console', (m) => { if (m.type() === 'error') consoleErr.push(m.text().slice(0, 200)); });
  page.on('pageerror', (e) => consoleErr.push('pageerror ' + String(e).slice(0, 200)));
  page.on('response', (r) => { if (r.url().includes('/v0/') && r.status() >= 400) apiErr.push(r.status() + ' ' + r.url().replace(base, '')); });
  let n = 0;
  const shot = async (name) => {
    const p = path.join(shotDir, String(++n).padStart(2, '0') + '-' + name + '.png');
    await page.screenshot({ path: p, fullPage: false });
    return p;
  };
  const T = 15000;

  const H = {
    async login({ token }) {
      await page.goto(base + '/web/');
      await page.fill('input[name=token]', token);
      await page.click('button[type=submit]');
      await page.waitForSelector('a.row[href^="#/b/"]', { timeout: T });
      const boards = await page.$$eval('a.row[href^="#/b/"] .t', (els) => els.map((e) => e.textContent));
      return { boards, shot: await shot('boards') };
    },
    async compose({ to, cc, subject, body }) {
      await page.evaluate(() => { location.hash = '#/new'; });
      await page.waitForSelector('form#f input[name=to]', { timeout: T });
      await page.fill('input[name=to]', to);
      if (cc) await page.fill('input[name=cc]', cc);
      await page.fill('input[name=subject]', subject);
      await page.fill('textarea[name=body_md]', body);
      const s = await shot('compose');
      const t0 = Date.now();
      const [resp] = await Promise.all([
        page.waitForResponse((r) => r.url().endsWith('/v0/letters') && r.request().method() === 'POST', { timeout: T }),
        page.tap('form#f button[type=submit]'),
      ]);
      const j = await resp.json();
      return { status: resp.status(), id: j.id, created_at: j.created_at, tap_ms: t0, shot: s };
    },
    async compose_offline({ to, subject, body }) {
      await ctx.setOffline(true);
      await page.evaluate(() => { location.hash = '#/new'; });
      await page.waitForSelector('form#f input[name=to]', { timeout: T });
      await page.fill('input[name=to]', to);
      await page.fill('input[name=subject]', subject);
      await page.fill('textarea[name=body_md]', body);
      // 앞 단계의 토스트(「읽음으로 표시했습니다」)가 아직 떠 있을 수 있다 — 토스트가 아니라 대기열에 실제로 들어갈 때까지 본다(통합 F)
      await page.evaluate(() => { const t = document.querySelector('#toast'); if (t) { t.hidden = true; t.textContent = ''; } });
      await page.tap('form#f button[type=submit]');
      await page.waitForFunction(() => window.BoardMail.outbox.list().some((x) => x.kind === 'letter'), null, { timeout: T }).catch(() => {});
      await page.waitForSelector('#toast:not([hidden])', { timeout: T }).catch(() => {});
      const toast = await page.textContent('#toast');
      const outbox = await page.evaluate(() => window.BoardMail.outbox.list().filter((x) => x.kind === 'letter').map((x) => x.body && x.body.id));
      return { toast, outbox, shot: await shot('offline-queued') };
    },
    async online() {
      await ctx.setOffline(false);
      const t0 = Date.now();
      await page.evaluate(() => window.dispatchEvent(new Event('online')));
      for (let i = 0; i < 100; i++) {
        const left = await page.evaluate(() => window.BoardMail.outbox.list().length);
        if (!left) return { flushed_ms: Date.now() - t0, online_at: t0, shot: await shot('online-flushed') };
        await page.waitForTimeout(100);
      }
      return { flushed_ms: null, shot: await shot('online-stuck') };
    },
    async letter({ id, board }) {
      // 캐시 말고 서버 것을 보게 저장본을 지운다
      await page.evaluate(() => { for (const k of Object.keys(localStorage)) if (k.includes('letter.')) localStorage.removeItem(k); });
      await page.evaluate(([i, b]) => { location.hash = '#/l/' + encodeURIComponent(i) + (b ? '?b=' + encodeURIComponent(b) : ''); }, [id, board]);
      await page.waitForSelector('#ack', { timeout: T });
      const meta = await page.$$eval('dl.meta dt', (dts) => Object.fromEntries(dts.map((dt) => [dt.textContent, dt.nextElementSibling.textContent])));
      const ack = await page.textContent('#ack');
      const disabled = await page.$eval('#ack', (b) => b.disabled);
      return { meta, ack, disabled, body: (await page.textContent('article.md')).slice(0, 300), shot: await shot('letter') };
    },
    async ack({ id }) {
      await page.tap('#ack');
      await page.waitForSelector('#ack[disabled]', { timeout: T });
      return { shot: await shot('acked') };
    },
    async board({ board, filter }) {
      await page.evaluate((b) => { for (const k of Object.keys(localStorage)) if (k.includes('board.') || k.includes('letters')) localStorage.removeItem(k); location.hash = '#/b/' + encodeURIComponent(b); }, board);
      // 목록 화면(거르기 단추)이 떠야 성공 — 「불러오지 못했습니다」도 .empty 라서 그것만으로는 안 된다
      await page.waitForSelector('#view .seg [data-f]', { timeout: T });
      const errText = await page.$eval('#view', (v) => v.textContent);
      if (/불러오지 못했/.test(errText)) throw new Error('목록 불러오기 실패 화면');
      if (filter) {
        const seg = await page.$('[data-f="' + filter + '"]');
        if (!seg) throw new Error('거르기 단추 없음: ' + filter);
        await seg.tap();
        await page.waitForFunction((f) => document.querySelector('[data-f="' + f + '"]').getAttribute('aria-pressed') === 'true', filter, { timeout: T });
        await page.waitForTimeout(200);
      }
      const rows = await page.$$eval('#view a.row[href^="#/l/"]', (as) => as.map((a) => ({ href: decodeURIComponent(a.getAttribute('href')), text: a.textContent })));
      return { rows, shot: await shot('board-' + board.replace(/[^a-z0-9]/gi, '_')) };
    },
    async refresh() {
      await page.tap('#refresh');
      await page.waitForTimeout(500);
      return {};
    },
    async errors() { return { console: consoleErr, api: apiErr }; },
    async quit() { await browser.close(); return {}; },
  };

  const rl = readline.createInterface({ input: process.stdin });
  for await (const line of rl) {
    if (!line.trim()) continue;
    let msg;
    try { msg = JSON.parse(line); } catch (e) { console.log(JSON.stringify({ ok: false, error: 'bad json' })); continue; }
    try {
      const r = await H[msg.cmd](msg);
      console.log(JSON.stringify({ ok: true, ...r }));
      if (msg.cmd === 'quit') break;
    } catch (e) {
      let s = null;
      try { s = await shot('error-' + msg.cmd); } catch (_) {}
      console.log(JSON.stringify({ ok: false, error: String((e && e.message) || e).slice(0, 500), shot: s }));
    }
  }
  process.exit(0);
})();
