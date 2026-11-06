#!/usr/bin/env python3
"""API v0 **목(mock) 서버** — e2e 하네스 자기시험용. 제품이 아니다.

세션 A(wp1-server)가 서버를 만드는 동안 하네스가 맞게 재는지 먼저 확인하려고 둔다.
API.md v0 를 문자 그대로 구현하고, 모호한 곳은 아래처럼 정했다(실서버와 다르면 결과표에 드러난다).
  - 커서 = 정수 seq(문자열). since 보다 큰 것만. 쪽 크기 기본 100, `limit` 로 조정.
  - 읽음(ack)은 **수신 게시판별**. state=unread 는 그 게시판이 ack 안 한 것.
  - 방송 `to:[all]` 은 모든 게시판에 보인다(보낸 게시판 제외).
  - POST 는 from 게시판 토큰이나 관리자 토큰만. 같은 id 재전송 → 200 + duplicate:true.

일부러 고장 내기(하네스가 정말 잡는지 보는 용도) — `--fault` 쉼표 구분:
  nonidem   같은 id 재전송을 새 id 의 편지로 또 저장(멱등 깨짐 → 내용 중복)
  pagedup   다음 쪽 커서를 한 칸 덜 줘서 쪽 경계 편지가 두 번 나옴(→ 중복)
  nomask    마스킹 안 함(→ 비밀 노출)
  volatile  DB 를 메모리에 둠(→ 재시작 후 유실)

쓰는 법: python3 tests/e2e/mock_server.py --port 8787 --db /tmp/x.db --tokens tokens.json
tokens.json: {"admin": "<관리자 토큰>", "boards": {"proj:x": "<토큰>", ...}}
"""
import argparse
import datetime
import json
import random
import re
import sqlite3
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KST = datetime.timezone(datetime.timedelta(hours=9))
SECRET = re.compile(r"(sk-ant-[A-Za-z0-9_\-]{8,}|ghp_[A-Za-z0-9]{20,}|xox[bp]-[A-Za-z0-9\-]{10,}"
                    r"|AKIA[0-9A-Z]{16}|(?i:bearer)\s+[A-Za-z0-9._\-]{20,})")


def mask(s):
    return SECRET.subn("[MASKED]", s or "")


class DB:
    def __init__(self, path):
        self.c = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.c.execute("PRAGMA journal_mode=WAL")
        self.c.execute("PRAGMA synchronous=FULL")
        self.c.executescript("""
        CREATE TABLE IF NOT EXISTS letters(seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE,
            frm TEXT, to_json TEXT, cc_json TEXT, subject TEXT, body_md TEXT, impact TEXT,
            for_program TEXT, created_at TEXT, masked_count INTEGER);
        CREATE TABLE IF NOT EXISTS rcpt(seq INTEGER, board TEXT, PRIMARY KEY(board, seq));
        CREATE TABLE IF NOT EXISTS reads(id TEXT, board TEXT, at TEXT, PRIMARY KEY(id, board));
        """)
        self.lock = threading.Lock()


def row(r):
    return {"id": r[1], "from": r[2], "to": json.loads(r[3]), "cc": json.loads(r[4]),
            "subject": r[5], "body_md": r[6], "impact": r[7], "for_program": r[8],
            "created_at": r[9], "masked_count": r[10], "cursor": str(r[0])}


