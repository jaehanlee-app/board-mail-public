#!/usr/bin/env python3
"""한시 공개 링크 창구(share gateway) — funnel 의 `/s/` 접두어만 홈페이지 앱(vaultview, 8784)으로 전달한다.

게시판 게이트웨이(server/gateway.py)와 같은 틀: 127.0.0.1 에서 듣고, 화이트리스트에 맞는 요청만 업스트림으로 보내며
나머지는 전부 404. 앱 쪽(/s/<토큰> 렌더·기한·폐기·열람 기록)은 홈페이지 팀 몫이다 — 이 프로세스는 바깥 창구일 뿐이다.

통과시키는 것 (나머지는 404)
    GET·HEAD  /s/<토큰>              토큰 = [A-Za-z0-9_-]{16,64}
    GET·HEAD  /s/<토큰>/<하위 경로>   하위는 [A-Za-z0-9._~%-] 조각들, `..`·빈 조각·점 시작 조각 불가, 전체 길이 상한
    POST      /s/<토큰>              (한시 공개 2단계 — 동행자 줄 쓰기) 하위 경로·쿼리 없음, 본문 application/x-www-form-urlencoded 이고
                                     MAX_POST(8 KB) 이하일 때만. 아니면 거절. 앱의 303 `Location: /s/<토큰>` 을 그대로 돌려준다.
    쿼리는 짧고(100자) 문자가 [A-Za-z0-9=&._-] 일 때만(캐시 버전 `?v=3` 정도). 아니면 404.
Funnel 은 반드시 `tailscale funnel --bg --set-path /s http://127.0.0.1:<포트>/s` 로 건다(경로 접두어를 그대로 받으려고).

막는 것
- 위 POST 한 경로 말고 쓰기 메서드(POST 다른 경로·PUT·DELETE 등): 404.
- IP 별 분당 요청 제한 · 동시 연결 제한 · 「없는 토큰」(업스트림 404·401·403) 누적 제한 — 토큰 대입 공격을 늦춘다.
- 응답: Cache-Control no-store · Referrer-Policy no-referrer(주소에 토큰이 있다) · X-Robots-Tag noindex · nosniff ·
  Set-Cookie 제거 · 응답 크기 상한. 업스트림이 안 닿으면 502.
- 접근 로그에는 토큰을 앞 4자만 남긴다(시각·IP·메서드·경로·상태·ms).

환경변수: BOARD_MAIL_SHARE_PORT(8796) · BOARD_MAIL_SHARE_UPSTREAM(기본 203.0.113.7:8784 — tailnet IP 그대로, 남의 앱 바인딩은 안 건드림)
          BOARD_MAIL_SHARE_RATE(분당 120) · BOARD_MAIL_SHARE_CONC(16) · BOARD_MAIL_SHARE_MAX_BYTES(8MiB) · BOARD_MAIL_SHARE_LOG
"""
import http.client
import logging
import logging.handlers
import os
import re
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from server.gateway import Limiter  # noqa: E402  (같은 속도·실패·동시 연결 제한기를 쓴다)

PORT = int(os.environ.get("BOARD_MAIL_SHARE_PORT", "8796"))
RATE_PER_MIN = int(os.environ.get("BOARD_MAIL_SHARE_RATE", "120"))
MAX_CONC = int(os.environ.get("BOARD_MAIL_SHARE_CONC", "16"))
MAX_BYTES = int(os.environ.get("BOARD_MAIL_SHARE_MAX_BYTES", str(8 * 1024 * 1024)))
# funnel 프록시는 이 기기에서 오되 연결 출처가 루프백이 아니라 기기 자신의 tailnet IP 로 찍힌다(실측 261212) — 둘 다 믿는다.
TRUSTED_PROXIES = frozenset(x.strip() for x in os.environ.get(
    "BOARD_MAIL_SHARE_TRUSTED", "127.0.0.1,::1,203.0.113.7").split(",") if x.strip())
