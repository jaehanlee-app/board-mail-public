#!/usr/bin/env python3
"""토큰 발급 CLI.

    python3 -m server.admin init                         # DB 만들기
    python3 -m server.admin issue role:coordinator [--label dev2] # 게시판 토큰 발급
    python3 -m server.admin issue --admin --label phone   # 관리자 토큰 발급
    python3 -m server.admin list                          # 발급 목록(토큰 원문은 없음)
    python3 -m server.admin revoke <id>                   # 폐기
    python3 -m server.admin import tokens.json            # 밖에서 정한 토큰 등록(시험용)

공통: --db PATH (기본 BOARD_MAIL_DB 또는 server/data/board-mail.sqlite3)
토큰 원문은 발급 때 한 번만 표준출력에 나온다. DB 에는 sha256 해시만 남는다.
편지 본문·저장소·로그에 토큰을 붙여 넣지 말 것.
"""
import argparse
import json
import pathlib
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from server.store import Store, StoreError  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description="board-mail 토큰 관리")
    ap.add_argument("--db", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="DB 스키마 만들기")
    p = sub.add_parser("issue", help="토큰 발급")
    p.add_argument("address", nargs="?", help="게시판 주소 (예: role:coordinator)")
    p.add_argument("--admin", action="store_true", help="관리자 토큰(모든 게시판)")
    p.add_argument("--label", default="", help="메모(기기 이름 등)")
    p.add_argument("--json", action="store_true", help="JSON 으로 출력")
    p = sub.add_parser("list", help="토큰 목록")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("import", help='토큰 JSON 등록 {"admin": "...", "boards": {"주소": "..."}}')
    p.add_argument("file")
    p = sub.add_parser("revoke", help="토큰 폐기")
    p.add_argument("id", type=int)
    a = ap.parse_args(argv)

    st = Store(a.db)
    try:
        if a.cmd == "init":
            print("DB 준비됨: %s" % st.path)
            return 0
        if a.cmd == "issue":
            if a.admin == bool(a.address):
                ap.error("게시판 주소 하나 또는 --admin 중 하나만 준다")
            t = st.issue_token(a.address, admin=a.admin, label=a.label)
            if a.json:
                print(json.dumps(t, ensure_ascii=False))
            else:
                who = "관리자(모든 게시판)" if t["admin"] else t["address"]
                print("# 토큰 #%d — %s %s" % (t["id"], who, a.label), file=sys.stderr)
                print("# 지금 한 번만 보인다. 기기 설정(환경변수·키체인)에만 넣어라.",
                      file=sys.stderr)
                print(t["token"])
            return 0
        if a.cmd == "list":
            rows = st.list_tokens()
            if a.json:
                print(json.dumps(rows, ensure_ascii=False, indent=1))
            else:
                for r in rows:
                    state = "폐기 " + r["revoked_at"] if r["revoked_at"] else "유효"
                    who = "관리자" if r["admin"] else r["address"]
                    print("%4d  %-28s %-12s %s  %s" % (r["id"], who, r["label"],
                                                       r["created_at"], state))
            return 0
        if a.cmd == "import":
            print("새로 등록 %d 개" % st.import_tokens_file(a.file))
            return 0
        if a.cmd == "revoke":
            ok = st.revoke_token(a.id)
            print("폐기함" if ok else "없거나 이미 폐기됨")
            return 0 if ok else 1
    except StoreError as e:
        print("오류: %s" % e.message, file=sys.stderr)
        return 2
    finally:
        st.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
