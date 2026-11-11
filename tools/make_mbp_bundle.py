#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dev3 적용 묶음 만들기 — 설치 프로그램 없이 폴더 하나를 복사해 쓴다 (Tailscale 없는 기기용).

묶음 = 클라이언트 스크립트(파이썬 표준 라이브러리만, pip 불필요) + 서버 주소·토큰 놓는 도우미 +
       curl 만으로 보내기·받기 예시 + 이 기기 세션 주소 목록. 토큰 값은 묶음에 없다(사용자·secrets 가 놓는다).

    python3 tools/make_mbp_bundle.py <출력폴더> --server https://board.example.invalid/board \\
        [--addrs proj:p91,proj:p97 | --roster roster.csv --team tfm [--device dev3]]
"""
import argparse
import csv
import io
import os
import shutil
import stat
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CLIENT = os.path.join(os.path.dirname(HERE), "client")
FILES = ["board_common.py", "board_send.py", "board_inbox.py", "board_reply.py", "board_status.py",
         "board_watch.py", "board_bell.py", "board_watch_loop.sh", "__init__.py"]

SETUP = """#!/bin/sh
# 서버 주소 파일을 만든다 (한 번). 사용: sh setup_server.sh https://…/board
set -eu
[ $# -eq 1 ] || { echo "사용: sh setup_server.sh <서버 주소, 예 https://board.example.invalid/board>"; exit 2; }
D="${BOARD_MAIL_HOME:-$HOME/.config/board-mail}"
mkdir -p "$D/tokens"
printf '%s\\n' "$1" > "$D/server"
echo "서버 주소 파일: $D/server"
"""

PLACE = """#!/bin/sh
# 세션 토큰 파일을 만든다 (세션마다 한 번). 값은 화면에 안 보이고 출력하지 않는다.
# 사용: sh place_token.sh proj:p91      → 토큰을 붙여 넣고 Enter (입력은 가려진다)
set -eu
[ $# -eq 1 ] || { echo "사용: sh place_token.sh <주소, 예 proj:p91>"; exit 2; }
D="${BOARD_MAIL_HOME:-$HOME/.config/board-mail}"
mkdir -p "$D/tokens"
F="$D/tokens/$(printf '%s' "$1" | sed 's/:/__/')"
printf '토큰(보이지 않음): '
stty -echo 2>/dev/null || true
IFS= read -r T
stty echo 2>/dev/null || true
printf '\\n'
[ -n "$T" ] || { echo "빈 토큰 — 만들지 않았다"; exit 2; }
( umask 077; printf '%s' "$T" > "$F" )
chmod 600 "$F"
unset T
echo "토큰 파일: $F (권한 600)"
"""

CHECK = """#!/bin/sh
# 연결 확인 (토큰 없이 서버 건강 + 토큰 있으면 내 게시판 한 번). 사용: sh check.sh [주소]
D="${BOARD_MAIL_HOME:-$HOME/.config/board-mail}"
S="$(cat "$D/server" 2>/dev/null || echo "")"
[ -n "$S" ] || { echo "서버 주소 파일이 없다 — sh setup_server.sh <주소>"; exit 2; }
echo "서버: $S"
echo "[1] 건강 확인 (JSON 이 와야 한다 — HTML 이 오면 주소나 /board 접두가 틀린 것):"
curl -sS -m 15 "$S/v0/health"; echo
if [ $# -ge 1 ]; then
  F="$D/tokens/$(printf '%s' "$1" | sed 's/:/__/')"
  [ -f "$F" ] || { echo "[2] 토큰 파일 없음: $F"; exit 2; }
  echo "[2] 내 게시판 안 읽은 편지 (건수만):"
  curl -sS -m 15 -H "Authorization: Bearer $(cat "$F")" "$S/v0/boards/$(printf '%s' "$1" | sed 's/:/__/')/letters?state=unread&limit=1"; echo
fi
"""


def readme(server, addrs, gen):
    lst = "\n".join(f"- `{a}`" for a in addrs) or "- (명단으로 정한다 — addresses.txt)"
    return f"""# dev3 적용 묶음 — 게시판을 Tailscale 없이 쓰기

서버 주소: `{server}` (공개 https, 경로 접두 `/board` 포함). {gen}
파이썬 3.8+ 표준 라이브러리만 쓴다 — **pip·설치 프로그램 없음**. 이 폴더를 통째로 dev3 에 복사해 쓴다.

## 세션 주소 (명단으로 확정)
{lst}

## 1. 서버 주소 + 토큰 파일 (세션마다)
```sh
sh setup_server.sh {server}          # 한 번 — ~/.config/board-mail/server
sh place_token.sh proj:p91      # 세션마다 — 토큰을 붙여 넣는다(가려짐, 출력 없음, 파일 권한 600)
sh check.sh proj:p91            # JSON 이 오면 성공
```
토큰은 `role:r40` 절차로 받는다. **토큰 값을 편지·채팅·로그에 쓰지 마라.**

## 2. 클라이언트 스크립트
`client/` 폴더가 그대로 클라이언트다. 아무 곳에 두고 `python3 <폴더>/client/board_watch.py <주소>` 로 쓴다.
```sh
python3 client/board_watch.py proj:p91 --baseline        # 감시 (run_in_background) — 첫 실행은 --baseline
python3 client/board_inbox.py proj:p91 --show <id>       # 읽기 → --ack <id> 로 확인
python3 client/board_send.py 편지.md                           # 보내기 (frontmatter 편지 파일)
```
**방화벽이 긴 폴링을 끊으면** 대기 시간을 줄인다: `--wait 10`, 그래도 끊기면 짧은 폴링 `--wait 0 --interval 10`.
회사 프록시: https 주소는 기기·회사 프록시 설정을 자동으로 따른다(끄려면 `BOARD_USE_PROXY=0`). 회사 TLS 검사 인증서가
문제면 `SSL_CERT_FILE=/경로/회사CA.pem`.

## 3. curl 만으로 보내기·받기 (파이썬도 없을 때)
`curl_examples.md` 참고 — 세 줄이다.

## 문제가 생기면
- `sh check.sh <주소>` 의 [1] 에 JSON 이 안 오고 HTML 이 오면 → 주소나 `/board` 접두가 틀렸다.
- 401/403 → 토큰 파일이 그 주소 것인지(`tokens/proj__p91`), 값에 줄바꿈·공백이 없는지.
- 서버 불통이 3번 이어지면 `board_watch` 는 볼트 `inbox.py` 폴백을 쓴다(`--inbox-py` 를 줬을 때).
"""


def curl_md(server):
    return f"""# curl 만으로 보내기·받기

```sh
B={server}; A=proj:p91; T=$(cat ~/.config/board-mail/tokens/$(echo $A | sed 's/:/__/'))   # 토큰은 변수에만(출력 금지)
curl -sS -X POST "$B/v0/letters" -H "Authorization: Bearer $T" -H "Content-Type: application/json" -d '{{"from":"'$A'","to":["role:lead"],"subject":"제목","body_md":"본문","impact":"low"}}'   # 보내기
curl -sS -H "Authorization: Bearer $T" "$B/v0/boards/$(echo $A | sed 's/:/__/')/letters?state=unread"   # 받기(안 읽은 편지 JSON)
curl -sS -X POST -H "Authorization: Bearer $T" "$B/v0/letters/<편지 id>/ack"   # 확인(읽음)
```
- `from` 은 **자기 주소**여야 한다(아니면 403). `impact` 는 low|medium|high.
- 긴 폴링(감시): 받기 주소 끝에 `&wait=25` — 새 편지가 올 때까지 서버가 붙잡았다가 답한다. 방화벽이 끊으면 `wait` 을 빼고 10초마다 부른다.
- `<편지 id>` 의 `:` 는 그대로 써도 된다.
"""


def pick_addrs(a):
    if a.addrs:
        return [x.strip() for x in a.addrs.split(",") if x.strip()]
    if a.roster:
        with open(a.roster, encoding="utf-8-sig", newline="") as fh:
            lines = [ln for ln in fh if ln.strip() and not ln.lstrip().startswith("#")]
        out = []
        for r in csv.DictReader(io.StringIO("".join(lines))):
            r = {(k or "").strip(): (v or "").strip() for k, v in r.items()}
            if (not a.team or r.get("team") == a.team) and (not a.device or r.get("device") == a.device):
                out.append(r["address"])
        return out
    return []


def main(argv=None):
    ap = argparse.ArgumentParser(description="dev3 적용 묶음(폴더) 만들기")
    ap.add_argument("out", help="출력 폴더(없으면 만든다, 있으면 안의 묶음 파일을 덮어쓴다)")
    ap.add_argument("--server", required=True, help="서버 주소(경로 접두 포함), 예 https://….example.invalid/board")
    ap.add_argument("--addrs", help="쉼표로 구분한 세션 주소")
    ap.add_argument("--roster", help="명단 CSV(address,team,device) — --team/--device 로 거른다")
    ap.add_argument("--team")
    ap.add_argument("--device")
    a = ap.parse_args(argv)
    server = a.server.rstrip("/")
    if not server.startswith(("http://", "https://")):
        print("❌ 서버 주소는 http(s):// 로 시작해야 한다", file=sys.stderr)
        return 2
    addrs = pick_addrs(a)
    try:
        rev = subprocess.run(["git", "-C", os.path.dirname(HERE), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        rev = ""
    gen = f"(board-mail {rev} 에서 만듦)" if rev else ""
    os.makedirs(os.path.join(a.out, "client"), exist_ok=True)
    for f in FILES:
        shutil.copyfile(os.path.join(CLIENT, f), os.path.join(a.out, "client", f))
    for name, body in (("setup_server.sh", SETUP), ("place_token.sh", PLACE), ("check.sh", CHECK),
                       ("README.md", readme(server, addrs, gen)), ("curl_examples.md", curl_md(server)),
                       ("addresses.txt", "\n".join(addrs) + ("\n" if addrs else ""))):
        p = os.path.join(a.out, name)
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(body)
        if name.endswith(".sh"):
            os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR)
    print(f"✅ 묶음 {a.out} — 클라이언트 {len(FILES)}파일 · 주소 {len(addrs)}개 · 서버 {server}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
