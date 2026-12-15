#!/usr/bin/env python3
"""board-mail 자동 로그인 창구 — 휴대폰에서 토큰 입력 없이 게시판 웹을 쓰게 한다 (사용자 승인 261206 「자동로그인 ㄱ」).

- **Tailscale 주소에만 묶는다**(기본 203.0.113.7:8790). 127.0.0.1·0.0.0.0·Funnel 길로는 열지 않는다.
- 모든 요청을 게시판 서버(8787)로 넘기며 `Authorization` 을 서버 쪽 토큰 파일(권한 600)로 **덮어쓴다**.
  토큰은 브라우저·페이지·주소에 나가지 않는다. 받은 응답에 토큰이 섞일 일은 없다(서버는 토큰을 돌려주지 않는다).
- index.html 에는 `window.BOARD_AUTOLOGIN=true` 한 줄만 끼운다 — 웹 앱은 이걸 보고 토큰 입력 화면을 건너뛴다.
- 접근 로그엔 시각·IP·메서드·경로·상태만. Tailscale 대역(203.0.113.7/10) 밖 IP 는 403.

- **Cloudflare Access 길(261215 사용자 승인 「그래 권장대로 하자」)**: Tailscale 밖 요청은 `Cf-Access-Jwt-Assertion` 을
  **직접 검증**했을 때만 통과한다 — 팀 도메인 certs 공개키(RS256) 서명 · `aud` · `exp`/`nbf` · `email` 허용 목록.
  `BOARD_MAIL_AL_CF_TEAM`·`_AUD`·`_EMAILS` 셋이 모두 있어야 켜진다(없으면 지금처럼 Tailscale 밖은 403).
  실패·헤더 없음 → 403. 검증은 서버가 하며 Cf 헤더 자체는 업스트림으로 넘기지 않는다.

환경변수: BOARD_MAIL_AL_CF_TEAM(팀 도메인) · BOARD_MAIL_AL_CF_AUD(앱 태그) · BOARD_MAIL_AL_CF_EMAILS(쉼표 목록)
          BOARD_MAIL_AL_HOST(203.0.113.7) · BOARD_MAIL_AL_PORT(8791)
          BOARD_MAIL_AL_TOKEN_FILE(~/.config/board-mail/autologin_token) · BOARD_MAIL_AL_UPSTREAM(http://203.0.113.7:8787)
"""
import base64
import http.client
import json
import time
import urllib.request
import ipaddress
import logging
import os
import pathlib
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = os.environ.get("BOARD_MAIL_AL_HOST", "203.0.113.7")
PORT = int(os.environ.get("BOARD_MAIL_AL_PORT", "8791"))
TOKEN_FILE = pathlib.Path(os.environ.get("BOARD_MAIL_AL_TOKEN_FILE",
                                         str(pathlib.Path.home() / ".config/board-mail/autologin_token")))
UP = urllib.parse.urlsplit(os.environ.get("BOARD_MAIL_AL_UPSTREAM", "http://203.0.113.7:8787"))
TAILNET = ipaddress.ip_network("203.0.113.7/10")
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
       "transfer-encoding", "upgrade", "host", "authorization", "cookie", "cf-access-jwt-assertion", "content-length", "accept-encoding"}
MARK = b'<script>window.BOARD_AUTOLOGIN=true</script>'
log = logging.getLogger("board-mail.autologin")

CF_TEAM = os.environ.get("BOARD_MAIL_AL_CF_TEAM", "").strip().lower()
CF_AUD = os.environ.get("BOARD_MAIL_AL_CF_AUD", "").strip()
CF_EMAILS = {e.strip().lower() for e in os.environ.get("BOARD_MAIL_AL_CF_EMAILS", "").split(",") if e.strip()}
CF_HDRS = ("Cf-Access-Jwt-Assertion", "Cf-Ray", "Cf-Connecting-Ip", "Cdn-Loop")
CF_ON = bool(CF_TEAM and CF_AUD and CF_EMAILS)
_keys = {"t": 0.0, "k": {}}


