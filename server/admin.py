#!/usr/bin/env python3
"""board-admin — 게시판·토큰·통계 관리 CLI.

DB 를 바로 다루거나(기본, 서버 기기에서), --url 로 서버의 /v0/admin API 를 쓴다(다른 기기에서).

    board-admin board list [--deleted] [--json]
    board-admin board create proj:new [--label 메모] [--token] [--from-now] [--backfill]
    board-admin board show proj:new
    board-admin board delete proj:new                 # 편지는 남기고, 그 게시판 토큰은 폐기
    board-admin token issue role:coordinator [--label dev2] [--json]
    board-admin token issue --admin --label phone
    board-admin token list [--address role:coordinator] [--active]
    board-admin token revoke 3
    board-admin token import tokens.json              # 밖에서 정한 토큰 등록(시험용)
    board-admin stats [--json] [--recent 20]          # 게시판별 안 읽은 수·편지 수·최근 활동
    board-admin migrate                               # 스키마 판 확인·올리기(로컬만)
    board-admin init                                  # DB 만들기(로컬만)

옛 꼴도 그대로 된다: `python3 -m server.admin issue role:coordinator`, `list`, `revoke 3`, `import f`.

공통: --db PATH (기본 BOARD_MAIL_DB 또는 server/data/board-mail.sqlite3)
      --url http://dev1:8787 --token-file F (또는 $BOARD_MAIL_TOKEN, 관리자 토큰)
토큰 원문은 발급 때 한 번만 표준출력에 나온다. DB 에는 sha256 해시만 남는다.
"""
import argparse
import json
import os
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from server import store as store_mod  # noqa: E402
from server.store import Store, StoreError  # noqa: E402


# --- 뒤쪽: 로컬 DB / HTTP -------------------------------------------------------
class Local:
    def __init__(self, db):
        self.st = Store(db)

    def close(self):
        self.st.close()

    def boards(self, deleted=False):
        out = []
        for b in self.st.list_boards(include_deleted=deleted):
            e = dict(b)
            e.update(self.st.board_stats(b["address"]))
            out.append(e)
        return out

    def board_create(self, addr, label, backfill, token, from_now=False):
        info, created = self.st.create_board(addr, label, backfill, from_now)
        out = dict(info, created=created)
        if token:
            t = self.st.issue_token(addr, label=label)
            out["token"] = {"id": t["id"], "token": t["token"]}
        return out

    def board_show(self, addr):
        info = self.st.board_info(addr) or {"address": addr, "registered": False}
        out = dict(info)
        out.update(self.st.board_stats(addr))
        return out

    def board_delete(self, addr):
        removed, n = self.st.delete_board(addr)
        if not removed and self.st.board_info(addr) is None:
            raise StoreError(404, "not_found", "등록된 게시판이 아니다: %s" % addr)
        return {"address": addr, "deleted": removed, "tokens_revoked": n}

    def token_issue(self, addr, admin, label):
        return self.st.issue_token(addr, admin=admin, label=label)

    def tokens(self):
        return self.st.list_tokens()

    def token_revoke(self, tid):
        return self.st.revoke_token(tid)

    def token_import(self, path):
        return self.st.import_tokens_file(path)

    def stats(self, recent=20):
        st = self.st
        out = st.global_stats()
        out["per_board"] = [dict(address=b["address"], registered=b["registered"],
                                 **st.board_stats(b["address"])) for b in st.list_boards()]
        out["recent"] = st.recent_activity(recent)
        return out


