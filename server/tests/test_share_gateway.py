"""공유 창구: /s/<토큰> 만 통과, 나머지 404, 제한, 헤더 정리."""
import http.client
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from server import share_gateway as sg
from server.gateway import Limiter

TOK = "A" * 20


class App(BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        App.seen.append(self.path)
        App.hdrs = dict(self.headers)
        if self.path.startswith("/s/" + TOK):
            body = b"<html>page</html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Set-Cookie", "sid=1")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        App.post_body = self.rfile.read(n)
        App.post_hdrs = dict(self.headers)
        App.seen.append("POST " + self.path)
        if self.path == "/s/" + TOK:
            self.send_response(303)
            self.send_header("Location", "/s/" + TOK)
            self.send_header("Content-Length", "0")
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
        self.end_headers()


class ShareTest(unittest.TestCase):
    def setUp(self):
        App.seen = []
        self.app = ThreadingHTTPServer(("127.0.0.1", 0), App)
        threading.Thread(target=self.app.serve_forever, daemon=True).start()
        self.gw = sg.Share(("127.0.0.1", 0), ("127.0.0.1", self.app.server_port), Limiter(rate=1000, conc=8))
        threading.Thread(target=self.gw.serve_forever, daemon=True).start()

    def tearDown(self):
        self.gw.shutdown(); self.gw.server_close(); self.app.shutdown(); self.app.server_close()

    def req(self, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.gw.server_port, timeout=5)
        c.request(method, path, body=body)
        r = c.getresponse()
        data = r.read()
        h = {k.lower(): v for k, v in r.getheaders()}
        c.close()
        return r.status, h, data

    def test_route_unit(self):
        R = sg.route
        self.assertEqual(R("GET", "/s/" + TOK), "/s/" + TOK)
        self.assertEqual(R("POST", "/s/" + TOK), "/s/" + TOK)
        self.assertEqual(R("GET", "/s/%s/a/b.css" % TOK, "v=3"), "/s/%s/a/b.css?v=3" % TOK)
        for m, p, q in [("POST", "/s/%s/x" % TOK, ""), ("POST", "/s/" + TOK, "a=1"), ("PUT", "/s/" + TOK, ""), ("GET", "/s/short", ""), ("GET", "/", ""), ("GET", "/board/v0/health", ""),
                        ("GET", "/s/%s/../x" % TOK, ""), ("GET", "/s/%s//x" % TOK, ""), ("GET", "/s/%s/.git" % TOK, ""),
                        ("GET", "/s/%s/%%2e%%2e/x" % TOK, ""), ("GET", "/s/" + TOK, "a=<b>"), ("GET", "/s/" + "A" * 65, ""),
                        ("GET", "/s/" + TOK + "/" + "a" * 400, "")]:
            self.assertIsNone(R(m, p, q), (m, p, q))

    def test_pass_and_headers(self):
        st, h, d = self.req("GET", "/s/" + TOK)
        self.assertEqual((st, d), (200, b"<html>page</html>"))
        self.assertEqual(h["cache-control"], "no-store")
        self.assertEqual(h["referrer-policy"], "no-referrer")
        self.assertNotIn("set-cookie", h)
        st, h, d = self.req("HEAD", "/s/" + TOK)
        self.assertEqual(st, 200)

    def test_blocked_never_reaches_app(self):
        for m, p in [("GET", "/"), ("GET", "/board/v0/health"), ("POST", "/s/%s/x" % TOK), ("POST", "/"), ("PUT", "/s/" + TOK), ("GET", "/gj/"), ("GET", "/s/x")]:
            st, _, _ = self.req(m, p, body=b"x" if m == "POST" else None)
            self.assertEqual(st, 404, (m, p))
        self.assertEqual(App.seen, [])

    def test_unknown_token_404_and_lockout(self):
        gw = sg.Share(("127.0.0.1", 0), ("127.0.0.1", self.app.server_port), Limiter(rate=1000, conc=8))
        threading.Thread(target=gw.serve_forever, daemon=True).start()
        try:
            codes = []
            for i in range(25):
                c = http.client.HTTPConnection("127.0.0.1", gw.server_port, timeout=5)
                c.request("GET", "/s/" + "B%019d" % i)
                codes.append(c.getresponse().status)
                c.close()
            self.assertEqual(codes[0], 404)
            self.assertEqual(codes[-1], 429)         # 없는 토큰을 계속 두드리면 막힌다
        finally:
            gw.shutdown(); gw.server_close()

    def test_upstream_down_502(self):
        gw = sg.Share(("127.0.0.1", 0), ("127.0.0.1", 1), Limiter(rate=1000, conc=8))
        threading.Thread(target=gw.serve_forever, daemon=True).start()
        try:
            c = http.client.HTTPConnection("127.0.0.1", gw.server_port, timeout=5)
            c.request("GET", "/s/" + TOK)
            self.assertEqual(c.getresponse().status, 502)
        finally:
            gw.shutdown(); gw.server_close()

    def test_xff_spoof_uses_last_value(self):
        """외부가 넣은 X-Forwarded-For 앞쪽 값을 바꿔도 제한은 마지막(프록시가 붙인) 값 기준 — 우회 불가."""
        gw = sg.Share(("127.0.0.1", 0), ("127.0.0.1", self.app.server_port), Limiter(rate=1000, conc=8))
        threading.Thread(target=gw.serve_forever, daemon=True).start()
        try:
            codes = []
            for i in range(25):
                c = http.client.HTTPConnection("127.0.0.1", gw.server_port, timeout=5)
                c.request("GET", "/s/" + "C%019d" % i, headers={"X-Forwarded-For": "10.9.9.%d, 203.0.113.7" % i})
                codes.append(c.getresponse().status)
                c.close()
            self.assertEqual(codes[-1], 429)          # 앞 값을 매번 바꿔도 같은 203.0.113.7 로 센다
            c = http.client.HTTPConnection("127.0.0.1", gw.server_port, timeout=5)
            c.request("GET", "/s/" + TOK, headers={"X-Forwarded-For": "203.0.113.9, 198.51.100.9"})
            self.assertEqual(c.getresponse().status, 200)      # 다른 마지막 값은 영향 없다
        finally:
            gw.shutdown(); gw.server_close()

    def test_funnel_marker_and_host_forwarded(self):
        c = http.client.HTTPConnection("127.0.0.1", self.gw.server_port, timeout=5)
        c.request("GET", "/s/" + TOK, headers={"Host": "board.example.invalid", "Tailscale-Funnel-Request": "?0"})
        self.assertEqual(c.getresponse().status, 200)
        self.assertEqual(App.hdrs.get("Tailscale-Funnel-Request"), "?1")      # 바깥이 속여 지울 수 없다
        self.assertEqual(App.hdrs.get("Host"), "board.example.invalid")

    def post(self, path, body, ctype="application/x-www-form-urlencoded", headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.gw.server_port, timeout=5)
        h = {"Content-Type": ctype, "Origin": "https://board.example.invalid", "Sec-Fetch-Site": "same-origin"}
        h.update(headers or {})
        c.request("POST", path, body=body, headers=h)
        r = c.getresponse()
        r.read()
        out = (r.status, r.getheader("Location"))
        c.close()
        return out

    def test_post_passes_with_headers(self):
        st, loc = self.post("/s/" + TOK, b"line=hello")
        self.assertEqual((st, loc), (303, "/s/" + TOK))
        self.assertEqual(App.post_body, b"line=hello")
        for k in ("Origin", "Sec-Fetch-Site"):
            self.assertIn(k, App.post_hdrs)
        self.assertEqual(App.post_hdrs.get("Tailscale-Funnel-Request"), "?1")

    def test_post_limits(self):
        self.assertEqual(self.post("/s/" + TOK, b"x" * (8 * 1024 + 1))[0], 413)
        self.assertEqual(self.post("/s/" + TOK, b"x" * 8192)[0], 303)          # 상한 경계는 통과
        self.assertEqual(self.post("/s/" + TOK, b"{}", "application/json")[0], 415)
        self.assertEqual(self.post("/s/%s/x" % TOK, b"a=1")[0], 404)
        self.assertEqual(self.post("/s/short", b"a=1")[0], 404)
        self.assertEqual(self.post("/s/" + TOK + "?a=1", b"a=1")[0], 404)
        self.assertEqual([x for x in App.seen if x != "POST /s/" + TOK], [])    # 거절분은 앱에 안 닿았다

    def test_post_xff_is_trusted_value_only(self):
        self.post("/s/" + TOK, b"a=1", headers={"X-Forwarded-For": "203.0.113.9, 203.0.113.9"})
        self.assertEqual(App.post_hdrs.get("X-Forwarded-For"), "203.0.113.9")

    def test_mask(self):
        self.assertEqual(sg.mask("/s/ABCDEFGHIJKLMNOPQRST/x"), "/s/ABCD…/x")


if __name__ == "__main__":
    unittest.main()
