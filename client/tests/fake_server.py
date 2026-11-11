# -*- coding: utf-8 -*-
"""API.md v0(상세 포함)을 흉내 내는 가짜 서버 (시험 전용, 메모리 저장).

실제 서버(server/, 세션 A)와 같은 점: 커서=seq 문자열, has_more·limit, wait(정수 초, 최대 30),
why(to/cc/all), 내가 보낸 방송은 내 게시판에 안 뜸, 게시판별 ack, 같은 id 재전송 200+duplicate,
다른 from 의 같은 id 409, 남의 게시판 403, 수신자 아닌 ack 403.
시험용 손잡이: page_max(쪽 크기 상한) · delay(응답 지연 초) · fail_next(500 몇 번) · tokens(폐기 시험).
재시작 시험: 같은 Store 로 FakeServer(port=…) 를 다시 띄운다.
"""
import datetime
import json
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ADMIN = "admin-token"
MAX_WAIT = 30
KST = datetime.timezone(datetime.timedelta(hours=9))


def now_kst():
    return datetime.datetime.now(KST).isoformat(timespec="milliseconds")


class Store:
    def __init__(self, tokens):
        self.tokens = dict(tokens)          # token → 주소
        self.letters = []                   # dict, "seq" 포함
        self.acked = {}                     # (id, board) → 시각
        self.requests = []                  # (method, path, auth)
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.fail_next = 0                  # >0 이면 그만큼 500
        self.delay = 0.0                    # 응답 전 쉬는 초
        self.page_max = 100
        self.no_v1 = False
        self.health_cursor = True
        self.cursor_check = False           # True 면 since 가 서버보다 앞일 때 409 cursor_ahead (통합 F 서버)                  # True 면 상태·일괄 ack 끝점이 없는 옛 서버
        self.waiting = None                 # {주소: {"waiting": n, "last_wait_at": ISO}} — None 이면 /v0/admin/waiting 없음(옛 서버)
        self.reject_wait = False            # True 면 wait 파라미터에 400 (옛 서버 흉내)

    def add(self, **kw):
        with self.cond:
            if kw.get("id"):
                old = next((l for l in self.letters if l["id"] == kw["id"]), None)
                if old:
                    return old, False
            seq = len(self.letters) + 1
            frm = kw.get("from", "role:x")
            to = kw.get("to", [])
            l = {"id": kw.get("id") or f"261105-120000_{frm.replace(':', '__')}_{seq:06d}",
                 "seq": seq, "cursor": str(seq), "from": frm,
                 "to": [to] if isinstance(to, str) else to, "cc": kw.get("cc", []),
                 "subject": kw.get("subject", ""), "body_md": kw.get("body_md", ""),
                 "impact": kw.get("impact", ""), "for_program": kw.get("for_program", ""),
                 "meta": kw.get("meta", {}), "masked_count": 0,
                 "status": (kw.get("meta") or {}).get("status") or "open", "status_at": None, "status_by": None,
                 "created_at": kw.get("created_at") or now_kst()}
            self.letters.append(l)
            self.cond.notify_all()
            return l, True

    def why(self, l, board):
        stem = board.split(":", 1)[-1]
        w = []
        if board in l["to"] or stem in l["to"]:
            w.append("to")
        if "all" in l["to"] and l["from"] != board:
            w.append("all")
        if board in l["cc"] or stem in l["cc"]:
            w.append("cc")
        return w

    def board_rows(self, board, since, unread, limit):
        rows = []
        for l in self.letters:
            if l["seq"] <= since:
                continue
            w = self.why(l, board)
            if not w or (unread and (l["id"], board) in self.acked):
                continue
            rows.append(dict(l, why=w, acked_at=self.acked.get((l["id"], board))))
            if len(rows) >= limit:
                break
        return rows