UPSTREAM_TIMEOUT = 20.0
MAX_PATH = 300
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
SEG_RE = re.compile(r"^[A-Za-z0-9_~%-][A-Za-z0-9._~%-]*$")
MAX_POST = int(os.environ.get("BOARD_MAIL_SHARE_MAX_POST", str(8 * 1024)))
QUERY_RE = re.compile(r"^[A-Za-z0-9=&._-]{1,100}$")

log = logging.getLogger("board-mail.share")


def upstream_addr():
    u = os.environ.get("BOARD_MAIL_SHARE_UPSTREAM", "203.0.113.7:8784")
    h, _, p = u.rpartition(":")
    return h, int(p)


def route(method, path, query=""):
    """→ 업스트림 경로(str) | None. 화이트리스트."""
    if method not in ("GET", "HEAD", "POST") or len(path) > MAX_PATH or not path.startswith("/s/"):
        return None
    if query and (method == "POST" or not QUERY_RE.match(query)):
        return None
    parts = path[3:].split("/")
    if not parts or not TOKEN_RE.match(parts[0]):
        return None
    if method == "POST" and len(parts) != 1:
        return None
    for seg in parts[1:]:
        if not seg or seg in (".", "..") or not SEG_RE.match(seg) or "%2e" in seg.lower() or "%2f" in seg.lower():
            return None
    return path + ("?" + query if query else "")


def mask(path):
    parts = path.split("/")
    if len(parts) > 2 and parts[1] == "s":
        parts[2] = parts[2][:4] + "…"
    return "/".join(parts)


class Share(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, upstream, limiter=None):
        super().__init__(addr, Handler)
        self.up_host, self.up_port = upstream
        self.limiter = limiter or Limiter(rate=RATE_PER_MIN, conc=MAX_CONC)


