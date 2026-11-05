#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""web/demo.html 만들기 — 서버 없이 파일 하나로 열리는 폰 웹 데모(가짜 데이터 내장).

  python3 web/tools/build_demo.py        → web/demo.html

index.html·app.css·md.js·app.js·mock/*.json 을 한 파일로 합친다(본판과 늘 같은 코드).
app.js 는 window.BOARD_MAIL_DEMO 가 있으면 가짜 모드(데모)로 돌고, 설정을 저장하지 않으며 서비스워커를 등록하지 않는다.
읽음·쓰기·상태 바꾸기는 그 브라우저 저장소에만 쌓인다(설정 → 「데모 처음 상태로」).
"""
import base64
import json
import pathlib
import re

WEB = pathlib.Path(__file__).resolve().parents[1]


def demo_letters():
    letters = json.loads((WEB / 'mock' / 'letters.json').read_text(encoding='utf-8'))
    extra = [
        {
            'id': '261105-133000_role__lead_880001', 'from': 'role:lead', 'to': ['user'], 'cc': ['role:coordinator'],
            'subject': '긴 편지 — P1 시제품 중간 보고(접기 시험)', 'impact': 'medium', 'for_program': 'teams',
            'created_at': '2026-11-05T13:30:00+09:00', 'acks': [], 'masked_count': 0, 'status': 'open',
            'body_md': '# P1 중간 보고\n\n' + '\n\n'.join(
                '## %d. %s\n\n%s\n\n| 항목 | 값 |\n|---|---|\n| 지연 p50 | %.1f초 |\n| 누락 | 0 |\n\n- [x] 측정\n- [ ] 대조'
                % (i + 1, t, '이 절은 접기 시험용 긴 본문이다. ' * 6, 0.2 + i * 0.1)
                for i, t in enumerate(['서버', '감시', '폰 웹', '사본', '설치', '이전', '정책', '장애 훈련'])),
        },
        {
            'id': '261105-131500_proj__client-tools_880002', 'from': 'proj:client-tools', 'to': ['role:lead'], 'cc': ['user'],
            'subject': '감시 스크립트 재장전 — 완료', 'impact': 'low', 'for_program': 'teams',
            'created_at': '2026-11-05T13:15:00+09:00', 'masked_count': 0, 'status': 'done',
            'acks': [{'board': 'role:lead', 'acked_at': '2026-11-05T13:16:10+09:00'}, {'board': 'user', 'acked_at': '2026-11-05T13:20:00+09:00'}],
            'status_history': [{'status': 'done', 'by': 'role:lead', 'at': '2026-11-05T13:17:00+09:00'}],
            'body_md': '재장전 뒤 커서를 `~/.board-mail/cursor` 에 둔다.\n\n```bash\nboard_watch --wait 25 role:lead\n```\n\n- [x] 종료 코드 3 = 새 편지\n- [x] 재장전 계측\n',
        },
        {
            'id': '261105-132000_proj__e2e_880003', 'from': 'proj:e2e', 'to': ['all'], 'cc': [],
            'subject': '방송 — 오후 장애 훈련 15:00', 'impact': 'high', 'for_program': '',
            'created_at': '2026-11-05T13:20:00+09:00', 'acks': [], 'masked_count': 0, 'status': 'open',
            'body_md': '모두에게: **15:00** 서버를 내렸다 올린다. iCloud 폴백으로 넘어가는지 본다.\n\n> 확인만 달면 된다.',
        },
    ]
    have = {l['id'] for l in letters}
    return letters + [l for l in extra if l['id'] not in have]


def data_uri(path, mime):
    return 'data:%s;base64,%s' % (mime, base64.b64encode(path.read_bytes()).decode())


def inline_js(code):
    return code.replace('</script', '<\\/script')


def build():
    html = (WEB / 'index.html').read_text(encoding='utf-8')
    css = (WEB / 'app.css').read_text(encoding='utf-8')
    md = (WEB / 'md.js').read_text(encoding='utf-8')
    app = (WEB / 'app.js').read_text(encoding='utf-8')
    data = {
        'boards': json.loads((WEB / 'mock' / 'boards.json').read_text(encoding='utf-8')),
        'letters': demo_letters(),
    }
    demo = 'window.BOARD_MAIL_DEMO = ' + json.dumps(data, ensure_ascii=False).replace('</', '<\\/') + ';'

    html = html.replace('<title>게시판 편지함</title>', '<title>편지함 데모</title>')
    html = re.sub(r'<link rel="manifest"[^>]*>\n', '', html)
    html = html.replace('href="icons/icon.svg"', 'href="' + data_uri(WEB / 'icons' / 'icon.svg', 'image/svg+xml') + '"')
    html = html.replace('href="icons/apple-touch-icon.png"', 'href="' + data_uri(WEB / 'icons' / 'apple-touch-icon.png', 'image/png') + '"')
    html = html.replace('href="icons/icon-192.png"', 'href="' + data_uri(WEB / 'icons' / 'icon-192.png', 'image/png') + '"')
    html = html.replace('<link rel="stylesheet" href="app.css">', '<style>\n' + css + '\n</style>')
    html = html.replace('<script src="md.js"></script>\n<script src="app.js"></script>',
                        '<script>\n' + inline_js(demo) + '\n</script>\n<script>\n' + inline_js(md) + '\n</script>\n<script>\n' + inline_js(app) + '\n</script>')
    assert 'src="app.js"' not in html and '<style>' in html, '합치기 실패 — index.html 모양이 바뀌었나?'
    head = '<!-- 자동 생성: python3 web/tools/build_demo.py — 손으로 고치지 말 것(원본: index.html·app.css·md.js·app.js·mock/) -->\n'
    out = WEB / 'demo.html'
    out.write_text(html.replace('<!doctype html>\n', '<!doctype html>\n' + head, 1), encoding='utf-8')
    return out, len(data['letters'])


def fragment(dest):
    """문서 틀(<!doctype>·<html>·<head>·<body>)을 뺀 판 — 틀을 스스로 씌우는 호스팅(예: 아티팩트)에 올릴 때."""
    html = (WEB / 'demo.html').read_text(encoding='utf-8')
    head = re.search(r'<head>(.*?)</head>', html, re.S).group(1)
    body = re.search(r'<body>(.*)</body>', html, re.S).group(1)
    head = re.sub(r'<meta (charset|name="viewport")[^>]*>\n?', '', head)
    title = re.search(r'<title>.*?</title>\n?', head).group(0)
    head = head.replace(title, '')
    pathlib.Path(dest).write_text(title + head + body, encoding='utf-8')
    return dest


if __name__ == '__main__':
    import sys
    out, n = build()
    print('%s (%d KB, 편지 %d통)' % (out, out.stat().st_size // 1024, n))
    if len(sys.argv) > 2 and sys.argv[1] == '--fragment':
        print('조각:', fragment(sys.argv[2]))