def _b64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _certs(force=False):
    """팀 도메인 공개키(kid → JWK). 10분 캐시, 모르는 kid 면 한 번 새로 받는다(60초 간격 제한)."""
    now = time.time()
    if not force and _keys["k"] and now - _keys["t"] < 600:
        return _keys["k"]
    if force and now - _keys["t"] < 60 and _keys["k"]:
        return _keys["k"]
    with urllib.request.urlopen("https://%s/cdn-cgi/access/certs" % CF_TEAM, timeout=8) as r:
        d = json.load(r)
    _keys["k"] = {k["kid"]: k for k in d.get("keys", []) if k.get("kty") == "RSA"}
    _keys["t"] = now
    return _keys["k"]


def cf_verify(jwt, now=None):
    """Cf-Access-Jwt-Assertion 검증 → 통과하면 True. 어떤 실패도 False(이유는 호출쪽에서 로그에 안 남긴다)."""
    try:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
        h, p, sg = jwt.split(".")
        hdr = json.loads(_b64(h)); pl = json.loads(_b64(p))
        if hdr.get("alg") != "RS256":
            return False
        k = _certs().get(hdr.get("kid")) or _certs(True).get(hdr.get("kid"))
        if not k:
            return False
        pub = rsa.RSAPublicNumbers(int.from_bytes(_b64(k["e"]), "big"),
                                   int.from_bytes(_b64(k["n"]), "big")).public_key()
        pub.verify(_b64(sg), (h + "." + p).encode(), padding.PKCS1v15(), hashes.SHA256())
        t = now if now is not None else time.time()
        aud = pl.get("aud")
        if CF_AUD not in (aud if isinstance(aud, list) else [aud]):
            return False
        if not isinstance(pl.get("exp"), (int, float)) or pl["exp"] <= t:
            return False
        if isinstance(pl.get("nbf"), (int, float)) and pl["nbf"] > t + 30:
            return False
        if pl.get("iss") != "https://" + CF_TEAM:
            return False
        return str(pl.get("email", "")).lower() in CF_EMAILS
    except Exception:
        return False


def token():
    return TOKEN_FILE.read_text(encoding="utf-8").strip()


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):
        pass

    def _go(self):
        ip = self.client_address[0]
        try:
            ok = ipaddress.ip_address(ip) in TAILNET
        except ValueError:
            ok = False
        via_cf = False
        # 터널(cloudflared)은 같은 기기에서 이 주소로 붙으므로 출발지 IP 가 tailnet 으로 보인다.
        # Cloudflare 가 붙이는 헤더가 하나라도 있으면 IP 와 상관없이 JWT 검증을 통과해야 한다.
        if any(self.headers.get(k) for k in CF_HDRS):
            ok = CF_ON and cf_verify(self.headers.get("Cf-Access-Jwt-Assertion", ""))
            via_cf = ok
        elif not ok and CF_ON:
            ok = via_cf = cf_verify(self.headers.get("Cf-Access-Jwt-Assertion", ""))
        if not ok:
            self.send_response(403); self.send_header("Content-Length", "0"); self.end_headers()
            log.info("%s %s %s 403(검증 실패·tailnet 밖)", ip, self.command, self.path.split("?")[0]); return
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else None
        h = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
        h["Authorization"] = "Bearer " + token()
        c = http.client.HTTPConnection(UP.hostname, UP.port or 80, timeout=45)
        try:
            c.request(self.command, self.path, body=body, headers=h)
            r = c.getresponse(); data = r.read()
        except Exception as e:
            self.send_response(502); self.send_header("Content-Length", "0"); self.end_headers()
            log.warning("%s %s %s 502 %s", ip, self.command, self.path.split("?")[0], type(e).__name__); return
        finally:
            c.close()
        p = self.path.split("?")[0]
        if p in ("/", "/index.html") and r.status == 200 and b'<script src="app.js">' in data:
            data = data.replace(b'<script src="app.js">', MARK + b'<script src="app.js">', 1)
        self.send_response(r.status)
        for k, v in r.getheaders():
            if k.lower() not in HOP:
                self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)
        log.info("%s %s %s %d%s", ip, self.command, p, r.status, " (cf)" if via_cf else "")

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = _go


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", stream=sys.stdout)
    if HOST in ("0.0.0.0", "::", "127.0.0.1", "localhost"):
        sys.exit("Tailscale 주소에만 묶는다 — HOST 를 바꿔라")
    token()  # 없으면 여기서 실패
    log.info("자동 로그인 창구 %s:%d → %s", HOST, PORT, UP.geturl())
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()


if __name__ == "__main__":
    main()