class Http:
    def __init__(self, url, token):
        self.url = url.rstrip("/")
        self.token = token

    def close(self):
        pass

    def req(self, method, path, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        r = urllib.request.Request(self.url + path, data=data, method=method, headers={
            "Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8") or "null")
        except urllib.error.HTTPError as e:
            try:
                b = json.loads(e.read().decode("utf-8"))
            except ValueError:
                b = {"error": "http", "message": str(e)}
            raise StoreError(e.code, b.get("error", "http"), b.get("message", ""))

    @staticmethod
    def u(addr):
        return urllib.parse.quote(store_mod.addr_to_url(addr), safe="")

    def boards(self, deleted=False):
        return self.req("GET", "/v0/admin/boards" + ("?deleted=1" if deleted else ""))["boards"]

    def board_create(self, addr, label, backfill, token, from_now=False):
        return self.req("POST", "/v0/admin/boards", {"address": addr, "label": label,
                                                     "backfill": backfill, "token": token,
                                                     "from_now": from_now})

    def board_show(self, addr):
        return self.req("GET", "/v0/admin/boards/" + self.u(addr))

    def board_delete(self, addr):
        return self.req("DELETE", "/v0/admin/boards/" + self.u(addr))

    def token_issue(self, addr, admin, label):
        return self.req("POST", "/v0/admin/tokens", {"address": addr, "admin": admin,
                                                     "label": label})

    def tokens(self):
        return self.req("GET", "/v0/admin/tokens")["tokens"]

    def token_revoke(self, tid):
        return self.req("DELETE", "/v0/admin/tokens/%d" % tid)["revoked"]

    def token_import(self, path):
        raise StoreError(400, "bad_request", "token import 는 서버 기기에서(--db) 한다")

    def stats(self, recent=20):
        return self.req("GET", "/v0/admin/stats?recent=%d" % recent)


# --- 출력 -------------------------------------------------------------------
def _t(s):
    """ISO 시각 → 'MM-DD HH:MM' (없으면 -)."""
    return s[5:16].replace("T", " ") if s else "-"


def print_boards(rows):
    print("%-30s %-5s %6s %6s %6s %6s  %-11s  %s" % ("게시판", "등록", "받음", "안읽음", "열림",
                                                    "보냄", "최근 활동", "메모"))
    for b in rows:
        flag = "삭제" if b.get("deleted_at") else ("○" if b.get("registered") else "-")
        print("%-30s %-5s %6d %6d %6d %6d  %-11s  %s" % (
            b["address"], flag, b.get("letters", 0), b.get("unread", 0), b.get("open", 0),
            b.get("sent", 0), _t(b.get("last_activity")), b.get("label", "")))


def print_stats(s):
    lat = s.get("ack_latency_ms_24h") or {}
    print("편지 %d (24시간 %d) · 확인 %d (24시간 %d) · 열린 편지 %d · 게시판 %d · 토큰 %d · 커서 %s · 스키마 v%s"
          % (s["letters"], s["letters_24h"], s["acks"], s["acks_24h"], s["open"], s["boards"],
             s["tokens"], s["cursor"], s["schema_version"]))
    if lat.get("n"):
        print("확인 지연(24시간, 폰 제외): n=%d · 중앙 %.1fs · p90 %.1fs · 최대 %.1fs"
              % (lat["n"], lat["p50"] / 1000, lat["p90"] / 1000, lat["max"] / 1000))
    if "waiting" in s:
        print("긴 폴링 대기 %d · 푸시 %s" % (s["waiting"], s.get("push")))
    print()
    print_boards(sorted(s["per_board"], key=lambda b: (-b["unread"], b["address"])))
    if s.get("recent"):
        print()
        print("최근 편지")
        for r in s["recent"]:
            print("  %s  %-6s %-5s %-24s → %-28s %s" % (_t(r["created_at"]), r["impact"] or "-",
                  r["status"], r["from"], ", ".join(r["to"] + r["cc"])[:28], r["subject"][:40]))


# --- 명령 -------------------------------------------------------------------
def build_parser():
    ap = argparse.ArgumentParser(prog="board-admin", description="board-mail 게시판·토큰·통계 관리")
    ap.add_argument("--db", default=None, help="로컬 DB 경로")
    ap.add_argument("--url", default=os.environ.get("BOARD_MAIL_ADMIN_URL"),
                    help="서버 주소(주면 /v0/admin API 사용)")
    ap.add_argument("--token-file", default=None, help="관리자 토큰 파일(없으면 $BOARD_MAIL_TOKEN)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="DB 스키마 만들기")
    sub.add_parser("migrate", help="스키마 판 확인·올리기")

    b = sub.add_parser("board", help="게시판").add_subparsers(dest="sub", required=True)
    p = b.add_parser("list")
    p.add_argument("--deleted", action="store_true")
    p.add_argument("--json", action="store_true")
    p = b.add_parser("create")
    p.add_argument("address")
    p.add_argument("--label", default="")
    p.add_argument("--token", action="store_true", help="토큰도 하나 발급")
    p.add_argument("--from-now", action="store_true", help="지금 이후 방송만 보이게(새 자리)")
    p.add_argument("--backfill", action="store_true", help="옛 방송이 다시 다 보이게")
    p.add_argument("--json", action="store_true")
    p = b.add_parser("show")
    p.add_argument("address")
    p = b.add_parser("delete")
    p.add_argument("address")

    t = sub.add_parser("token", help="토큰").add_subparsers(dest="sub", required=True)
    for parent in (t, sub):                  # `token issue` 와 옛 꼴 `issue` 둘 다
        p = parent.add_parser("issue", help="토큰 발급")
        p.add_argument("address", nargs="?", help="게시판 주소 (예: role:coordinator)")
        p.add_argument("--admin", action="store_true", help="관리자 토큰(모든 게시판)")
        p.add_argument("--label", default="", help="메모(기기 이름 등)")
        p.add_argument("--json", action="store_true", help="JSON 으로 출력")
        p = parent.add_parser("list", help="토큰 목록")
        p.add_argument("--json", action="store_true")
        p.add_argument("--address", default=None)
        p.add_argument("--active", action="store_true", help="유효한 것만")
        p = parent.add_parser("revoke", help="토큰 폐기")
        p.add_argument("id", type=int)
        p = parent.add_parser("import", help='토큰 JSON 등록 {"admin": "...", "boards": {"주소": "..."}}')
        p.add_argument("file")

    p = sub.add_parser("stats", help="통계")
    p.add_argument("--json", action="store_true")
    p.add_argument("--recent", type=int, default=20)
    return ap


def main(argv=None):
    ap = build_parser()
    a = ap.parse_args(argv)
    if a.url:
        token = (pathlib.Path(a.token_file).read_text().strip() if a.token_file
                 else os.environ.get("BOARD_MAIL_TOKEN", ""))
        if not token:
            print("오류: --url 에는 관리자 토큰이 필요하다(--token-file 또는 $BOARD_MAIL_TOKEN)",
                  file=sys.stderr)
            return 2
        be = Http(a.url, token)
    else:
        try:
            be = Local(a.db)
        except StoreError as e:
            print("오류: %s" % e.message, file=sys.stderr)
            return 2
    try:
        return run(a, be, ap)
    except StoreError as e:
        print("오류: %s" % e.message, file=sys.stderr)
        return 2
    except (urllib.error.URLError, OSError) as e:
        print("서버 불통: %s" % e, file=sys.stderr)
        return 3
    finally:
        be.close()


def run(a, be, ap):
    cmd, sub = a.cmd, getattr(a, "sub", None)
    if cmd in ("issue", "list", "revoke", "import"):      # 옛 꼴
        cmd, sub = "token", cmd
    if cmd in ("init", "migrate"):
        if not isinstance(be, Local):
            print("오류: %s 은 서버 기기에서(--db) 한다" % cmd, file=sys.stderr)
            return 2
        st = be.st
        print("DB 준비됨: %s · 스키마 v%d" % (st.path, st.schema_version()))
        if st.migration_backup:
            print("스키마를 올렸다 — 이전 DB 사본: %s" % st.migration_backup)
        return 0
    if cmd == "board":
        if sub == "list":
            rows = be.boards(a.deleted)
            if a.json:
                print(json.dumps(rows, ensure_ascii=False, indent=1))
            else:
                print_boards(rows)
            return 0
        if sub == "create":
            r = be.board_create(a.address, a.label, a.backfill, a.token, a.from_now)
            if a.json:
                print(json.dumps(r, ensure_ascii=False))
                return 0
            print("%s %s" % ("만듦" if r["created"] else "이미 있음", r["address"]), file=sys.stderr)
            if r.get("token"):
                print("# 토큰 #%d — 지금 한 번만 보인다" % r["token"]["id"], file=sys.stderr)
                print(r["token"]["token"])
            return 0
        if sub == "show":
            print(json.dumps(be.board_show(a.address), ensure_ascii=False, indent=1))
            return 0
        if sub == "delete":
            r = be.board_delete(a.address)
            print("%s %s · 토큰 %d개 폐기 (편지는 남김)"
                  % ("지움" if r["deleted"] else "이미 지워짐", a.address, r["tokens_revoked"]))
            return 0
    if cmd == "token":
        if sub == "issue":
            if a.admin == bool(a.address):
                ap.error("게시판 주소 하나 또는 --admin 중 하나만 준다")
            t = be.token_issue(a.address, a.admin, a.label)
            if a.json:
                print(json.dumps(t, ensure_ascii=False))
            else:
                who = "관리자(모든 게시판)" if t["admin"] else t["address"]
                print("# 토큰 #%d — %s %s" % (t["id"], who, a.label), file=sys.stderr)
                print("# 지금 한 번만 보인다. 기기 설정(환경변수·키체인)에만 넣어라.", file=sys.stderr)
                print(t["token"])
            return 0
        if sub == "list":
            rows = be.tokens()
            if a.address:
                rows = [r for r in rows if r["address"] == a.address]
            if a.active:
                rows = [r for r in rows if not r["revoked_at"]]
            if a.json:
                print(json.dumps(rows, ensure_ascii=False, indent=1))
            else:
                for r in rows:
                    state = "폐기 " + r["revoked_at"] if r["revoked_at"] else "유효"
                    who = "관리자" if r["admin"] else r["address"]
                    print("%4d  %-28s %-12s %s  %s" % (r["id"], who, r["label"],
                                                       r["created_at"], state))
            return 0
        if sub == "revoke":
            ok = be.token_revoke(a.id)
            print("폐기함" if ok else "없거나 이미 폐기됨")
            return 0 if ok else 1
        if sub == "import":
            print("새로 등록 %d 개" % be.token_import(a.file))
            return 0
    if cmd == "stats":
        s = be.stats(a.recent)
        if a.json:
            print(json.dumps(s, ensure_ascii=False, indent=1))
        else:
            print_stats(s)
        return 0
    ap.error("모르는 명령")


if __name__ == "__main__":
    sys.exit(main())
