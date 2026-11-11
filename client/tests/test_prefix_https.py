# -*- coding: utf-8 -*-
"""공개 게이트웨이(경로 접두 /board)·https 로 쓸 때의 클라이언트 동작 (dev3 적용 지시 261111)."""
import http.server
import os
import socketserver
import sys
import threading
import unittest
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import board_common as bc  # noqa: E402
import board_inbox  # noqa: E402
import board_send  # noqa: E402
import board_watch  # noqa: E402
from fake_server import FakeServer  # noqa: E402
from test_client import ME, OTHER, TOK, Base, call  # noqa: E402


class Gateway(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """/board 접두를 떼어 뒤 서버로 넘기는 최소 게이트웨이 — 접두가 없는 경로는 HTML(다른 앱) 로 답한다."""
    daemon_threads = True
    allow_reuse_address = True


def make_gateway(backend, prefix="/board"):
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _do(self):
            if not self.path.startswith(prefix + "/"):
                body = b"<!doctype html><html><body>KBO</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            n = int(self.headers.get("Content-Length") or 0)
            data = self.rfile.read(n) if n else None
            req = urllib.request.Request(backend + self.path[len(prefix):], data=data, method=self.command)
            for k in ("Authorization", "Content-Type", "Accept"):
                if self.headers.get(k):
                    req.add_header(k, self.headers[k])
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with opener.open(req, timeout=60) as r:
                    code, out = r.status, r.read()
            except urllib.error.HTTPError as e:
                code, out = e.code, e.read()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
        do_GET = do_POST = _do

    g = Gateway(("127.0.0.1", 0), H)
    threading.Thread(target=g.serve_forever, daemon=True).start()
    return g


class PrefixTest(Base):
    def setUp(self):
        super().setUp()
        self.srv = FakeServer(TOK)
        self.srv.__enter__()
        self.gw = make_gateway(self.srv.url)
        self.base = f"http://127.0.0.1:{self.gw.server_address[1]}"
        os.environ["BOARD_TOKEN"] = "tok-meta"

    def tearDown(self):
        self.gw.shutdown()
        self.srv.__exit__(None, None, None)
        super().tearDown()

    def test_trailing_slash_and_prefix_are_kept(self):
        self.assertEqual(bc.server_url(self.base + "/board/"), self.base + "/board")
        os.makedirs(bc.config_dir())
        with open(os.path.join(bc.config_dir(), "server"), "w") as fh:
            fh.write(self.base + "/board/\n")                       # 파일 끝 줄바꿈·끝 슬래시
        self.assertEqual(bc.server_url(), self.base + "/board")
        self.assertEqual(bc.Client().health().get("api"), "v0")

    def test_send_inbox_watch_through_prefix(self):
        url = self.base + "/board/"
        p = self.write("l.md", "---\nfrom: role:coordinator\nto: role:lead\nsubject: 접두 시험\n---\n\n본문\n")
        self.assertEqual(call(board_send.main, [p, "--server", url, "--no-ring"])[0], 0)
        os.environ["BOARD_TOKEN"] = "tok-infra"
        code, out, _ = call(board_inbox.main, [OTHER, "--server", url])
        self.assertIn("l.md", out)
        code, out, _ = call(board_watch.main, [OTHER, "--server", url, "--once"])
        self.assertIn("접두 시험", out)

    def test_short_poll_option_works_through_gateway(self):
        url = self.base + "/board"
        self.srv.store.add(**{"from": OTHER, "to": [ME], "subject": "짧은 폴링", "impact": "low"})
        code, out, _ = call(board_watch.main, [ME, "--server", url, "--wait", "0", "--interval", "1"])
        self.assertEqual(code, 0)
        self.assertIn("짧은 폴링", out)

    def test_wrong_prefix_gives_clear_hint_not_crash(self):
        c = bc.Client(self.base, "tok-meta")                         # 접두 /board 를 빼먹음 → 게이트웨이가 HTML
        with self.assertRaises(bc.Unreachable) as cm:
            c.health()
        self.assertIn("/board", str(cm.exception))


class ProxyPolicyTest(unittest.TestCase):
    def proxies(self, url, flag=None, env=None):
        env = env or {"https_proxy": "http://corp:3128", "http_proxy": "http://corp:3128"}
        saved = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            op = bc._opener(url) if flag is None else (os.environ.update(BOARD_USE_PROXY=flag) or bc._opener(url))
            ph = next((h for h in op.handlers if isinstance(h, urllib.request.ProxyHandler)), None)
            return dict(ph.proxies) if ph else {}          # 빈 ProxyHandler 는 opener 에 안 붙는다 = 프록시 없음
        finally:
            os.environ.pop("BOARD_USE_PROXY", None)
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_http_internal_ignores_proxy_env_by_default(self):
        self.assertEqual(self.proxies("http://203.0.113.7:8787"), {})

    def test_https_follows_proxy_env_by_default(self):
        self.assertIn("https", self.proxies("https://board.example.invalid/board"))

    def test_flags_override(self):
        self.assertIn("http", self.proxies("http://203.0.113.7:8787", flag="1"))
        self.assertEqual(self.proxies("https://board.example.invalid/board", flag="0"), {})


if __name__ == "__main__":
    unittest.main()
