// 접근성 시험: 글자 대비(WCAG AA), 이름 없는 조작 요소, 터치 크기, 큰 글씨에서 잘림
//   BASE=http://127.0.0.1:8787/web/ TOKEN=<관리자 토큰> node web/tests/a11y.js     (TOKEN 없으면 web/demo.html 로)
'use strict';
const path = require('path');
const { chromium, devices } = require('playwright');
const BASE = process.env.BASE || 'http://127.0.0.1:8787/web/';
const TOKEN = process.env.TOKEN || '';
const url = h => TOKEN ? BASE + h : 'file://' + path.join(__dirname, '..', 'demo.html') + h;
let fails = 0;

const CHECK = () => {
  const lum = c => { let m = c.match(/[\d.]+/g).map(Number); if (/^color\(/.test(c)) m = m.map((x, i) => i < 3 ? x * 255 : x); /* color(srgb r g b / a) 는 0~1 */ const f = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return { l: 0.2126 * f(m[0]) + 0.7152 * f(m[1]) + 0.0722 * f(m[2]), a: m.length > 3 ? m[3] : 1 }; };
  const bgOf = el => { for (let e = el; e; e = e.parentElement) { const b = getComputedStyle(e).backgroundColor; if (b && !/rgba\(0, 0, 0, 0\)|transparent/.test(b) && lum(b).a > 0.5) return b; } return getComputedStyle(document.body).backgroundColor; };
  const out = [];
  const seen = new Set();
  document.querySelectorAll('body *').forEach(el => {
    if (el.closest('[hidden]') || el.closest('#toast') || el.closest('.fold-wrap.folded') && el.getBoundingClientRect().top > innerHeight * 1.3) return;
    const own = [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
    if (!own) return;
    const cs = getComputedStyle(el), r = el.getBoundingClientRect();
    if (!r.width || cs.visibility === 'hidden' || +cs.opacity < 0.5) return;
    if (el.closest('button:disabled')) return; // 꺼진 단추는 대비 예외(WCAG)
    const fg = lum(cs.color), bg = lum(bgOf(el));
    const ratio = (Math.max(fg.l, bg.l) + 0.05) / (Math.min(fg.l, bg.l) + 0.05);
    const px = parseFloat(cs.fontSize), bold = +cs.fontWeight >= 700;
    const need = px >= 24 || (bold && px >= 18.66) ? 3 : 4.5;
    if (ratio < need) { const k = el.tagName + '.' + el.className + cs.color; if (!seen.has(k)) { seen.add(k); out.push(`대비 ${ratio.toFixed(2)} < ${need}: <${el.tagName.toLowerCase()}${el.className ? '.' + String(el.className).split(' ')[0] : ''}> "${el.textContent.trim().slice(0, 16)}"`); } }
  });
  document.querySelectorAll('button, a[href], input, select, textarea').forEach(el => {
    if (el.closest('[hidden]') || !el.getBoundingClientRect().width) return;
    const name = el.getAttribute('aria-label') || el.textContent.trim() || el.placeholder || (el.labels && el.labels[0] && el.labels[0].textContent.trim()) || el.title || el.value;
    if (!name) out.push('이름 없는 조작 요소 <' + el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') + '>');
  });
  if (!document.documentElement.lang) out.push('html lang 없음');
  return out;
};

(async () => {
  const b = await chromium.launch();
  const variants = [
    { name: '밝음', colorScheme: 'light' }, { name: '어둠', colorScheme: 'dark' },
    { name: '밝음·대비 높게', colorScheme: 'light', contrast: 'more' }, { name: '어둠·대비 높게', colorScheme: 'dark', contrast: 'more' },
    { name: '기기 대비 증가', colorScheme: 'light', forced: 'more' }, { name: '아주 큰 글씨', colorScheme: 'light', fontScale: 1.5 },
  ];
  for (const v of variants) {
    const ctx = await b.newContext({ ...devices['iPhone 13'], colorScheme: v.colorScheme, contrast: v.forced || 'no-preference' });
    const p = await ctx.newPage();
    await p.goto(url('#/'));
    await p.evaluate(([t, v]) => { localStorage.clear(); localStorage.setItem('bm.settings', JSON.stringify({ token: t, contrast: v.contrast || '', fontScale: v.fontScale || 1, refresh: { mode: 'off' } })); localStorage.setItem('bm.demo.seen', '1'); }, [TOKEN, v]);
    const screens = [['게시판', '#/', '#blist'], ['편지 목록', '#/b/role%3Ateam-infra', '#llist'], ['전체', '#/all', '#llist'],
      ['본문', '#/l/' + encodeURIComponent('261105-130510_role:coordinator_420001') + '?b=user', '.md'], ['쓰기', '#/new', 'textarea'], ['설정', '#/settings', '#rmode']];
    if (TOKEN) screens.unshift(['로그인', '#/login', 'input[name=token]']);
    for (const [name, h, sel] of screens) {
      await p.goto(url(h)); await p.reload(); await p.waitForSelector(sel); await p.waitForTimeout(250);
      if (name === '편지 목록') await p.click('[data-f=all]');
      const issues = await p.evaluate(CHECK);
      if (issues.length) fails++;
      console.log((issues.length ? 'FAIL ' : 'PASS ') + v.name + ' · ' + name + (issues.length ? '\n   ' + issues.slice(0, 6).join('\n   ') : ''));
    }
    await ctx.close();
  }
  await b.close();
  console.log(fails ? `\n문제 ${fails}화면` : '\n모두 통과');
  process.exit(fails ? 1 : 0);
})();
