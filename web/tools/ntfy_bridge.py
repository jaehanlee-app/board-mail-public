#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""board-mail → ntfy 다리: 새 편지가 오면 ntfy 주제에 알림을 발행한다(폰의 ntfy 앱·폰 웹이 받는다).

표준 라이브러리만. 서버와 같은 기기(dev1)에서 띄우는 것을 가정.
  - 기본(--only user): 내 앞(`user` 게시판) 편지만. 서버의 긴 폴링(wait=30)을 써서 바로 알린다.
  - --all: 모든 편지(관리자 전체 목록 /v0/letters 를 --interval 초마다).
  - --min-impact high: 그 중요도 이상만.
알림에 싣는 것: 제목(서버가 이미 비밀을 가린 것)·보낸이·받는이·편지 주소. **본문은 싣지 않는다.**

쓰는 법:
  BOARD_MAIL_TOKEN=<관리자 토큰> python3 web/tools/ntfy_bridge.py \
      --server http://127.0.0.1:8787 --ntfy https://ntfy.sh/<긴-주제-이름> --web http://dev1:8787/web/
  자체 ntfy 가 토큰을 요구하면 NTFY_TOKEN=<tk_…> 환경변수.
처음 띄우면 지금 커서부터 본다(옛 편지로 알림 폭탄 안 냄). 커서는 --state 파일에 남긴다.
"""
import argparse, json, os, sys, time, urllib.request, urllib.error, urllib.parse

IMPACT = {'': 0, 'low': 1, 'medium': 2, 'high': 3}


def http(method, url, token=None, body=None, timeout=40):
    h = {'Accept': 'application/json'}
    if token:
        h['Authorization'] = 'Bearer ' + token
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode('utf-8')
        h['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        t = r.read().decode('utf-8')
        return json.loads(t) if t else None


def ntfy_root_topic(url):
    u = urllib.parse.urlsplit(url.rstrip('/'))
    parts = [p for p in u.path.split('/') if p]
    if not parts:
        raise SystemExit('--ntfy 는 https://서버/주제 꼴이어야 한다')
    topic = parts.pop()
    root = urllib.parse.urlunsplit((u.scheme, u.netloc, '/' + '/'.join(parts) + ('/' if parts else ''), '', ''))
    return root, topic


def message_for(letter, web):
    imp = letter.get('impact') or ''
    to = ', '.join(letter.get('to') or [])
    msg = {
        'title': ('[%s] ' % imp if imp else '') + (letter.get('subject') or '(제목 없음)')[:200],
        'message': '%s → %s' % (letter.get('from', ''), to),
        'tags': ['envelope'] + (['warning'] if imp == 'high' else []),
        'priority': 4 if imp == 'high' else 3,
    }
    if web:
        msg['click'] = web.split('#')[0] + '#/l/' + urllib.parse.quote(letter['id'], safe='')
    return msg


def publish(root, topic, msg, ntfy_token=None):
    body = dict(msg, topic=topic)
    return http('POST', root, token=ntfy_token, body=body, timeout=15)


def load_state(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(path, st):
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(st, f)
    os.replace(tmp, path)


def main(argv=None):
    ap = argparse.ArgumentParser(description='board-mail 새 편지 → ntfy 알림')
    ap.add_argument('--server', default=os.environ.get('BOARD_MAIL_URL', 'http://127.0.0.1:8787'))
    ap.add_argument('--ntfy', required=True, help='구독 주소 https://서버/주제')
    ap.add_argument('--web', default='', help='알림을 누르면 열 폰 웹 주소 (예: http://dev1:8787/web/)')
    scope = ap.add_mutually_exclusive_group()
    scope.add_argument('--only', default='user', help='이 게시판 앞 편지만 (기본 user)')
    scope.add_argument('--all', action='store_true', help='모든 편지')
    ap.add_argument('--min-impact', default='', choices=['', 'low', 'medium', 'high'])
    ap.add_argument('--interval', type=float, default=10, help='--all 일 때 몇 초마다 (기본 10)')
    ap.add_argument('--state', default=os.path.expanduser('~/.board-mail-ntfy.json'))
    ap.add_argument('--once', action='store_true', help='한 번만 보고 끝(시험용)')
    a = ap.parse_args(argv)

    token = os.environ.get('BOARD_MAIL_TOKEN')
    if not token:
        raise SystemExit('BOARD_MAIL_TOKEN(관리자 토큰) 환경변수가 필요하다')
    ntfy_token = os.environ.get('NTFY_TOKEN')
    root, topic = ntfy_root_topic(a.ntfy)
    server = a.server.rstrip('/')
    key = '*' if a.all else a.only
    st = load_state(a.state)
    cursor = st.get(key)
    if cursor is None:
        cursor = str(http('GET', server + '/v0/health').get('cursor', '0'))
        st[key] = cursor
        save_state(a.state, st)
        print('시작 커서 %s (%s)' % (cursor, key), flush=True)

    path = '/v0/letters' if a.all else '/v0/boards/%s/letters' % urllib.parse.quote(a.only.replace(':', '__', 1), safe='')
    backoff = 1
    while True:
        try:
            q = {'since': cursor, 'limit': 100}
            if not a.all and not a.once:
                q['wait'] = 30
            r = http('GET', server + path + '?' + urllib.parse.urlencode(q), token=token)
            letters = r.get('letters', [])
            for l in letters:
                if IMPACT.get(l.get('impact') or '', 0) >= IMPACT[a.min_impact] and l.get('from') != 'user':
                    publish(root, topic, message_for(l, a.web), ntfy_token)
                    print('알림 %s' % l['id'], flush=True)
                cursor = str(l.get('cursor') or l.get('seq') or cursor)
            cursor = str(r.get('next_cursor') or cursor)
            st[key] = cursor
            save_state(a.state, st)
            backoff = 1
            if a.once:
                return 0
            if r.get('has_more'):
                continue
            if a.all:
                time.sleep(a.interval)
        except urllib.error.HTTPError as e:
            body = e.read()
            print('HTTP %s %s' % (e.code, body[:200]), file=sys.stderr, flush=True)
            if e.code in (401, 403):
                return 2
            if e.code == 409 and b'cursor_ahead' in body:
                # 서버 DB 가 바뀌었다(새 DB·복원) — 서버 마지막 커서로 맞춘다(옛 편지 알림을 쏟지 않게, 통합 F 2라운드)
                try:
                    cursor = str(json.loads(body.decode('utf-8')).get('cursor') or '0')
                except ValueError:
                    cursor = '0'
                st[key] = cursor
                save_state(a.state, st)
                continue
            time.sleep(backoff); backoff = min(backoff * 2, 60)
        except (urllib.error.URLError, OSError, ValueError) as e:
            print('연결 실패: %s' % e, file=sys.stderr, flush=True)
            if a.once:
                return 1
            time.sleep(backoff); backoff = min(backoff * 2, 60)


if __name__ == '__main__':
    sys.exit(main())
