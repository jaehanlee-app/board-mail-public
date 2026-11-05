#!/usr/bin/env python3
"""개발용 한 줄 기동 (`make dev`) — 서버 + 시험 토큰 + 클라이언트 설정을 `.dev/` 에 만들고 서버를 띄운다.

처음 실행 때 `.dev/tokens.json`(관리자 1 + 게시판 3)을 만들고, 클라이언트 설정 폴더
`.dev/home/`(server·tokens/<주소__>)를 채운다. 다른 창에서:

    export BOARD_MAIL_HOME=$PWD/.dev/home
    python3 client/board_watch.py role:coordinator          # 감시
    python3 client/board_send.py 편지.md             # 보내기 (from 의 토큰을 쓴다)

폰: 같은 Tailscale 망이면 `HOST=0.0.0.0 make dev` 후 http://<이 기기>:8787/web/ 에 관리자 토큰.
운영 토큰은 이렇게 만들지 말 것 — `python3 -m server.admin issue` / `tools/assign_boards.py`.
"""
import json
import os
import pathlib
import secrets
import socket
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
DEV = ROOT / ".dev"
BOARDS = ["role:coordinator", "role:lead", "proj:client-tools"]


def main():
    host = os.environ.get("HOST", "127.0.0.1")
    port = os.environ.get("PORT", "8787")
    DEV.mkdir(exist_ok=True)
    tf = DEV / "tokens.json"
    if not tf.exists():
        tf.write_text(json.dumps({
            "admin": "bmt_dev_admin_" + secrets.token_hex(8),
            "boards": {a: "bmt_dev_" + a.replace(":", "_") + "_" + secrets.token_hex(6) for a in BOARDS},
        }, indent=1), encoding="utf-8")
        os.chmod(tf, 0o600)
    toks = json.loads(tf.read_text(encoding="utf-8"))
    home = DEV / "home"
    (home / "tokens").mkdir(parents=True, exist_ok=True)
    url = "http://127.0.0.1:%s" % port
    (home / "server").write_text(url + "\n", encoding="utf-8")
    for a, t in toks["boards"].items():
        p = home / "tokens" / a.replace(":", "__")
        p.write_text(t + "\n", encoding="utf-8")
        os.chmod(p, 0o600)
    shown = socket.gethostname() if host == "0.0.0.0" else host
    print("── board-mail 개발 서버 ──────────────────────────────")
    print("  API     : %s/v0/health" % url)
    print("  폰 웹   : http://%s:%s/web/   관리자 토큰: %s" % (shown, port, toks["admin"]))
    print("  게시판  : " + ", ".join(toks["boards"]))
    print("  클라이언트: export BOARD_MAIL_HOME=%s" % home)
    print("            python3 client/board_watch.py role:coordinator")
    print("──────────────────────────────────────────────────────", flush=True)
    os.chdir(ROOT)
    os.execv(sys.executable, [sys.executable, "-m", "server.app", "--host", host, "--port", port,
                              "--db", str(DEV / "board.sqlite3"), "--tokens", str(tf),
                              "--web-dir", str(ROOT / "web")])


if __name__ == "__main__":
    main()
