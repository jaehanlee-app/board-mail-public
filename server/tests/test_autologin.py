"""자동 로그인 창구: Tailscale 길 유지 · Cloudflare Access JWT 직접 검증(서명·aud·exp·email·iss)."""
import base64
import http.client
import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from server import autologin as al

TEAM, AUD, MAIL = "t.example.test", "a" * 64, "me@example.test"


def b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def num(i):
    return b64(i.to_bytes((i.bit_length() + 7) // 8, "big"))


KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PN = KEY.public_key().public_numbers()
JWK = {"kid": "k1", "kty": "RSA", "n": num(PN.n), "e": num(PN.e)}


def mk(key=KEY, kid="k1", **kw):
    pl = {"aud": [AUD], "email": MAIL, "iss": "https://" + TEAM, "exp": time.time() + 600}
    pl.update(kw)
    pl = {k: v for k, v in pl.items() if v is not None}
    h = b64(json.dumps({"alg": "RS256", "kid": kid}).encode())
    p = b64(json.dumps(pl).encode())
    s = key.sign((h + "." + p).encode(), padding.PKCS1v15(), hashes.SHA256())
    return h + "." + p + "." + b64(s)


class Up(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        Up.hdrs = dict(self.headers)
        b = b'<script src="app.js"></script>'
        self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers()
        self.wfile.write(b)


class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.up = ThreadingHTTPServer(("127.0.0.1", 0), Up)
        threading.Thread(target=cls.up.serve_forever, daemon=True).start()
        al.UP = al.urllib.parse.urlsplit("http://127.0.0.1:%d" % cls.up.server_port)
        al.TAILNET = al.ipaddress.ip_network("127.0.0.0/8")  # 시험: 로컬 = tailnet 안
        cls.p = [mock.patch.object(al, "token", lambda: "TESTTOKEN"),
                 mock.patch.object(al, "CF_TEAM", TEAM), mock.patch.object(al, "CF_AUD", AUD),
                 mock.patch.object(al, "CF_EMAILS", {MAIL}), mock.patch.object(al, "CF_ON", True),
                 mock.patch.object(al, "_certs", lambda force=False: {"k1": JWK})]
        for x in cls.p:
            x.start()
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), al.H)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        for x in cls.p:
            x.stop()
        cls.srv.shutdown(); cls.up.shutdown()

    def get(self, hdr=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port)
        c.request("GET", "/", headers=hdr or {})
        r = c.getresponse(); b = r.read(); c.close()
        return r.status, b

    def test_tailscale_path_kept(self):  # ④ Cf 헤더 없음 = 지금 길
        st, b = self.get()
        self.assertEqual(st, 200); self.assertIn(b"BOARD_AUTOLOGIN", b)
        self.assertEqual(Up.hdrs["Authorization"], "Bearer TESTTOKEN")

    def test_tunnel_without_jwt_403(self):  # ① 터널 경유(Cf 헤더) + JWT 없음 — IP가 tailnet이어도 403
        self.assertEqual(self.get({"Cf-Ray": "x"})[0], 403)
        self.assertEqual(self.get({"Cf-Access-Jwt-Assertion": ""})[0], 200)  # 빈 값은 헤더 없음과 같다

    def test_good_jwt(self):  # ③
        st, b = self.get({"Cf-Access-Jwt-Assertion": mk(), "Cf-Ray": "x"})
        self.assertEqual(st, 200); self.assertIn(b"BOARD_AUTOLOGIN", b)
        self.assertEqual(Up.hdrs["Authorization"], "Bearer TESTTOKEN")
        self.assertNotIn("Cf-Access-Jwt-Assertion", Up.hdrs)

    def test_bad_jwts_403(self):  # ②
        for name, j in {"위조키": mk(key=OTHER), "만료": mk(exp=time.time() - 5),
                        "다른aud": mk(aud=["b" * 64]), "다른email": mk(email="x@example.test"),
                        "다른iss": mk(iss="https://evil.test"), "exp없음": mk(exp=None),
                        "모르는kid": mk(kid="zz"), "깨진값": "abc.def", "alg변조": "x"}.items():
            with self.subTest(name):
                self.assertEqual(self.get({"Cf-Access-Jwt-Assertion": j, "Cf-Ray": "x"})[0], 403)

    def test_disabled_without_env(self):  # 환경변수 없으면 Cf 길은 닫힘
        with mock.patch.object(al, "CF_ON", False):
            self.assertEqual(self.get({"Cf-Access-Jwt-Assertion": mk(), "Cf-Ray": "x"})[0], 403)


if __name__ == "__main__":
    unittest.main()