class Handler(BaseHTTPRequestHandler):
    server_version = "board-mail-share/1"
    protocol_version = "HTTP/1.1"
    timeout = 30

    def log_message(self, fmt, *args):
        pass

    def _ip(self):
        # 바깥 클라이언트가 X-Forwarded-For 를 직접 넣어도 앞쪽 값은 속일 수 있다 — funnel(프록시)이 붙이는 **마지막** 값만 믿는다.
        # 그리고 프록시는 이 창구와 같은 기기(127.0.0.1)에서 온다 — 다른 곳에서 직접 온 연결은 헤더를 무시하고 소켓 주소를 쓴다.
        peer = self.client_address[0]
        xf = self.headers.get("X-Forwarded-For", "")
        if peer in TRUSTED_PROXIES and xf:
            last = xf.split(",")[-1].strip()
            if last:
                return last
        return peer

    def _send(self, status, body=b"", ctype="text/plain; charset=utf-8", extra=()):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        self._handle("GET")

    do_HEAD = do_GET

    def do_POST(self):
        self._handle("POST")

    def _other(self):
        self._handle(self.command)     # PUT·DELETE 등은 자기 이름 그대로 — route 가 404 로 거른다(POST 로 오인 금지)
        self.close_connection = True

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _other

    def _handle(self, method):
        t0 = time.monotonic()
        ip = self._ip()
        sp = urllib.parse.urlsplit(self.path)
        srv = self.server
        status = 0
        why = srv.limiter.allow(ip)
        if why:
            self._send(429, b"too many requests")
            self._log(ip, method, sp.path, 429, t0)
            return
        try:
            status = self._serve(method, sp, ip)
        except (BrokenPipeError, ConnectionResetError):
            status = 499
        except OSError as e:
            status = 502
            try:
                self._send(502, b"upstream unavailable")
            except OSError:
                pass
            log.warning("upstream error: %s", e.__class__.__name__)
        finally:
            srv.limiter.release(ip)
        self._log(ip, method, sp.path, status, t0)

    def _serve(self, method, sp, ip):
        srv = self.server
        up = route(method, sp.path, sp.query)
        if up is None:
            self._send(404, b"not found")
            return 404
        body = None
        if method == "POST":
            # 본문을 읽지 않고 돌려보내면 연결에 찌꺼기가 남는다 — 어떤 거절이든 연결을 닫는다.
            self.close_connection = True
            ctype_in = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if ctype_in != "application/x-www-form-urlencoded":
                self._send(415, b"unsupported media type")
                return 415
            cl = self.headers.get("Content-Length", "")
            if not cl.isdigit():
                self._send(411, b"length required")
                return 411
            if int(cl) > MAX_POST:
                self._send(413, b"too large")
                return 413
            body = self.rfile.read(int(cl))
        c = http.client.HTTPConnection(srv.up_host, srv.up_port, timeout=UPSTREAM_TIMEOUT)
        try:
            # 이 창구를 거친 요청은 전부 바깥(funnel) 출신이다 — 앱이 「바깥 요청」 방어(/s/ 밖 404·관리 화면 차단)를 걸도록
            # 표시를 항상 붙이고, Host 도 원래 것(*.example.invalid)을 넘긴다. 앱은 이 표시로 바깥/안쪽을 가른다.
            hdrs = {"Accept": self.headers.get("Accept", "*/*"), "Connection": "close", "Tailscale-Funnel-Request": "?1"}
            host = self.headers.get("Host")
            if host:
                hdrs["Host"] = host
            if body is not None:
                hdrs["Content-Type"] = "application/x-www-form-urlencoded"
                hdrs["Content-Length"] = str(len(body))
                for h in ("Origin", "Sec-Fetch-Site"):      # 앱이 다른 사이트 폼 제출을 가려내는 데 쓴다
                    if self.headers.get(h):
                        hdrs[h] = self.headers.get(h)
                hdrs["X-Forwarded-For"] = ip              # 신뢰 판정을 거친 값 하나만 — 앱은 기록용으로만 쓴다
            c.request(method, up, body=body, headers=hdrs)
            r = c.getresponse()
            data = r.read(MAX_BYTES + 1) if method == "GET" else b""
            if len(data) > MAX_BYTES:
                self._send(502, b"too large")
                return 502
            st = r.status
            ctype = r.getheader("Content-Type", "application/octet-stream")
            extra = []
            if method == "HEAD" and r.getheader("Content-Length"):
                pass
        finally:
            c.close()
        if st in (401, 403, 404):
            srv.limiter.fail(ip)          # 없는·폐기·만료 토큰을 계속 두드리면 그 IP 를 잠깐 막는다
            self._send(404, b"not found")
            return 404
        ok = (200, 206, 301, 302, 304) + ((303, 400, 413, 429) if method == "POST" else ())
        if st >= 500 or st not in ok:
            self._send(502, b"upstream error")
            return 502
        if st in (301, 302, 303):
            loc = r.getheader("Location", "")
            if loc.startswith("/s/") and route("GET", urllib.parse.urlsplit(loc).path, urllib.parse.urlsplit(loc).query):
                extra.append(("Location", loc))
            else:
                self._send(404, b"not found")
                return 404
        self._send(st, data, ctype, extra)
        return st

    def _log(self, ip, method, path, status, t0):
        log.info("%s %s %s %s %.0fms", ip, method, mask(path), status, (time.monotonic() - t0) * 1000)


def setup_logging():
    path = os.environ.get("BOARD_MAIL_SHARE_LOG") or os.path.join(
        os.environ.get("BOARD_MAIL_LOG_DIR") or os.path.expanduser("~/Library/Logs/board-mail"), "share-gateway.log")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    h = logging.handlers.WatchedFileHandler(path, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    log.addHandler(h)
    log.setLevel(logging.INFO)


def main():
    setup_logging()
    srv = Share(("127.0.0.1", PORT), upstream_addr())
    log.info("공유 창구 시작 127.0.0.1:%d → %s:%d", PORT, srv.up_host, srv.up_port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