def to_md(d):
    lst = lambda v: "[" + ", ".join(v) + "]"
    return (f"---\ntype: handoff\nid: {d['id']}\nfrom: {d['from']}\nto: {lst(d['to'])}\n"
            f"cc: {lst(d['cc'])}\nfor_program: {d['for_program']}\ncreated: {d['id'][:6]}\n"
            f"status: open\nimpact: {d['impact']}\n---\n\n# {d['subject']}\n\n{d['body_md']}\n")


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    db: DB = None
    tokens = {}
    admin = None
    faults = set()

    def log_message(self, *a):
        pass

    def send(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def who(self):
        a = self.headers.get("Authorization", "")
        t = a[7:] if a.startswith("Bearer ") else None
        if t and t == self.admin:
            return "*"
        return self.tokens.get(t)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(u.query))
        p = u.path
        if p == "/v0/health":
            return self.send(200, {"ok": True})
        me = self.who()
        if not me:
            return self.send(401, {"error": "unauthorized"})
        limit = min(int(q.get("limit", 100)), 1000)
        since = int(q.get("since") or 0)
        m = re.fullmatch(r"/v0/boards/([^/]+)/letters", p)
        if m:
            board = urllib.parse.unquote(m.group(1)).replace("__", ":")
            if me != "*" and me != board:
                return self.send(403, {"error": "forbidden"})
            sql = ("SELECT l.* FROM letters l JOIN rcpt r ON r.seq=l.seq WHERE r.board=? AND l.seq>?")
            args = [board, since]
            if q.get("state") == "unread":
                sql += " AND NOT EXISTS(SELECT 1 FROM reads x WHERE x.id=l.id AND x.board=?)"
                args.append(board)
            with self.db.lock:
                rs = self.db.c.execute(sql + " ORDER BY l.seq LIMIT ?", args + [limit]).fetchall()
            ls = [row(r) for r in rs]
            nxt = ls[-1]["cursor"] if ls else str(since)
            if "pagedup" in self.faults and len(ls) > 1:
                nxt = ls[-2]["cursor"]
            return self.send(200, {"letters": ls, "next_cursor": nxt})
        if p == "/v0/export":
            if me != "*":
                return self.send(403, {"error": "admin only"})
            with self.db.lock:
                rs = self.db.c.execute("SELECT * FROM letters WHERE seq>? ORDER BY seq LIMIT ?",
                                       (since, limit)).fetchall()
            ls = [dict(row(r), markdown=to_md(row(r))) for r in rs]
            return self.send(200, {"letters": ls, "next_cursor": ls[-1]["cursor"] if ls else str(since)})
        m = re.fullmatch(r"/v0/letters/([^/]+)", p)
        if m:
            lid = urllib.parse.unquote(m.group(1))
            with self.db.lock:
                r = self.db.c.execute("SELECT * FROM letters WHERE id=?", (lid,)).fetchone()
            if not r:
                return self.send(404, {"error": "not found"})
            d = row(r)
            if me != "*" and me not in (d["from"], *d["to"], *d["cc"]) and "all" not in d["to"]:
                return self.send(403, {"error": "forbidden"})
            return self.send(200, d)
        self.send(404, {"error": "no route"})

    def do_POST(self):
        p = urllib.parse.urlparse(self.path).path
        me = self.who()
        if not me:
            return self.send(401, {"error": "unauthorized"})
        try:
            b = self.body()
        except ValueError:
            return self.send(400, {"error": "bad json"})
        if p == "/v0/letters":
            frm = b.get("from")
            if me != "*" and me != frm:
                return self.send(403, {"error": "from must match token board"})
            to, cc = list(b.get("to") or []), list(b.get("cc") or [])
            if not frm or not to:
                return self.send(400, {"error": "from/to required"})
            now = datetime.datetime.now(KST)
            lid = b.get("id") or f"{now:%y%m%d-%H%M%S}_{frm.replace(':', '__')}_{random.randint(0, 999999):06d}"
            subj, n1 = mask(b.get("subject", ""))
            body, n2 = mask(b.get("body_md", ""))
            if "nomask" in self.faults:
                subj, body, n1, n2 = b.get("subject", ""), b.get("body_md", ""), 0, 0
            with self.db.lock:
                r = self.db.c.execute("SELECT created_at, frm FROM letters WHERE id=?", (lid,)).fetchone()
                if r and r[1] != frm and "nonidem" not in self.faults:
                    return self.send(409, {"error": "id_conflict"})
                if r and "nonidem" in self.faults:
                    lid = lid + f"~{random.randint(0, 999999)}"     # 고장: 재전송을 새 편지로
                elif r:
                    return self.send(200, {"id": lid, "created_at": r[0], "duplicate": True})
                self.db.c.execute("BEGIN IMMEDIATE")
                cur = self.db.c.execute(
                    "INSERT INTO letters(id,frm,to_json,cc_json,subject,body_md,impact,for_program,created_at,masked_count)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (lid, frm, json.dumps(to), json.dumps(cc), subj, body, b.get("impact", ""),
                     b.get("for_program", ""), now.isoformat(), n1 + n2))
                seq = cur.lastrowid
                boards = set(to) | set(cc)
                if "all" in boards:
                    boards.discard("all")
                    boards |= set(self.tokens.values())
                for x in [b for b in boards if ":" not in b]:      # API v1: 접두어 없는 이름 = 그 이름의 모든 게시판
                    boards.discard(x)
                    boards |= {t for t in self.tokens.values() if t.split(":", 1)[-1] == x}
                boards.discard(frm)
                self.db.c.executemany("INSERT OR IGNORE INTO rcpt VALUES(?,?)", [(seq, x) for x in boards])
                self.db.c.execute("COMMIT")
            return self.send(201, {"id": lid, "created_at": now.isoformat(), "masked_count": n1 + n2})
        m = re.fullmatch(r"/v0/letters/([^/]+)/ack", p)
        if m:
            lid = urllib.parse.unquote(m.group(1))
            with self.db.lock:
                r = self.db.c.execute("SELECT seq FROM letters WHERE id=?", (lid,)).fetchone()
                if not r:
                    return self.send(404, {"error": "not found"})
                if me != "*" and not self.db.c.execute("SELECT 1 FROM rcpt WHERE seq=? AND board=?", (r[0], me)).fetchone():
                    return self.send(403, {"error": "forbidden"})       # API v1: 수신 게시판만 ack
                self.db.c.execute("INSERT OR IGNORE INTO reads VALUES(?,?,?)",
                                  (lid, me, datetime.datetime.now(KST).isoformat()))
            return self.send(200, {"id": lid, "acked": True})
        self.send(404, {"error": "no route"})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--db", required=True)
    ap.add_argument("--tokens", required=True)
    ap.add_argument("--fault", default="")
    a = ap.parse_args()
    H.faults = set(x for x in a.fault.split(",") if x)
    if "volatile" in H.faults:
        a.db = ":memory:"
    t = json.load(open(a.tokens, encoding="utf-8"))
    H.db = DB(a.db)
    H.admin = t["admin"]
    H.tokens = {tok: addr for addr, tok in t["boards"].items()}
    s = ThreadingHTTPServer((a.host, a.port), H)
    s.daemon_threads = True
    s.request_queue_size = 256
    s.serve_forever()


if __name__ == "__main__":
    main()
