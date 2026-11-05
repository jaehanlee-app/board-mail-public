#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""게시판 편지함 — 내 앞 열린(안 읽은) 편지 목록 + 수신 확인(ack) (WP2, 세션 B).

현행 `inbox.py <주소>` 의 게시판판. 목록은 to·cc·방송(all) 전부(서버가 걸러 준다).
ack 는 「읽었다」 표시이자 지연 측정의 끝점이다 — 편지를 **실제로 읽은 뒤** 찍어라.

쓰는 법:
    python3 client/board_inbox.py role:coordinator                 # 열린 편지 목록
    python3 client/board_inbox.py role:coordinator --show <id>     # 한 통 읽기(본문)
    python3 client/board_inbox.py role:coordinator --read          # 열린 편지 전부 본문까지 출력
    python3 client/board_inbox.py role:coordinator --ack <id> [<id> ...]
    python3 client/board_inbox.py role:coordinator --read --ack-all   # 전부 읽고 전부 확인
    python3 client/board_inbox.py role:coordinator --json          # 기계용
종료 코드: 0=열린 high 없음  1=열린 high 있음(먼저 처리하라)  2=설정 오류  3=서버 불통
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import board_common as bc  # noqa: E402


def show(l):
    to = ", ".join(bc.as_list(l.get("to")))
    cc = ", ".join(bc.as_list(l.get("cc")))
    print("─" * 60)
    print(f"id      : {l.get('id')}")
    print(f"from    : {l.get('from')}   →   to: {to}" + (f"   cc: {cc}" if cc else ""))
    print(f"subject : {l.get('subject', '')}")
    print(f"impact  : {l.get('impact', '')}   for_program: {l.get('for_program', '')}   "
          f"created: {l.get('created_at', '')}")
    print()
    print((l.get("body_md") or "").rstrip())
    print()


def main(argv=None):
    ap = argparse.ArgumentParser(description="게시판 편지함 — 열린 편지 목록·읽기·수신 확인")
    ap.add_argument("addr", help="내 주소, 예: role:coordinator")
    ap.add_argument("--server")
    ap.add_argument("--token")
    ap.add_argument("--show", metavar="ID", help="한 통 본문 보기")
    ap.add_argument("--read", action="store_true", help="목록의 본문까지 출력")
    ap.add_argument("--ack", nargs="+", metavar="ID", help="수신 확인할 편지 id")
    ap.add_argument("--ack-all", action="store_true", help="목록의 열린 편지 전부 수신 확인")
    ap.add_argument("--json", action="store_true", help="JSON 으로 출력")
    a = ap.parse_args(argv)
    bc.utf8_stdio()

    token = bc.token_for(a.addr, a.token)
    if not token:
        print(f"❌ 토큰 없음 — $BOARD_TOKEN 또는 {os.path.join(bc.config_dir(), 'token')}", file=sys.stderr)
        return 2
    c = bc.Client(a.server, token)
    try:
        if a.show:
            l = c.letter(a.show)
            l = l.get("letter", l) if isinstance(l, dict) else l
            print(json.dumps(l, ensure_ascii=False, indent=1)) if a.json else show(l)
            if not a.ack:
                return 0

        if a.ack and not a.ack_all:
            for lid in a.ack:
                c.ack(lid)
                print(f"👁 확인 {lid}")
            return 0

        letters, _ = c.all_letters(a.addr, state="unread")
        letters = [l for l in letters if l.get("from") != a.addr or a.addr in bc.as_list(l.get("to"))]
        if a.json:
            print(json.dumps(letters, ensure_ascii=False, indent=1))
        else:
            high = sum(1 for l in letters if l.get("impact") == "high")
            print(f"📬 {a.addr} 앞 열린 편지 {len(letters)}통"
                  + (f"  ·  🔴 high {high}통" if high else "  ·  🟢 high 없음"))
            for l in letters:
                print(" " + bc.summary_line(l))
                if a.read:
                    show(l)
        if a.ack_all:
            for l in letters:
                c.ack(l["id"])
            print(f"👁 {len(letters)}통 수신 확인", file=sys.stderr if a.json else sys.stdout)
            return 0
        return 1 if any(l.get("impact") == "high" for l in letters) else 0
    except bc.Unreachable as e:
        print(f"⚠️ 서버 불통: {e}\n   폴백: 현행 inbox.py {a.addr} 로 볼트 편지를 보라", file=sys.stderr)
        return 3
    except bc.ApiError as e:
        print(f"❌ 서버 거절: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
