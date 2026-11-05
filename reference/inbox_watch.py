#!/usr/bin/env python3
"""편지 감시 — 내 앞으로 **새** 편지가 왔을 때만 끝난다 (소유: role:coordinator · 신설 261022).

왜: 「편지 폴더가 바뀌면 깬다」 감시는 남의 편지에도 전 세션을 깨웠다.
    261022 실측 — 감시 22개 × 새 편지 ~30통/10시간 = 기상 수백 회, 수신은 거의 0, 토큰 대부분 소모(team-sidebiz 보고).
어떻게: 수신 판정을 셸 안에서 `inbox.py <주소> --direct`로 한다. 판정에는 토큰이 들지 않는다.
    시작할 때 이미 열린 내 앞 편지 목록을 기준으로 잡고, 그 목록에 **없던 파일이 생길 때만** 출력하고 끝난다.
    (이미 열린 편지가 남아 있어도 헛깨움이 생기지 않는다.)

쓰는 법 (run_in_background):
    python3 _meta/tools/inbox_watch.py <내 주소>            # 30분 간격
    python3 _meta/tools/inbox_watch.py <내 주소> --interval 60 --once   # 시험: 한 번만 보고 끝
"""
import argparse
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
INBOX = os.path.join(HERE, "inbox.py")
NAME = re.compile(r"(\S+\.md)\s*$")


def direct_letters(addr):
    out = subprocess.run([sys.executable, INBOX, addr, "--direct"], capture_output=True, text=True).stdout
    return {m.group(1) for line in out.splitlines() if (m := NAME.search(line))}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("addr")
    ap.add_argument("--interval", type=int, default=1800)
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args()
    base = direct_letters(a.addr)
    while True:
        if not a.once:
            time.sleep(a.interval)
        new = sorted(direct_letters(a.addr) - base)
        if new:
            print(f"📬 {a.addr} 앞 새 편지 {len(new)}통 — inbox.py {a.addr} 로 처리하라")
            for n in new:
                print("   ", n)
            return 0
        if a.once:
            print(f"새 편지 없음 (기준 {len(base)}통)")
            return 0


if __name__ == "__main__":
    sys.exit(main())
