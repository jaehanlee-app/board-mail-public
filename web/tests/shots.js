// 아이폰 크기(390×844) 화면별 스크린샷 + 깨짐 검사 → web/shots/
//   서버에 붙여:  BASE=http://127.0.0.1:8787/web/ TOKEN=<관리자 토큰> node web/tests/shots.js
//   서버 없이:    (저장소 맨 위에서 python3 -m http.server 8000) BASE=http://127.0.0.1:8000/web/ node web/tests/shots.js   ← 가짜 데이터
//   데모(파일):   DEMO=1 node web/tests/shots.js   ← web/demo.html 을 file:// 로(서버 없음). 파일 이름 앞에 demo-
// Playwright 가 필요하다(require('playwright')).
'use strict';
const path = require('path');
const fs = require('fs');
const { chromium, devices } = require('playwright');

const BASE = process.env.BASE || 'http://127.0.0.1:8787/web/';
const TOKEN = process.env.TOKEN || '';
const DEMO = !!process.env.DEMO;
const DEMO_URL = 'file://' + path.join(__dirname, '..', 'demo.html');
const PREFIX = DEMO ? 'demo-' : '';
const OUT = path.join(__dirname, '..', 'shots');
const VIEW = { width: 390, height: 844 };
const iphone = devices['iPhone 13'];

const VARIANTS = [
  { name: 'light', colorScheme: 'light', fontScale: 1 },
  { name: 'dark', colorScheme: 'dark', fontScale: 1 },
  { name: 'bigtext', colorScheme: 'light', fontScale: 1.5 },
];

