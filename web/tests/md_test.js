// md.js 시험 — 의존 없음:  node web/tests/md_test.js
'use strict';
const fs = require('fs');
const path = require('path');
require(path.join(__dirname, '..', 'md.js'));
const MD = globalThis.MD;

let pass = 0, fail = 0;
function t(name, md, checks) {
  const html = MD.render(md);
  const bad = checks.filter(([kind, s]) => kind === 'has' ? !html.includes(s) : html.includes(s));
  if (bad.length) { fail++; console.log('FAIL ' + name + '\n  ' + bad.map(b => b.join(' ')).join('\n  ') + '\n  → ' + html); }
  else { pass++; console.log('PASS ' + name); }
}

// 표
t('표 기본', '| 자리 | 소속 |\n|---|---|\n| a | b |', [['has', '<table>'], ['has', '<th>자리</th>'], ['has', '<td>b</td>'], ['has', 'class="table-wrap"']]);
t('표 정렬', '| L | C | R |\n|:--|:-:|--:|\n| 1 | 2 | 3 |', [['has', 'text-align:left'], ['has', 'text-align:center'], ['has', 'text-align:right']]);
t('표 칸 안 코드의 | 는 칸 나눔 아님', '| 명령 | 뜻 |\n|---|---|\n| `a|b` | 파이프 |', [['has', '<code>a|b</code>'], ['has', '<td>파이프</td>']]);
t('표 \\| 글자', '| a | b |\n|---|---|\n| x \\| y | z |', [['has', '<td>x | y</td>']]);
t('표 모자란 칸은 빈 칸', '| a | b | c |\n|---|---|---|\n| 1 |', [['has', '<td>1</td><td></td><td></td>']]);
t('표 안 서식', '| a |\n|---|\n| **굵게** [[x|별칭]] |', [['has', '<strong>굵게</strong>'], ['has', '별칭</span>']]);
t('표 안 Obsidian 꼴 [[x\\|별칭]]', '| a |\n|---|\n| [[x\\|별칭]] |', [['has', 'title="x">별칭</span>']]);
t('표 머리줄만 있고 구분줄 없으면 문단', 'a | b\nc | d', [['not', '<table>']]);

// 코드
t('코드 울타리 + 언어', '```py\nprint("<b>")\n```', [['has', '<pre><code data-lang="py">print(&quot;&lt;b&gt;&quot;)</code></pre>'], ['not', '<b>']]);
t('코드 안 마크다운은 그대로', '```\n# 제목 아님\n**굵게 아님**\n| a | b |\n|---|---|\n```', [['has', '# 제목 아님'], ['not', '<h1>'], ['not', '<strong>'], ['not', '<table>']]);
t('물결 울타리', '~~~\nx\n~~~', [['has', '<pre><code>x</code></pre>']]);
t('닫는 울타리 없음 → 끝까지 코드', '```\nx\ny', [['has', '<pre><code>x\ny</code></pre>']]);
t('인라인 코드 안 별표', '`a*b*c`', [['has', '<code>a*b*c</code>'], ['not', '<em>']]);
t('백틱 두 개', '``a ` b``', [['has', '<code>a ` b</code>']]);

// 안전
t('HTML 이스케이프', '<script>alert(1)</script> <img src=x onerror=1>', [['not', '<script>'], ['not', '<img'], ['has', '&lt;script&gt;']]);
t('javascript: 링크 막음', '[눌러](javascript:alert(1))', [['not', 'href="javascript'], ['not', '<a ']]);
t('정상 링크', '[문서](https://example.com/a?b=1&c=2)', [['has', 'href="https://example.com/a?b=1&amp;c=2"'], ['has', 'rel="noopener"']]);
t('표 칸 안 HTML', '| a |\n|---|\n| <b>x</b> |', [['not', '<b>x'], ['has', '&lt;b&gt;']]);

// 그 밖
t('frontmatter 제거', '---\nfrom: a\nto: b\n---\n\n# 제목', [['not', 'from: a'], ['has', '<h1>제목</h1>']]);
t('제목 단계', '# 1\n## 2\n###### 6', [['has', '<h1>1</h1>'], ['has', '<h2>2</h2>'], ['has', '<h6>6</h6>']]);
t('인용 안 목록', '> - a\n> - b', [['has', '<blockquote><ul><li>a</li><li>b</li></ul></blockquote>']]);
t('번호 목록 시작', '3. 셋\n4. 넷', [['has', '<ol start="3">']]);
t('중첩 목록', '- a\n  - b\n- c', [['has', '<li>a<ul><li>b</li></ul></li><li>c</li>']]);
t('체크박스', '- [x] 됨\n- [ ] 안 됨', [['has', 'class="cb on"'], ['has', 'class="task done"'], ['has', 'aria-label="안 됨"']]);
t('가로줄', 'a\n\n---\n\nb', [['has', '<hr>']]);
t('위키링크', '[[team-infra/board-mail-work-spec]]', [['has', 'class="wikilink"'], ['has', 'team-infra/board-mail-work-spec']]);
t('확인 표식 줄(👁)', '## 👁 확인 — `role:x` (261105)', [['has', '<h2>👁 확인 — <code>role:x</code> (261105)</h2>']]);
t('snake_case 는 기울임 아님', 'inbox_watch_py 와 a_b_c', [['not', '<em>']]);

// 실제 편지 한 통이 오류 없이 표·목록·인용으로
const sample = fs.readFileSync(path.join(__dirname, '..', '..', 'reference', 'sample_letter.md'), 'utf8');
t('sample_letter.md', sample, [['has', '<table>'], ['has', '<blockquote>'], ['has', '<ul>'], ['not', 'type: handoff']]);
const spec = fs.readFileSync(path.join(__dirname, '..', '..', 'reference', 'SPEC.md'), 'utf8');
const t0 = Date.now(); for (let i = 0; i < 50; i++) MD.render(spec); const ms = (Date.now() - t0) / 50;
t('SPEC.md (큰 표 여럿)', spec, [['has', '<table>']]);
console.log('SPEC.md 렌더 평균 ' + ms.toFixed(2) + 'ms');

console.log('\n' + pass + ' 통과, ' + fail + ' 실패');
process.exit(fail ? 1 : 0);
