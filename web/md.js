/* 간단 마크다운 → HTML (편지 본문용). 외부 의존 없음.
 * 지원: frontmatter 제거, 제목(#~######), 문단, 굵게/기울임/취소선, 인라인 코드,
 *       코드 울타리(``` ~~~)·들여쓴 코드(4칸), 인용(>), 목록(-,*,+,1.), 체크박스, 표(|...|), 가로줄,
 *       링크 [t](url), 자동 링크 <url>, 위키링크 [[x]] / [[x|별칭]] (글자로만 표시).
 * 원칙: 먼저 HTML 을 이스케이프하고 그다음 서식을 입힌다 → 본문의 <script> 등은 글자로 남는다.
 */
(function (global) {
  'use strict';

  function esc(s) {
    return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function safeUrl(u) {
    u = u.trim();
    if (/^(https?:|mailto:|#|\/|\.\/)/i.test(u)) return u;
    return null;
  }

  // 인라인 서식. 입력은 아직 이스케이프 전 원문.
  function inline(src) {
    var codes = [];
    // 인라인 코드를 먼저 빼 둔다(안쪽은 서식 없음)
    src = src.replace(/(`+)([^`]|[^`][\s\S]*?[^`])\1(?!`)/g, function (_, t, c) {
      codes.push('<code>' + esc(c.trim() === '' ? c : c.replace(/^ (.*) $/, '$1')) + '</code>');
      return '\u0000' + (codes.length - 1) + '\u0000';
    });
    var links = [];
    function keep(html) { links.push(html); return '\u0001' + (links.length - 1) + '\u0001'; }
    // 위키링크 [[대상|별칭]]
    src = src.replace(/\[\[([^\]|]+?)\\?(?:\|([^\]]+))?\]\]/g, function (_, t, a) {
      return keep('<span class="wikilink" title="' + esc(t) + '">' + esc(a || t) + '</span>');
    });
    // [글](주소)
    src = src.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, function (m, t, u) {
      var s = safeUrl(u);
      if (!s) return m;
      return keep('<a href="' + esc(s) + '" target="_blank" rel="noopener">' + inline(t) + '</a>');
    });
    // <https://...>
    src = src.replace(/<(https?:\/\/[^>\s]+)>/g, function (_, u) {
      return keep('<a href="' + esc(u) + '" target="_blank" rel="noopener">' + esc(u) + '</a>');
    });
    var out = esc(src);
    out = out
      .replace(/\*\*(?=\S)([\s\S]*?\S)\*\*/g, '<strong>$1</strong>')
      .replace(/__(?=\S)([\s\S]*?\S)__/g, '<strong>$1</strong>')
      .replace(/~~(?=\S)([\s\S]*?\S)~~/g, '<del>$1</del>')
      .replace(/(^|[^*\w])\*(?=\S)([^*]*?\S)\*(?!\*)/g, '$1<em>$2</em>')
      .replace(/(^|[^_\w])_(?=\S)([^_]*?\S)_(?![_\w])/g, '$1<em>$2</em>');
    out = out.replace(/\u0001(\d+)\u0001/g, function (_, i) { return links[+i]; });
    out = out.replace(/\u0000(\d+)\u0000/g, function (_, i) { return codes[+i]; });
    return out;
  }

  function stripFrontmatter(md) {
    return md.replace(/^﻿?---\r?\n[\s\S]*?\r?\n---[ \t]*(\r?\n|$)/, '');
  }

  function splitRow(line) {
    var s = line.trim();
    if (s.charAt(0) === '|') s = s.slice(1);
    if (s.charAt(s.length - 1) === '|' && s.charAt(s.length - 2) !== '\\') s = s.slice(0, -1);
    // `코드` 안의 | 는 칸 나눔이 아니다
    // `코드`·[[위키|별칭]] 안의 | 도 칸 나눔이 아니다
    var cells = [], cur = '', inCode = false, inWiki = false;
    for (var i = 0; i < s.length; i++) {
      var ch = s.charAt(i);
      if (ch === '`') inCode = !inCode;
      if (!inCode && ch === '[' && s.charAt(i + 1) === '[') inWiki = true;
      if (!inCode && ch === ']' && s.charAt(i + 1) === ']') inWiki = false;
      if (ch === '\\' && s.charAt(i + 1) === '|') { cur += inWiki ? '\\|' : '|'; i++; continue; }
      if (ch === '|' && !inCode && !inWiki) { cells.push(cur.trim()); cur = ''; continue; }
      cur += ch;
    }
    cells.push(cur.trim());
    return cells;
  }

  var RE = {
    fence: /^ {0,3}(`{3,}|~{3,})\s*([\w+-]*)/,
    heading: /^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$/,
    hr: /^ {0,3}([-*_])(\s*\1){2,}\s*$/,
    quote: /^ {0,3}> ?/,
    ul: /^(\s*)([-*+])\s+(.*)$/,
    ol: /^(\s*)(\d+)[.)]\s+(.*)$/,
    tableSep: /^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$/
  };

  function render(md) {
    md = stripFrontmatter(String(md || '').replace(/\r\n?/g, '\n'));
    return block(md.split('\n'));
  }

  function block(lines) {
    var html = [], i = 0, para = [];

    function flushPara() {
      if (para.length) {
        html.push('<p>' + para.map(inline).join('<br>') + '</p>');
        para = [];
      }
    }

    while (i < lines.length) {
      var line = lines[i], m;

      if (/^\s*$/.test(line)) { flushPara(); i++; continue; }

      if ((m = line.match(RE.fence))) {
        flushPara();
        var mark = m[1], body = [];
        i++;
        while (i < lines.length && !(lines[i].trim().indexOf(mark.charAt(0).repeat(mark.length)) === 0 &&
          /^\s*([`~])\1{2,}\s*$/.test(lines[i]))) { body.push(lines[i]); i++; }
        i++;
        html.push('<pre><code' + (m[2] ? ' data-lang="' + esc(m[2]) + '"' : '') + '>' + esc(body.join('\n')) + '</code></pre>');
        continue;
      }

      if ((m = line.match(RE.heading))) {
        flushPara();
        var lv = m[1].length;
        html.push('<h' + lv + '>' + inline(m[2]) + '</h' + lv + '>');
        i++; continue;
      }

      if (RE.hr.test(line)) { flushPara(); html.push('<hr>'); i++; continue; }

      // 들여쓴 코드(4칸 또는 탭) — 문단을 잇는 줄이 아닐 때만
      if (!para.length && /^( {4}|\t)/.test(line)) {
        var ic = [];
        while (i < lines.length && (/^( {4}|\t)/.test(lines[i]) || (/^\s*$/.test(lines[i]) && /^( {4}|\t)/.test(lines[i + 1] || '')))) {
          ic.push(lines[i].replace(/^( {4}|\t)/, '')); i++;
        }
        html.push('<pre><code>' + esc(ic.join('\n')) + '</code></pre>');
        continue;
      }

      if (RE.quote.test(line)) {
        flushPara();
        var q = [];
        while (i < lines.length && RE.quote.test(lines[i])) { q.push(lines[i].replace(RE.quote, '')); i++; }
        html.push('<blockquote>' + block(q) + '</blockquote>');
        continue;
      }

      // 표: 머리 줄 + 구분 줄
      if (line.indexOf('|') !== -1 && i + 1 < lines.length && RE.tableSep.test(lines[i + 1]) && lines[i + 1].indexOf('-') !== -1) {
        flushPara();
        var head = splitRow(line), aligns = splitRow(lines[i + 1]).map(function (c) {
          var l = c.charAt(0) === ':', r = c.charAt(c.length - 1) === ':';
          return l && r ? 'center' : r ? 'right' : l ? 'left' : '';
        });
        i += 2;
        var rows = [];
        while (i < lines.length && lines[i].indexOf('|') !== -1 && !/^\s*$/.test(lines[i])) { rows.push(splitRow(lines[i])); i++; }
        var cell = function (tag, c, k) {
          return '<' + tag + (aligns[k] ? ' style="text-align:' + aligns[k] + '"' : '') + '>' + inline(c || '') + '</' + tag + '>';
        };
        var t = '<div class="table-wrap"><table><thead><tr>' + head.map(function (c, k) { return cell('th', c, k); }).join('') + '</tr></thead><tbody>';
        rows.forEach(function (r) {
          t += '<tr>' + head.map(function (_, k) { return cell('td', r[k], k); }).join('') + '</tr>';
        });
        html.push(t + '</tbody></table></div>');
        continue;
      }

      if (RE.ul.test(line) || RE.ol.test(line)) {
        flushPara();
        var res = list(lines, i);
        html.push(res.html); i = res.next;
        continue;
      }

      para.push(line.trim());
      i++;
    }
    flushPara();
    return html.join('\n');
  }

  function list(lines, i) {
    var first = lines[i].match(RE.ul) || lines[i].match(RE.ol);
    var indent = first[1].length, ordered = !!lines[i].match(RE.ol) && !lines[i].match(RE.ul);
    var items = [];
    while (i < lines.length) {
      var line = lines[i];
      var m = ordered ? line.match(RE.ol) : line.match(RE.ul);
      if (m && m[1].length === indent) {
        items.push([m[3]]); i++; continue;
      }
      if (/^\s*$/.test(line)) {
        // 빈 줄 다음에 같은 목록이 이어지면 계속
        var nx = lines[i + 1] || '';
        var nm = ordered ? nx.match(RE.ol) : nx.match(RE.ul);
        if (nm && nm[1].length >= indent) { i++; continue; }
        // 빈 줄 다음에 더 들여쓴 줄 = 그 항목의 이어지는 문단(코드로 오인하지 않게)
        var ni = nx.match(/^(\s*)/)[1].length;
        if (items.length && nx.trim() && ni > indent) { items[items.length - 1].push(''); i++; continue; }
        break;
      }
      var ind = line.match(/^(\s*)/)[1].length;
      if (ind > indent && items.length) { items[items.length - 1].push(line.slice(Math.min(ind, indent + 2))); i++; continue; }
      break;
    }
    var tag = ordered ? 'ol' : 'ul';
    var start = ordered && first[2] !== '1' ? ' start="' + parseInt(first[2], 10) + '"' : '';
    var out = '<' + tag + start + '>';
    items.forEach(function (it) {
      var text = it[0], rest = it.slice(1), cls = '';
      var cb = text.match(/^\[( |x|X)\]\s+(.*)$/);
      if (cb) {
        var on = cb[1] !== ' ';
        text = '<span class="cb' + (on ? ' on' : '') + '" role="img" aria-label="' + (on ? '됨' : '안 됨') + '"></span>' + inline(cb[2]);
        cls = ' class="task' + (on ? ' done' : '') + '"';
      }
      else text = inline(text);
      out += '<li' + cls + '>' + text + (rest.length ? block(rest) : '') + '</li>';
    });
    return { html: out + '</' + tag + '>', next: i };
  }

  global.MD = { render: render, inline: inline, escape: esc, stripFrontmatter: stripFrontmatter };
})(typeof window !== 'undefined' ? window : globalThis);