(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  const browser = await chromium.launch();
  const report = [];
  let fails = 0;
  for (const v of VARIANTS) {
    const ctx = await browser.newContext({
      userAgent: iphone.userAgent, viewport: VIEW, screen: VIEW, deviceScaleFactor: 2, isMobile: true, hasTouch: true,
      colorScheme: v.colorScheme, locale: 'ko-KR', timezoneId: 'Asia/Seoul',
    });
    const p = await ctx.newPage();
    const errors = [];
    p.on('pageerror', e => errors.push(e.message));
    p.on('console', m => { if (m.type() === 'error' && !/the server responded with a status of (401|403|404)/.test(m.text())) errors.push(m.text()); });
    const mock = !TOKEN;
    const url = h => DEMO ? DEMO_URL + h : BASE + (mock ? '?mock=1' : '') + h;
    await p.goto(url('#/login'));
    await p.evaluate(fs => { localStorage.clear(); localStorage.setItem('bm.settings', JSON.stringify({ fontScale: fs, refresh: { mode: 'off' } })); localStorage.setItem('bm.demo.seen', '1'); }, v.fontScale);
    await p.reload();

    async function shot(name, prep) {
      errors.length = 0;
      await prep();
      await p.waitForTimeout(350);
      const file = `${PREFIX}${String(report.length + 1).padStart(2, '0')}-${name}-${v.name}.png`;
      await p.screenshot({ path: path.join(OUT, file) });
      const chk = await p.evaluate(() => {
        const de = document.documentElement, issues = [];
        if (de.scrollWidth > de.clientWidth + 1) issues.push('가로 넘침 ' + de.scrollWidth + '>' + de.clientWidth);
        // 화면 밖으로 삐져나간 요소(표·코드 상자 안은 가로 스크롤이 정상)
        document.querySelectorAll('main *').forEach(el => {
          if (el.closest('.table-wrap, pre')) return;
          const r = el.getBoundingClientRect();
          if (r.width && r.right > de.clientWidth + 1) issues.push('삐져나감 <' + el.tagName.toLowerCase() + (el.className ? '.' + String(el.className).split(' ')[0] : '') + '> right=' + Math.round(r.right));
        });
        // 머리줄 글자가 잘림
        const t = document.querySelector('#title');
        if (t && t.scrollWidth > t.clientWidth + 1 && !/…/.test(t.textContent)) issues.push('제목 잘림(말줄임)');
        // 누를 것이 44px 미만
        document.querySelectorAll('button:not([hidden]), a.btn, .row').forEach(el => {
          const r = el.getBoundingClientRect();
          if (r.width && r.height && r.height < 43) issues.push('작은 단추 ' + (el.id || el.textContent.trim().slice(0, 10)) + ' ' + Math.round(r.height) + 'px');
        });
        return [...new Set(issues)].slice(0, 8);
      });
      if (errors.length) chk.push('콘솔 오류: ' + errors.slice(0, 3).join(' / '));
      if (chk.length) fails++;
      report.push({ file, issues: chk });
      console.log((chk.length ? 'FAIL ' : 'ok   ') + file + (chk.length ? '  ' + chk.join('; ') : ''));
    }

    if (!DEMO) {
      await shot('login', async () => { await p.waitForSelector('input[name=token]'); });
      if (mock) { await p.click('#mock'); }
      else { await p.fill('input[name=token]', TOKEN); await p.click('button[type=submit]'); }
    } else await p.goto(url('#/'));
    await shot('boards', async () => {
      await p.waitForSelector('#blist');
      await p.waitForFunction(() => !/세는 중/.test((document.querySelector('#bhead') || {}).textContent || '세는 중'), null, { timeout: 30000 });
    });
    await shot('boards-filter', async () => { await p.fill('#bq', 'board'); });
    await p.fill('#bq', '');
    const board = 'role:lead';
    await shot('letters', async () => {
      await p.goto(url('#/b/' + encodeURIComponent(board))); await p.waitForSelector('#llist');
      await p.click('[data-f=all]');
    });
    await shot('letters-search', async () => { await p.fill('#lq', '측정'); await p.waitForTimeout(250); });
    await p.fill('#lq', '');
    await shot('letter', async () => {
      await p.click('#llist .row >> nth=-1'); await p.waitForSelector('.md');
    });
    if (DEMO) await shot('letter-long-folded', async () => {
      await p.goto(url('#/l/' + encodeURIComponent('261105-133000_role__lead_880001') + '?b=user')); await p.waitForSelector('#fold');
      await p.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
    });
    await shot('letter-checklist', async () => {
      const id = '261105-130510_role:coordinator_420001';
      await p.goto(url('#/l/' + encodeURIComponent(id) + '?b=user')); await p.waitForSelector('.md');
    });
    await shot('compose', async () => {
      await p.goto(url('#/new')); await p.waitForSelector('textarea');
      await p.fill('input[name=to]', 'role:coordinator'); await p.fill('input[name=subject]', '폰에서 보내는 편지');
      await p.fill('textarea', '- [ ] 할 일\n\n| a | b |\n|---|---|\n| 1 | 2 |');
      await p.click('#pvb');
      await p.evaluate(() => document.activeElement && document.activeElement.blur());
    });
    await shot('settings', async () => { await p.goto(url('#/settings')); await p.waitForSelector('#nen'); });
    await ctx.close();
  }
  await browser.close();
  // 이번 판의 결과를 따로 두고, README 는 모든 판(실서버·데모)을 모아 다시 쓴다
  const kind = DEMO ? 'demo' : TOKEN ? 'server' : 'mock';
  fs.readdirSync(OUT).filter(f => f.startsWith(PREFIX) && /^(demo-)?\d\d-.*\.png$/.test(f) && (DEMO || !f.startsWith('demo-')) && !report.some(r => r.file === f))
    .forEach(f => fs.unlinkSync(path.join(OUT, f))); // 지난판의 남은 그림 정리
  fs.writeFileSync(path.join(OUT, 'report-' + kind + '.json'), JSON.stringify({ kind, base: DEMO ? 'web/demo.html (file://)' : BASE, at: new Date().toISOString(), report }, null, 1));
  const parts = ['# 폰 웹 스크린샷 (390×844, deviceScaleFactor 2)', '', '`node web/tests/shots.js` 가 만든다. 검사: 가로 넘침·화면 밖 요소·44px 미만 단추·콘솔 오류.', ''];
  for (const k of ['server', 'mock', 'demo']) {
    const fp = path.join(OUT, 'report-' + k + '.json');
    if (!fs.existsSync(fp)) continue;
    const r = JSON.parse(fs.readFileSync(fp, 'utf8'));
    parts.push('## ' + ({ server: '실서버', mock: '가짜 데이터(?mock=1)', demo: '데모 — web/demo.html, 서버 없음' })[k], '', '`' + r.base + '` · ' + r.at, '', '| 파일 | 검사 |', '|---|---|',
      ...r.report.map(x => `| [${x.file}](${x.file}) | ${x.issues.length ? '⚠️ ' + x.issues.join('; ').replace(/\|/g, '\\|') : 'ok'} |`), '');
  }
  fs.writeFileSync(path.join(OUT, 'README.md'), parts.join('\n'));
  console.log(`\n${report.length}장, 문제 ${fails}장 → ${OUT}`);
  process.exit(fails ? 1 : 0);
})();
