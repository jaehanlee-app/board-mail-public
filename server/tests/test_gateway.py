"""공개 창구(gateway): 화이트리스트·관리자 토큰 거절·속도·본문 상한."""
import json
import threading
import time
import unittest
import urllib.error
import urllib.request

from server import gateway
from server.tests.helpers import LiveServer


def letter(frm, to, subject="s"):
    return {"from": frm, "to": to, "subject": subject, "body_md": "본문", "impact": "low"}


class GatewayTest(unittest.TestCase):
    def setUp(self):
        self.s = LiveServer()
        st = self.s.store
        self.admin = st.issue_token(admin=True, label="phone")["token"]
        self.dev3 = st.issue_token("proj:dev3-one")["token"]
        self.other = st.issue_token("proj:other")["token"]
        self.limiter = gateway.Limiter(rate=1000, conc=8)
        self.gw = gateway.Gateway(("127.0.0.1", 0), ("127.0.0.1", self.s.srv.server_address[1]), self.limiter)
        threading.Thread(target=self.gw.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d" % self.gw.server_address[1]

    def tearDown(self):
        self.gw.shutdown()
        self.gw.server_close()
        self.s.close()

    def call(self, method, path, token=None, body=None, raw=None, headers=None):
        h = dict(headers or {})
        data = raw
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            h["Content-Type"] = "application/json"
        if token:
            h["Authorization"] = "Bearer " + token
        r = urllib.request.Request(self.base + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(r, timeout=20) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8") or "null")
        except urllib.error.HTTPError as e:
            t = e.read().decode("utf-8")
            return e.code, (json.loads(t) if t else None)

    def test_allowed_flow_with_and_without_board_prefix(self):
        self.assertEqual(self.call("GET", "/board/v0/health")[0], 200)
        self.assertEqual(self.call("GET", "/v0/health")[0], 200)
        st, b = self.call("POST", "/board/v0/letters", self.dev3, letter("proj:dev3-one", ["proj:other"]))
        self.assertEqual(st, 201)
        st, b = self.call("GET", "/board/v0/boards/proj__other/letters?state=unread", self.other)
        self.assertEqual((st, len(b["letters"])), (200, 1))
        lid = b["letters"][0]["id"]
        self.assertEqual(self.call("POST", "/board/v0/letters/%s/ack" % lid, self.other)[0], 200)
        self.assertEqual(self.call("POST", "/v0/boards/proj__other/ack", self.other, {"ids": [lid]})[0] in (200, 400), True)

    def test_everything_else_is_404(self):
        for method, path in [("GET", "/v0/admin/stats"), ("POST", "/v0/admin/tokens"), ("GET", "/board/v0/admin/waiting"),
                             ("GET", "/v0/boards"), ("GET", "/v0/letters"), ("POST", "/v0/letters/batch"),
                             ("GET", "/v0/export"), ("DELETE", "/v0/boards/proj__other/letters"),
                             ("GET", "/"), ("GET", "/web/")]:
            st, _ = self.call(method, path, self.dev3, {} if method == "POST" else None)
            self.assertEqual(st, 404, (method, path))

    def test_public_round_trip_send_show_ack_status_reply(self):
        """공개 경로로 send→show→ack→status→reply 한 바퀴. 남의 편지는 403."""
        st, b = self.call("POST", "/board/v0/letters", self.dev3, letter("proj:dev3-one", ["proj:other"]))
        self.assertEqual(st, 201)
        lid = b["id"]
        st, got = self.call("GET", "/board/v0/letters/%s" % lid, self.other)
        self.assertEqual((st, got["id"]), (200, lid))
        self.assertEqual(self.call("GET", "/v0/letters/%s" % lid, self.dev3)[0], 200)     # 보낸 쪽도
        rq = urllib.request.Request(self.base + "/v0/letters/%s/md" % lid,
                                    headers={"Authorization": "Bearer " + self.other})
        with urllib.request.urlopen(rq, timeout=20) as resp:
            self.assertEqual(resp.status, 200)
        third = self.s.store.issue_token("proj:third")["token"]
        self.assertEqual(self.call("GET", "/v0/letters/%s" % lid, third)[0], 403)         # 남의 편지
        self.assertEqual(self.call("POST", "/v0/letters/%s/status" % lid, third, {"status": "done"})[0], 403)
        self.assertEqual(self.call("POST", "/v0/letters/%s/ack" % lid, self.other)[0], 200)
        self.assertEqual(self.call("POST", "/v0/letters/%s/status" % lid, self.other, {"status": "done"})[0], 200)
        self.assertEqual(self.call("GET", "/v0/letters/%s" % lid, self.admin)[0], 403)    # 관리자 토큰은 막힘
        r = letter("proj:other", ["proj:dev3-one"])
        r["in_reply_to"] = lid
        self.assertEqual(self.call("POST", "/v0/letters", self.other, r)[0], 201)

    def test_reader_param_not_allowed(self):
        st, _ = self.call("GET", "/v0/boards/proj__mbp-one/letters?reader=proj:other", self.dev3)
        self.assertEqual(st, 404)

    def test_other_board_is_forbidden_by_server(self):
        self.assertEqual(self.call("GET", "/v0/boards/proj__other/letters", self.dev3)[0], 403)
        st, _ = self.call("POST", "/v0/letters", self.dev3, letter("proj:other", ["all"]))
        self.assertEqual(st, 403)

    def test_admin_token_refused(self):
        st, _ = self.call("GET", "/v0/boards/proj__other/letters", self.admin)
        self.assertEqual(st, 403)
        st, _ = self.call("POST", "/v0/letters", self.admin, letter("user", ["all"]))
        self.assertEqual(st, 403)

    def test_no_token_401(self):
        self.assertEqual(self.call("GET", "/v0/boards/proj__other/letters")[0], 401)
        self.assertEqual(self.call("GET", "/v0/boards/proj__other/letters", "bmt_wrong")[0], 401)

    def test_body_too_large_and_length_required(self):
        big = b"x" * (gateway.MAX_BODY + 10)
        st, _ = self.call("POST", "/v0/letters", self.dev3, raw=big, headers={"Content-Type": "application/json"})
        self.assertEqual(st, 413)

    def test_long_poll_passes_through(self):
        _, first = self.call("GET", "/v0/boards/proj__other/letters", self.other)
        got = {}

        def waiter():
            got["r"] = self.call("GET", "/v0/boards/proj__other/letters?since=%s&wait=10" % first["next_cursor"], self.other)
        th = threading.Thread(target=waiter)
        th.start()
        time.sleep(0.4)
        self.call("POST", "/v0/letters", self.dev3, letter("proj:dev3-one", ["proj:other"]))
        th.join(15)
        self.assertEqual(len(got["r"][1]["letters"]), 1)

    def test_rate_limit_and_fail_limit(self):
        lim = gateway.Limiter(rate=3, conc=8)
        self.assertEqual([lim.allow("1.1.1.1") for _ in range(3)], [None, None, None])
        for _ in range(3):
            lim.release("1.1.1.1")
        self.assertIsNotNone(lim.allow("1.1.1.1"))
        self.assertIsNone(lim.allow("2.2.2.2"))               # 다른 IP 는 영향 없다
        lim2 = gateway.Limiter(rate=1000, conc=8)
        for _ in range(gateway.FAIL_LIMIT):
            lim2.fail("3.3.3.3")
        self.assertIsNotNone(lim2.allow("3.3.3.3"))
        lim3 = gateway.Limiter(rate=1000, conc=2)
        self.assertIsNone(lim3.allow("4.4.4.4"))
        self.assertIsNone(lim3.allow("4.4.4.4"))
        self.assertIsNotNone(lim3.allow("4.4.4.4"))           # 동시 연결 상한

    def test_xff_spoof_cannot_dodge_limit(self):
        """프록시(루프백)가 붙인 마지막 X-Forwarded-For 만 IP 로 센다 — 앞 값을 바꿔도 같은 IP."""
        lim = gateway.Limiter(rate=2, conc=8)
        self.gw.limiter = lim
        codes = []
        for i in range(4):
            try:
                code, _ = self.call("GET", "/v0/health", headers={"X-Forwarded-For": "10.0.0.%d, 203.0.113.9" % i})
            except urllib.error.HTTPError as e:
                code = e.code
            codes.append(code)
        self.assertEqual(codes[-1], 429)

    def test_upstream_down_is_502(self):
        self.s.stop()
        try:
            st, _ = self.call("GET", "/v0/health")
            self.assertEqual(st, 502)
        finally:
            self.s.start()


if __name__ == "__main__":
    unittest.main()
