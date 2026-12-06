#!/usr/bin/env python3
"""board-mail 자동 로그인 창구 — 휴대폰에서 토큰 입력 없이 게시판 웹을 쓰게 한다 (사용자 승인 261206 「자동로그인 ㄱ」).

- **Tailscale 주소에만 묶는다**(기본 203.0.113.7:8790). 127.0.0.1·0.0.0.0·Funnel 길로는 열지 않는다.
- 모든 요청을 게시판 서버(8787)로 넘기며 `Authorization` 을 서버 쪽 토큰 파일(권한 600)로 **덮어쓴다**.
  토큰은 브라우저·페이지·주소에 나가지 않는다. 받은 응답에 토큰이 섞일 일은 없다(서버는 토큰을 돌려주지 않는다).
- index.html 에는 `window.BOARD_AUTOLOGIN=true` 한 줄만 끼운다 — 웹 앱은 이걸 보고 토큰 입력 화면을 건너뛴다.
- 접근 로그엔 시각·IP·메서드·경로·상태만. Tailscale 대역(203.0.113.7/10) 밖 IP 는 403.

환경변수: BOARD_MAIL_AL_HOST(203.0.113.7) · BOARD_MAIL_AL_PORT(8791)
          BOARD_MAIL_AL_TOKEN_FILE(~/.config/board-mail/autologin_token) · BOARD_MAIL_AL_UPSTREAM(http://203.0.113.7:8787)
"""
import http.client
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
       "transfer-encoding", "upgrade", "host", "authorization", "cookie", "content-length", "accept-encoding"}
MARK = b'<script>window.BOARD_AUTOLOGIN=true</script>'
log = logging.getLogger("board-mail.autologin")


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
        if not ok:
            self.send_response(403); self.send_header("Content-Length", "0"); self.end_headers()
            log.info("%s %s %s 403(tailnet 밖)", ip, self.command, self.path.split("?")[0]); return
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
        log.info("%s %s %s %d", ip, self.command, p, r.status)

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
