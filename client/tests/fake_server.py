# -*- coding: utf-8 -*-
"""API.md v0 을 흉내 내는 가짜 서버 (시험 전용, 메모리 저장).

커서 = 편지 순번(문자열). 토큰 하나 = 게시판 하나, ADMIN 은 전부.
"""
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ADMIN = "admin-token"


class Store:
    def __init__(self, tokens):
        self.tokens = dict(tokens)          # token → 주소
        self.letters = []                   # dict, "seq" 포함
        self.acked = set()
        self.requests = []                  # (method, path, auth)
        self.lock = threading.Lock()
        self.fail_next = 0                  # >0 이면 그만큼 500

    def add(self, **kw):
        with self.lock:
            if kw.get("id") and any(l["id"] == kw["id"] for l in self.letters):
                return None
            seq = len(self.letters) + 1
            l = {"id": kw.get("id") or f"261105-120000_{kw.get('from', 'x')}_{seq:06d}",
                 "from": kw.get("from", "role:x"), "to": kw.get("to", []), "cc": kw.get("cc", []),
                 "subject": kw.get("subject", ""), "body_md": kw.get("body_md", ""),
                 "impact": kw.get("impact", ""), "for_program": kw.get("for_program", ""),
                 "created_at": "2026-11-05T12:00:00+09:00", "seq": seq}
            self.letters.append(l)
            return l


def for_me(l, addr):
    return addr in l["to"] or addr in l["cc"] or "all" in l["to"]


def make_handler(store):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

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
            if store.fail_next > 0:
                store.fail_next -= 1
                return self._send(500, {"error": "boom"})
            if parts == ["v0", "health"]:
                return self._send(200, {"ok": True})
            who = self._who()
            if not who:
                return self._send(401, {"error": "unauthorized"})
            body = {}
            if method == "POST":
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
            if method == "POST" and parts == ["v0", "letters"]:
                if who != "*" and body.get("from") != who:
                    return self._send(403, {"error": "from mismatch"})
                l = store.add(**body)
                if l is None:
                    old = next(x for x in store.letters if x["id"] == body["id"])
                    return self._send(200, {"id": old["id"], "created_at": old["created_at"], "duplicate": True})
                return self._send(201, {"id": l["id"], "created_at": l["created_at"]})
            if method == "GET" and len(parts) == 4 and parts[:2] == ["v0", "boards"] and parts[3] == "letters":
                addr = parts[2].replace("__", ":")
                if who not in ("*", addr):
                    return self._send(403, {"error": "other board"})
                since = int(q.get("since") or 0)
                with store.lock:
                    rows = [l for l in store.letters if l["seq"] > since and for_me(l, addr)]
                    if q.get("state") == "unread":
                        rows = [l for l in rows if l["id"] not in store.acked]
                    rows = rows[:2]                       # 쪽 나눔 시험용으로 작게
                nxt = str(rows[-1]["seq"]) if rows else str(since)
                return self._send(200, {"letters": [{k: v for k, v in l.items() if k != "seq"} for l in rows],
                                        "next_cursor": nxt})
            if len(parts) >= 3 and parts[:2] == ["v0", "letters"]:
                l = next((x for x in store.letters if x["id"] == parts[2]), None)
                if not l:
                    return self._send(404, {"error": "no such letter"})
                if method == "GET" and len(parts) == 3:
                    return self._send(200, {k: v for k, v in l.items() if k != "seq"})
                if method == "POST" and len(parts) == 4 and parts[3] == "ack":
                    store.acked.add(l["id"])
                    return self._send(200, {"id": l["id"], "acked": True})
            return self._send(404, {"error": "not found"})

        def do_GET(self):
            self._route("GET")

        def do_POST(self):
            self._route("POST")

    return H


class FakeServer:
    def __init__(self, tokens):
        self.store = Store(tokens)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.store))
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.httpd.shutdown()
        self.httpd.server_close()
