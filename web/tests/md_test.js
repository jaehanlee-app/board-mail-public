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

// ── 표 (추가) ──
t('표 바깥 | 없음', '자리 | 소속\n--- | ---\na | b', [['has', '<th>자리</th>'], ['has', '<td>b</td>']]);
t('표 한 칸짜리', '| 하나 |\n|---|\n| 1 |\n| 2 |', [['has', '<th>하나</th>'], ['has', '<td>2</td>']]);
t('표 빈 칸', '| a | b | c |\n|---|---|---|\n| 1 |  | 3 |', [['has', '<td>1</td><td></td><td>3</td>']]);
t('표 머리보다 많은 칸은 버림', '| a | b |\n|---|---|\n| 1 | 2 | 3 |', [['has', '<td>1</td><td>2</td></tr>'], ['not', '<td>3</td>']]);
t('표 머리 서식', '| **굵게** | `코드` |\n|---|---|\n| 1 | 2 |', [['has', '<th><strong>굵게</strong></th>'], ['has', '<th><code>코드</code></th>']]);
t('문단 바로 다음 표', '설명 한 줄\n| a | b |\n|---|---|\n| 1 | 2 |', [['has', '<p>설명 한 줄</p>'], ['has', '<table>']]);
t('표 바로 다음 문단(빈 줄 없이 | 없는 줄)', '| a |\n|---|\n| 1 |\n그다음 글', [['has', '</table></div>'], ['has', '<p>그다음 글</p>']]);
t('표 둘 연달아', '| a |\n|---|\n| 1 |\n\n| b |\n|---|\n| 2 |', [['has', '<th>a</th>'], ['has', '<th>b</th>']]);
t('넓은 표는 가로 스크롤 상자', '| ' + Array(12).fill('칸').join(' | ') + ' |\n|' + Array(12).fill('---').join('|') + '|\n| ' + Array(12).fill('값').join(' | ') + ' |', [['has', 'class="table-wrap"']]);
t('표 안 링크·취소선', '| a |\n|---|\n| [문서](https://x.y/a) ~~옛것~~ |', [['has', '<a href="https://x.y/a"'], ['has', '<del>옛것</del>']]);
t('표 안 이스케이프된 별표', '| a |\n|---|\n| 2*3*4 |', [['has', '<td>2*3*4</td>']]);
t('구분줄 칸이 - 하나여도 표(GFM)', 'a | b\n- | -', [['has', '<th>a</th>']]);
t('목록 항목의 빈 줄 뒤 들여쓴 문단은 코드 아님', '- 항목\n\n    이어지는 문단\n- 다음', [['not', '<pre>'], ['has', '<p>이어지는 문단</p>'], ['has', '<li>다음</li>']]);
t('들여쓴 줄이 문단을 이으면 코드 아님', '문단\n    이어지는 줄', [['not', '<pre>'], ['has', '이어지는 줄']]);
// ── 코드블록 (추가) ──
t('백틱 4개 울타리 안의 백틱 3개', '````md\n```\n안쪽\n```\n````', [['has', '<code data-lang="md">```\n안쪽\n```</code>'], ['not', '<p>']]);
t('물결 울타리 안의 백틱 울타리', '~~~\n```\nx\n```\n~~~', [['has', '<pre><code>```\nx\n```</code></pre>']]);
t('언어 이름 c++', '```c++\nint a;\n```', [['has', 'data-lang="c++"']]);
t('닫는 울타리 뒤 공백', '```\nx\n```   \n뒤', [['has', '<pre><code>x</code></pre>'], ['has', '<p>뒤</p>']]);
t('코드 안 빈 줄 보존', '```\na\n\n\nb\n```', [['has', '<code>a\n\n\nb</code>']]);
t('코드 안 HTML·& 이스케이프', '```\n<a href="x">&amp;</a>\n```', [['has', '&lt;a href=&quot;x&quot;&gt;&amp;amp;&lt;/a&gt;']]);
t('목록 항목 안 코드블록', '- 실행:\n  ```bash\n  python3 -m server.app\n  ```\n- 끝', [['has', '<li>실행:<pre><code data-lang="bash">python3 -m server.app</code></pre></li>'], ['has', '<li>끝</li>']]);
t('인용 안 코드블록', '> ```\n> x = 1\n> ```', [['has', '<blockquote><pre><code>x = 1</code></pre></blockquote>']]);
t('들여쓴 코드(4칸)', '문단\n\n    들여쓴 코드\n    둘째 줄\n\n뒤', [['has', '<pre><code>들여쓴 코드\n둘째 줄</code></pre>'], ['has', '<p>뒤</p>']]);
t('짧은 울타리는 긴 울타리를 못 닫는다', '````\na\n```\nb\n````', [['has', '<code>a\n```\nb</code>']]);
// ── 체크리스트 (추가) ──
t('체크리스트 * + 기호', '* [ ] 하나\n+ [x] 둘', [['has', 'class="cb"'], ['has', 'class="cb on"']]);
t('번호 체크리스트', '1. [x] 먼저\n2. [ ] 나중', [['has', '<ol>'], ['has', 'class="task done"'], ['has', 'aria-label="안 됨"']]);
t('대문자 X', '- [X] 됨', [['has', 'class="cb on"']]);
t('중첩 체크리스트', '- [ ] 부모\n  - [x] 자식\n  - [ ] 자식2', [['has', '부모<ul><li class="task done">'], ['has', '자식2']]);
t('체크리스트 안 코드·링크', '- [ ] `inbox.py` 고치기 [[spec]]', [['has', '<code>inbox.py</code>'], ['has', 'wikilink']]);
t('[x] 뒤 공백 없으면 체크 아님', '- [x]붙음', [['not', 'class="cb'], ['has', '[x]붙음']]);
t('[] 는 체크 아님', '- [] 빈', [['not', 'class="cb']]);
t('문단 속 [ ] 는 글자 그대로', '이건 [ ] 그냥 글', [['not', 'class="cb'], ['has', '[ ] 그냥 글']]);
t('체크리스트와 보통 항목 섞임', '- [x] 체크\n- 보통', [['has', '<li class="task done">'], ['has', '<li>보통</li>']]);
t('빈 줄로 떨어진 체크리스트는 한 목록', '- [ ] a\n\n- [ ] b', [['has', '</li><li class="task">']]);

// 실제 편지 한 통이 오류 없이 표·목록·인용으로
const sample = fs.readFileSync(path.join(__dirname, '..', '..', 'reference', 'sample_letter.md'), 'utf8');
t('sample_letter.md', sample, [['has', '<table>'], ['has', '<blockquote>'], ['has', '<ul>'], ['not', 'type: handoff']]);
const spec = fs.readFileSync(path.join(__dirname, '..', '..', 'reference', 'SPEC.md'), 'utf8');
const t0 = Date.now(); for (let i = 0; i < 50; i++) MD.render(spec); const ms = (Date.now() - t0) / 50;
t('SPEC.md (큰 표 여럿)', spec, [['has', '<table>']]);
console.log('SPEC.md 렌더 평균 ' + ms.toFixed(2) + 'ms');

console.log('\n' + pass + ' 통과, ' + fail + ' 실패');
process.exit(fail ? 1 : 0);