def make_handler(store):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            except OSError:
                pass                                      # 클라이언트가 먼저 끊음(시간 초과 시험)

        def _err(self, code, err):
            return self._send(code, {"error": err, "message": err})

        def _who(self):
            auth = self.headers.get("Authorization", "")
            tok = auth[7:] if auth.startswith("Bearer ") else ""
            if tok == ADMIN:
                return "*"
            return store.tokens.get(tok)

        def _route(self, method):
            u = urllib.parse.urlparse(self.path)
            q = dict(urllib.parse.parse_qsl(u.query))
            parts = [urllib.parse.unquote(p) for p in u.path.strip("/").split("/")]
            store.requests.append((method, self.path, self.headers.get("Authorization", "")))
            if store.delay:
                time.sleep(store.delay)
            if store.fail_next > 0:
                store.fail_next -= 1
                return self._err(500, "boom")
            if parts == ["v0", "health"]:
                h = {"ok": True, "api": "v0"}
                if store.health_cursor:
                    h["cursor"] = str(len(store.letters))
                return self._send(200, h)
            who = self._who()
            if not who:
                return self._err(401, "unauthorized")
            body = {}
            if method == "POST":
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
            if method == "GET" and parts == ["v0", "admin", "waiting"] and store.waiting is not None:
                if who != "*":
                    return self._err(403, "forbidden")
                return self._send(200, {"now": q.get("now") or now_kst(), "boards": store.waiting})
            if method == "POST" and parts == ["v0", "letters"]:
                if who != "*" and body.get("from") != who:
                    return self._err(403, "forbidden")
                if len((body.get("body_md") or "").encode("utf-8")) > 1024 * 1024:
                    return self._err(413, "too_large")
                with store.lock:
                    old = next((x for x in store.letters if x["id"] == body.get("id")), None)
                if old and old["from"] != body.get("from"):
                    return self._err(409, "id_conflict")
                l, created = store.add(**body)
                return self._send(201 if created else 200,
                                  {"id": l["id"], "created_at": l["created_at"], "masked_count": 0,
                                   "duplicate": not created, "cursor": l["cursor"]})
            if method == "GET" and len(parts) == 4 and parts[:2] == ["v0", "boards"] and parts[3] == "letters":
                board = parts[2].replace("__", ":", 1)
                if who not in ("*", board):
                    return self._err(403, "forbidden")
                try:
                    since = int(q.get("since") or 0)
                    limit = min(int(q.get("limit") or 100), 500, store.page_max)
                    wait = min(int(q.get("wait") or 0), MAX_WAIT)
                except ValueError:
                    return self._err(400, "bad_request")
                if store.reject_wait and "wait" in q:
                    return self._err(400, "bad_request")
                if store.cursor_check and since > len(store.letters):
                    return self._err(409, "cursor_ahead")
                unread = q.get("state") == "unread"
                want_status = q.get("status")
                deadline = time.monotonic() + wait
                with store.cond:
                    rows = store.board_rows(board, since, unread, limit)
                    while not rows and time.monotonic() < deadline:
                        store.cond.wait(min(0.2, max(0.0, deadline - time.monotonic())))
                        rows = store.board_rows(board, since, unread, limit)
                if want_status:
                    rows = [r for r in rows if r["status"] == want_status]
                nxt = str(rows[-1]["seq"]) if rows else str(since)
                return self._send(200, {"board": board, "letters": rows, "next_cursor": nxt,
                                        "has_more": len(rows) >= limit})
            if (method == "POST" and len(parts) == 4 and parts[:2] == ["v0", "boards"] and parts[3] == "ack"
                    and not store.no_v1):
                board = parts[2].replace("__", ":", 1)
                if who not in ("*", board):
                    return self._err(403, "forbidden")
                out = {"board": board, "acked": 0, "already": 0, "skipped": [], "not_found": []}
                for lid in body.get("ids", []):
                    l = next((x for x in store.letters if x["id"] == lid), None)
                    if not l:
                        out["not_found"].append(lid)
                    elif not store.why(l, board):
                        out["skipped"].append(lid)
                    elif (lid, board) in store.acked:
                        out["already"] += 1
                    else:
                        store.acked[(lid, board)] = now_kst()
                        out["acked"] += 1
                store.requests.append(("BULKACK", board, len(body.get("ids", []))))
                return self._send(200, out)
            if len(parts) >= 3 and parts[:2] == ["v0", "letters"]:
                l = next((x for x in store.letters if x["id"] == parts[2]), None)
                if not l:
                    return self._err(404, "not_found")
                if method == "GET" and len(parts) == 3:
                    return self._send(200, l)
                if method == "POST" and len(parts) == 4 and parts[3] == "status" and not store.no_v1:
                    me = who if who != "*" else "user"
                    if who != "*" and l["from"] != who and not store.why(l, who):
                        return self._err(403, "forbidden")
                    prev = l["status"]
                    l["status"], l["status_at"], l["status_by"] = body["status"], now_kst(), me
                    return self._send(200, {"id": l["id"], "status": body["status"], "previous": prev,
                                            "changed": prev != body["status"], "status_at": l["status_at"],
                                            "status_by": me})
                if method == "POST" and len(parts) == 4 and parts[3] == "ack":
                    board = who if who != "*" else body.get("board", "user")
                    if who != "*" and not store.why(l, board):
                        return self._err(403, "forbidden")
                    key = (l["id"], board)
                    already = key in store.acked
                    store.acked.setdefault(key, now_kst())
                    return self._send(200, {"id": l["id"], "board": board, "acked": True,
                                            "acked_at": store.acked[key], "already": already})
            return self._err(404, "not_found")

        def do_GET(self):
            self._route("GET")

        def do_POST(self):
            self._route("POST")

    return H


class FakeServer:
    def __init__(self, tokens=None, store=None, port=0):
        self.store = store or Store(tokens or {})
        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(self.store))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *a):
        self.stop()
