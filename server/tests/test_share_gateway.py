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
        self.assertEqual(R("GET", "/s/%s/a/b.css" % TOK, "v=3"), "/s/%s/a/b.css?v=3" % TOK)
        for m, p, q in [("POST", "/s/" + TOK, ""), ("GET", "/s/short", ""), ("GET", "/", ""), ("GET", "/board/v0/health", ""),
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
        for m, p in [("GET", "/"), ("GET", "/board/v0/health"), ("POST", "/s/" + TOK), ("GET", "/gj/"), ("GET", "/s/x")]:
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

    def test_mask(self):
        self.assertEqual(sg.mask("/s/ABCDEFGHIJKLMNOPQRST/x"), "/s/ABCD…/x")


if __name__ == "__main__":
    unittest.main()
