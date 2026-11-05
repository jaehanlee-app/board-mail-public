#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""같은 기기 초인종 — 현행 `확인하라 — <파일명>` 을 board_watch 가 듣는 자리에 넣는다 (WP2, 세션 B).

볼트에 편지 파일을 손으로(또는 다른 도구로) 썼을 때, 같은 기기에서 그 주소를 감시 중인 세션을 바로 깨운다.
board_send.py 는 보낼 때 이걸 스스로 누르므로 따로 안 해도 된다.

쓰는 법:
    python3 client/board_bell.py role:coordinator 261105_infra-to-meta_x.md     # 한 주소
    python3 client/board_bell.py all 261105_x.md --from role:lead  # 이 기기 감시 전원(보낸 이 빼고)
    python3 client/board_bell.py --list                                   # 감시 중 주소·쌓인 초인종
종료 코드: 0=하나 이상 누름  1=이 기기에 그 주소 감시 없음  2=사용법 오류
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import board_common as bc  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description="같은 기기 초인종 누르기")
    ap.add_argument("addr", nargs="?", help="받는 주소, all 이면 이 기기 감시 전원")
    ap.add_argument("name", nargs="?", help="편지 파일 이름(예: 261105_a-to-b_x.md 또는 <id>.md)")
    ap.add_argument("--from", dest="sender", help="보낸 주소 — all 일 때 빼고 누른다")
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args(argv)
    bc.utf8_stdio()
    if a.list:
        boards = sorted(bc.bell_boards())
        print(f"🔔 이 기기 감시 주소 {len(boards)}개 ({os.path.join(bc.config_dir(), 'bell')})")
        for b in boards:
            names = [n for _, n in bc.peek_bells(b)]
            print(f"   {b:<28} 쌓인 초인종 {len(names)}" + (f": {', '.join(names[:5])}" if names else ""))
        return 0
    if not a.addr or not a.name:
        ap.print_usage()
        return 2
    name = os.path.basename(a.name)
    targets = [b for b in bc.bell_boards() if b != a.sender] if a.addr == "all" else [a.addr]
    rung = [b for b in targets if bc.ring(b, name)]
    for b in rung:
        print(f"🔔 {b} ← {bc.BELL_TEXT.format(name=name)}")
    if not rung:
        print(f"이 기기에 {a.addr} 감시가 없다 — 초인종 안 누름", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
