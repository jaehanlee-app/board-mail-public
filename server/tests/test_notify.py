"""ntfy 푸시 훅 — 기본 꺼짐, 고르기, 실패해도 편지는 저장, 묶음."""
import json
import pathlib
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from server import app, notify
from server.tests.helpers import LiveServer


class FakeNtfy:
    def __init__(self, status=200, delay=0):
        got = self.got = []
        outer = self
        self.status = status
        self.delay = delay

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8"))
                time.sleep(outer.delay)
                got.append({"path": self.path, "auth": self.headers.get("Authorization"),
                            "body": body})
                self.send_response(outer.status)
                self.send_header("Content-Length", "0")
                self.end_headers()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def cfg(url, **kw):
    c = {"server": url, "topic": "bm-test-topic", "boards": ["user"]}
    c.update(kw)
    return c


class NotifyTest(unittest.TestCase):
    def setUp(self):
        self.ntfy = FakeNtfy()
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.ntfy.close()
        self.tmp.cleanup()

    def make(self, **kw):
        p = pathlib.Path(self.tmp.name) / "ntfy.json"
        p.write_text(json.dumps(cfg(self.ntfy.url, **kw)), encoding="utf-8")
        return notify.NtfyNotifier(notify.load_config(str(p)))

    def info(self, **kw):
        d = {"id": "261105-130000_role__coordinator_000001", "from": "role:coordinator", "to": ["user"],
             "cc": [], "subject": "폰으로 보는 편지", "impact": "high"}
        d.update(kw)
        return d

    def test_default_off(self):
        s = LiveServer()
        try:
            self.assertIsNone(s.srv.push)
            self.assertEqual(s.store.listeners, [])
            st, h = s.req("GET", "/v0/health")
            self.assertEqual(h["push"], {"enabled": False})
        finally:
            s.close()

    def test_sends_json_with_korean_and_click(self):
        n = self.make(token="tk_for_ntfy_only", click="http://dev1:8787/web/")
        n(self.info())
        n.flush()
        n.stop()
        self.assertEqual(len(self.ntfy.got), 1)
        g = self.ntfy.got[0]
        self.assertEqual(g["path"], "/")
        self.assertEqual(g["auth"], "Bearer tk_for_ntfy_only")
        b = g["body"]
        self.assertEqual(b["topic"], "bm-test-topic")
        self.assertEqual(b["title"], "[high] 폰으로 보는 편지")
        self.assertEqual(b["message"], "role:coordinator → user")
        self.assertEqual(b["priority"], 4)
        self.assertEqual(b["tags"], ["envelope", "warning"])
        self.assertEqual(b["click"],
                         "http://dev1:8787/web/#/l/261105-130000_role__coordinator_000001")
        self.assertNotIn("body_md", json.dumps(b))

    def test_filters(self):
        n = self.make(boards=["user", "role:coordinator"], min_impact="medium")
        n(self.info(to=["role:other"]))                       # 남 앞
        n(self.info(impact="low"))                            # 중요도 미달
        n(self.info(to=["all"]))                              # 방송 — boards 에 all 없음
        n(self.info(to=["role:x"], cc=["role:coordinator"]))          # cc 로 받음 → 보냄
        n(self.info(to=["meta"]))                              # 접두어 없는 이름 → 보냄
        n.flush()
        n.stop()
        self.assertEqual(len(self.ntfy.got), 2)
        n2 = self.make(boards=["*"])
        n2(self.info(to=["role:anything"], impact=""))
        n2.flush()
        n2.stop()
        self.assertEqual(len(self.ntfy.got), 3)

    def test_minimal_detail_hides_subject_and_sender(self):
        n = self.make(detail="minimal")
        n(self.info())
        n.flush()
        n.stop()
        b = self.ntfy.got[0]["body"]
        self.assertNotIn("폰으로", json.dumps(b, ensure_ascii=False))
        self.assertNotIn("role:coordinator", json.dumps(b, ensure_ascii=False))

    def test_rate_limit_summarises(self):
        n = self.make(max_per_minute=2)
        for i in range(6):
            n(self.info(id="x-%d" % i, subject="s%d" % i))
        n.flush()
        n.stop()
        self.assertEqual(len(self.ntfy.got), 2)
        self.assertEqual(n.suppressed, 4)

    def test_failure_does_not_block_or_break_posting(self):
        self.ntfy.status = 500
        self.ntfy.delay = 0.3
        p = pathlib.Path(self.tmp.name) / "ntfy.json"
        p.write_text(json.dumps(cfg(self.ntfy.url)), encoding="utf-8")
        srv = app.make_server("127.0.0.1", 0, str(pathlib.Path(self.tmp.name) / "d.sqlite3"),
                              quiet=True, ntfy_config=str(p))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            st = srv.store
            st_admin = st.issue_token(admin=True)["token"]
            meta = st.issue_token("role:coordinator")["token"]
            import urllib.request
            t0 = time.monotonic()
            for i in range(3):
                r = urllib.request.Request(
                    "http://127.0.0.1:%d/v0/letters" % srv.server_address[1], method="POST",
                    data=json.dumps({"to": ["user"], "subject": "s%d" % i}).encode(),
                    headers={"Authorization": "Bearer " + meta})
                with urllib.request.urlopen(r, timeout=5) as resp:
                    self.assertEqual(resp.status, 201)
            self.assertLess(time.monotonic() - t0, 0.5)        # ntfy 가 느려도 올리기는 빠르다
            srv.push.flush(15)
            self.assertEqual(srv.push.failed, 3)
            self.assertEqual(len(self.ntfy.got), 9)            # 3통 × 3번 시도
            r = urllib.request.Request("http://127.0.0.1:%d/v0/health" % srv.server_address[1])
            with urllib.request.urlopen(r) as resp:
                h = json.loads(resp.read())
            self.assertEqual((h["letters"], h["push"]["failed"]), (3, 3))
            self.assertNotIn("bm-test-topic", json.dumps(h))   # health 에 주제 이름이 안 샌다
        finally:
            srv.push.stop()
            srv.shutdown()
            srv.server_close()
            srv.store.close()

    def test_duplicate_does_not_notify_twice(self):
        n = self.make()
        s = LiveServer()
        try:
            s.store.listeners.append(n)
            tok = s.store.issue_token("role:coordinator")["token"]
            body = {"id": "dup-1", "to": ["user"], "subject": "한 번만"}
            s.req("POST", "/v0/letters", tok, body)
            s.req("POST", "/v0/letters", tok, body)
            n.flush()
            self.assertEqual(len(self.ntfy.got), 1)
        finally:
            n.stop()
            s.close()

    def test_url_form_config(self):
        p = pathlib.Path(self.tmp.name) / "u.json"
        p.write_text(json.dumps({"url": self.ntfy.url + "/my-topic"}), encoding="utf-8")
        c = notify.load_config(str(p))
        self.assertEqual((c["server"], c["topic"]), (self.ntfy.url, "my-topic"))

    def test_bad_config(self):
        p = pathlib.Path(self.tmp.name) / "bad.json"
        for bad in ({"topic": ""}, {"topic": "a/b"}, {"topic": "t", "detail": "all"},
                    {"topic": "t", "server": "ftp://x"}, {"topic": "t", "min_impact": "urgent"}):
            p.write_text(json.dumps(bad), encoding="utf-8")
            with self.assertRaises(notify.ConfigError, msg=bad):
                notify.load_config(str(p))


if __name__ == "__main__":
    unittest.main()
