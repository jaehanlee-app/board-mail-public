#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""편지 상태 바꾸기 — open → done 등 (API v1 ⊕ POST /v0/letters/<id>/status) (WP2, 세션 B).

보낸 게시판·받는 게시판(방송 포함)·관리자가 바꿀 수 있다. 서버 export·/md 의 `status:` 줄도 바뀐다
→ 볼트 사본(WP4)과 inbox.py 에서도 닫힌 편지가 된다. board_inbox 기본 목록은 open 만 보이므로 거기서 빠진다.

쓰는 법:
    python3 client/board_status.py role:coordinator <id>                 # done 으로
    python3 client/board_status.py role:coordinator <id> <id2> --to wip  # 다른 상태로
    python3 client/board_status.py role:coordinator <id> --to open        # 다시 열기
종료 코드: 0=바꿈(또는 이미 그 상태)  2=설정·권한 오류·없는 편지  3=서버 불통
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import board_common as bc  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description="편지 상태 바꾸기 (기본 done)")
    ap.add_argument("addr", help="내 주소(토큰 고르기용), 예: role:coordinator")
    ap.add_argument("ids", nargs="+", metavar="ID")
    ap.add_argument("--to", dest="status", default="done", help="새 상태(open·done·wip·cancelled …), 기본 done")
    ap.add_argument("--server")
    ap.add_argument("--token")
    a = ap.parse_args(argv)
    bc.utf8_stdio()
    token = bc.token_for(a.addr, a.token)
    if not token:
        print(f"❌ 토큰 없음 — $BOARD_TOKEN 또는 {os.path.join(bc.config_dir(), 'token')}", file=sys.stderr)
        return 2
    c = bc.Client(a.server, token)
    code = 0
    for lid in a.ids:
        try:
            r = c.set_status(lid, a.status)
        except bc.Unreachable as e:
            print(f"⚠️ 서버 불통: {e}", file=sys.stderr)
            return 3
        except bc.ApiError as e:
            why = {403: "이 게시판이 보내거나 받은 편지가 아니다", 404: "없는 편지(또는 상태 API 가 없는 옛 서버)",
                   400: "상태 이름이 틀렸다(소문자로 시작, 32자 이하)"}.get(e.status, str(e))
            print(f"❌ {lid}: {why} ({e.status})", file=sys.stderr)
            code = 2
            continue
        ch = "" if r.get("changed", True) else " (이미 그 상태)"
        print(f"✔ {lid}: {r.get('previous', '?')} → {r.get('status', a.status)}{ch}")
    return code


if __name__ == "__main__":
    sys.exit(main())
