#!/usr/bin/env python3
"""board-mail 공개 창구(게이트웨이) — Tailscale 을 못 까는 기기(회사 맥북프로)용.

맥미니의 Funnel 공개 주소 `/board/` 길 뒤에 두는 작은 프로세스다(127.0.0.1:8789). 게시판 서버(8787)의 일부 기능만
**화이트리스트**로 전달하고, 나머지는 전부 404 로 막는다. 서버 코드는 건드리지 않는다.

통과시키는 것 (나머지는 404):
    GET  /v0/health                                  — 살아 있나
    POST /v0/letters                                 — 편지 보내기 (보낸 사람은 토큰 주인이어야 — 서버가 검사)
    GET  /v0/boards/<주소>/letters ?since&state&limit&status&wait   — 내 편지 읽기 (긴 폴링 포함, reader 는 못 쓴다)
    POST /v0/boards/<주소>/ack                       — 확인 표시
    POST /v0/letters/<id>/ack                        — 확인 표시 (한 통)
Funnel 이 경로를 `/board/v0/...` 그대로 주든 `/v0/...` 로 잘라 주든 둘 다 받는다.

막는 것
- 관리자 토큰: 업스트림 /v0/admin/stats 로 한 번 물어 관리자면 403(60초 캐시, 토큰은 해시로만 기억). 공개 길로는 일반 보드 토큰만 쓴다.
- 토큰 주인 ≠ 요청 보드: 서버가 403 을 준다(그대로 전달).
- IP 별 속도 제한(분당 요청) · 인증 실패 누적 제한 · 동시 연결 제한 · 본문 크기 상한.
- 접근 로그에는 토큰·본문·쿼리 값을 남기지 않는다(시각·IP·메서드·경로·보드·상태·ms).

환경변수: BOARD_MAIL_GW_PORT(8789) · BOARD_MAIL_GW_UPSTREAM(기본 ~/.config/board-mail/server 첫 줄)
          BOARD_MAIL_GW_RATE(분당 600) · BOARD_MAIL_GW_MAX_BODY(262144) · BOARD_MAIL_GW_CONC(64 — 팀 중계·감시 여럿이 한 IP로 긴 폴링) · BOARD_MAIL_GW_LOG
"""
import hashlib
import http.client
import logging
import logging.handlers
import os
import pathlib
import re
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("BOARD_MAIL_GW_PORT", "8789"))
RATE_PER_MIN = int(os.environ.get("BOARD_MAIL_GW_RATE", "600"))
MAX_BODY = int(os.environ.get("BOARD_MAIL_GW_MAX_BODY", str(256 * 1024)))
MAX_CONC = int(os.environ.get("BOARD_MAIL_GW_CONC", "64"))
FAIL_LIMIT = 20            # 5분 안에 인증 실패(업스트림 401/403·관리자 토큰 거절)가 이만큼이면 그 IP 를 잠깐 막는다
FAIL_WINDOW = 300.0
UPSTREAM_TIMEOUT = 45.0    # 긴 폴링 wait(최대 30초)보다 길게
MAX_WAIT = 30.0
ADMIN_CACHE_S = 60.0
TRUSTED_PROXIES = frozenset(x.strip() for x in os.environ.get(
    "BOARD_MAIL_GW_TRUSTED", "127.0.0.1,::1,203.0.113.7").split(",") if x.strip())
ALLOWED_Q = {"since", "state", "limit", "status", "wait"}

log = logging.getLogger("board-mail.gateway")


def upstream_url():
    u = os.environ.get("BOARD_MAIL_GW_UPSTREAM", "")
    if not u:
        f = pathlib.Path(os.environ.get("BOARD_MAIL_HOME") or pathlib.Path.home() / ".config" / "board-mail") / "server"
        if f.is_file():
            lines = f.read_text(encoding="utf-8").strip().splitlines()[:1]
            u = lines[0] if lines else ""
    u = (u or "http://127.0.0.1:8787").rstrip("/")
    p = urllib.parse.urlsplit(u)
    return p.hostname, p.port or 80


class Limiter:
    """IP 별 속도·실패·동시 연결 제한. 딕셔너리 연산뿐이라 가볍다."""

    def __init__(self, rate=RATE_PER_MIN, conc=MAX_CONC, clock=time.monotonic):
        self.rate, self.conc, self.clock = rate, conc, clock
        self.lock = threading.Lock()
        self.hits = {}     # ip → [창 시작, 수]
        self.fails = {}    # ip → [시각…]
        self.active = {}   # ip → 수

    def allow(self, ip):
        """→ None(통과) | 사유 문자열."""
        now = self.clock()
        with self.lock:
            f = [t for t in self.fails.get(ip, []) if now - t < FAIL_WINDOW]
            self.fails[ip] = f
            if len(f) >= FAIL_LIMIT:
                return "인증 실패가 너무 많다"
            w = self.hits.get(ip)
            if not w or now - w[0] >= 60.0:
                w = self.hits[ip] = [now, 0]
            w[1] += 1
            if w[1] > self.rate:
                return "요청이 너무 잦다"
            if self.active.get(ip, 0) >= self.conc:
                return "동시 연결이 너무 많다"
            self.active[ip] = self.active.get(ip, 0) + 1
        return None

    def release(self, ip):
        with self.lock:
            self.active[ip] = max(0, self.active.get(ip, 0) - 1)

    def fail(self, ip):
        with self.lock:
            self.fails.setdefault(ip, []).append(self.clock())


def route(method, path):
    """→ (종류, 보드 or None) | None. 화이트리스트."""
    if path.startswith("/board/"):
        path = path[len("/board"):]
    parts = [urllib.parse.unquote(x) for x in path.strip("/").split("/")]
    if len(parts) < 2 or parts[0] != "v0":
        return None
    rest = parts[1:]
    if method == "GET" and rest == ["health"]:
        return ("health", None)
    if method == "POST" and rest == ["letters"]:
        return ("post", None)
    if method == "GET" and len(rest) == 3 and rest[0] == "boards" and rest[2] == "letters" and rest[1]:
        return ("read", rest[1])
    if method == "POST" and len(rest) == 3 and rest[0] == "boards" and rest[2] == "ack" and rest[1]:
        return ("ack", rest[1])
    if method == "POST" and len(rest) == 3 and rest[0] == "letters" and rest[2] == "ack" and rest[1]:
        return ("ack", None)
    # 편지 한 통 읽기·상태 바꾸기 — 업스트림이 토큰의 발신·수신 게시판 권한을 검사한다(남의 편지는 403)
    if method == "GET" and len(rest) == 2 and rest[0] == "letters" and rest[1]:
        return ("show", None)
    if method == "GET" and len(rest) == 3 and rest[0] == "letters" and rest[2] == "md" and rest[1]:
        return ("show", None)
    if method == "POST" and len(rest) == 3 and rest[0] == "letters" and rest[2] == "status" and rest[1]:
        return ("status", None)
    return None


class Gateway(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, upstream, limiter=None):
        super().__init__(addr, Handler)
        self.up_host, self.up_port = upstream
        self.limiter = limiter or Limiter()
        self.admin_cache = {}      # 토큰 해시 → (관리자인가, 만료)
        self.admin_lock = threading.Lock()

    def upstream(self, method, path, headers, body=None, timeout=UPSTREAM_TIMEOUT):
        c = http.client.HTTPConnection(self.up_host, self.up_port, timeout=timeout)
        try:
            c.request(method, path, body=body, headers=headers)
            r = c.getresponse()
            return r.status, r.getheader("Content-Type", "application/json"), r.read()
        finally:
            c.close()

    def is_admin_token(self, auth):
        key = hashlib.sha256(auth.encode("utf-8", "replace")).hexdigest()
        now = time.monotonic()
        with self.admin_lock:
            hit = self.admin_cache.get(key)
            if hit and hit[1] > now:
                return hit[0]
        st, _, _ = self.upstream("GET", "/v0/admin/stats?recent=0", {"Authorization": auth}, timeout=10.0)
        adm = st == 200
        with self.admin_lock:
            if len(self.admin_cache) > 2048:
                self.admin_cache.clear()
            self.admin_cache[key] = (adm, now + ADMIN_CACHE_S)
        return adm


class Handler(BaseHTTPRequestHandler):
    server_version = "board-mail-gateway/1"
    protocol_version = "HTTP/1.1"
    timeout = 60

    def log_message(self, fmt, *args):     # 기본 stderr 로그는 끈다 — 접근 로그는 직접 쓴다
        pass

    def _ip(self):
        # 바깥이 넣은 X-Forwarded-For 앞쪽 값은 속일 수 있다 — funnel 프록시가 붙이는 **마지막** 값만 믿고, 프록시(루프백·이 기기의
        # tailnet IP)에서 온 연결일 때만 헤더를 본다. 그 밖의 직접 연결은 소켓 주소(261212 공유 창구와 같은 방식).
        peer = self.client_address[0]
        xf = self.headers.get("X-Forwarded-For", "")
        if peer in TRUSTED_PROXIES and xf:
            last = xf.split(",")[-1].strip()
            if last:
                return last
        return peer

    def _send(self, status, body=b"", ctype="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _err(self, status, code, msg):
        import json
        self._send(status, json.dumps({"error": code, "message": msg}, ensure_ascii=False).encode("utf-8"))

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_DELETE(self):
        self._handle("DELETE")

    def do_HEAD(self):
        self._handle("HEAD")

    def do_OPTIONS(self):
        self._handle("OPTIONS")

    def _handle(self, method):
        t0 = time.monotonic()
        ip = self._ip()
        sp = urllib.parse.urlsplit(self.path)
        board = None
        status = 0
        gw = self.server
        why = gw.limiter.allow(ip)
        if why:
            status = 429
            self._err(429, "rate_limited", why)
            self._log(ip, method, sp.path, board, status, t0)
            return
        try:
            status, board = self._serve(method, sp, ip)
        except (BrokenPipeError, ConnectionResetError):
            status = 499
        except OSError as e:           # 업스트림 불통·시간 초과
            status = 502
            try:
                self._err(502, "upstream_unavailable", "게시판 서버에 닿지 않는다")
            except OSError:
                pass
            log.warning("upstream error: %s", e.__class__.__name__)
        finally:
            gw.limiter.release(ip)
        self._log(ip, method, sp.path, board, status, t0)

    def _serve(self, method, sp, ip):
        rt = route(method, sp.path)
        if rt is None:
            self._err(404, "not_found", "없는 길")
            return 404, None
        kind, board = rt
        gw = self.server
        q = urllib.parse.parse_qsl(sp.query, keep_blank_values=False)
        if kind == "read":
            bad = [k for k, _ in q if k not in ALLOWED_Q]
            if bad:
                self._err(404, "not_found", "없는 길")      # reader 등은 열지 않는다
                return 404, board
            q = [(k, (str(min(float(v), MAX_WAIT)) if k == "wait" and _isnum(v) else v)) for k, v in q]
        elif q:
            q = []                                            # 읽기 말고는 쿼리를 전달하지 않는다
        path = "/v0" + sp.path.split("/v0", 1)[1]
        if q:
            path += "?" + urllib.parse.urlencode(q)
        headers = {}
        body = None
        if kind != "health":
            auth = self.headers.get("Authorization", "")
            if auth[:7].lower() != "bearer " or not auth[7:].strip():
                gw.limiter.fail(ip)
                self._err(401, "unauthorized", "유효한 Bearer 토큰이 필요하다")
                return 401, board
            headers["Authorization"] = auth
            if gw.is_admin_token(auth):
                gw.limiter.fail(ip)
                self._err(403, "forbidden", "이 길로는 관리자 토큰을 쓸 수 없다")
                return 403, board
        if method == "POST":
            n = self.headers.get("Content-Length")
            if n is None or not n.isdigit():
                self._err(411, "length_required", "Content-Length 가 필요하다")
                return 411, board
            if int(n) > MAX_BODY:
                self._close_conn()
                self._err(413, "too_large", "본문이 너무 크다(최대 %d바이트)" % MAX_BODY)
                return 413, board
            body = self.rfile.read(int(n))
            headers["Content-Type"] = self.headers.get("Content-Type", "application/json")
        st, ctype, data = gw.upstream(method, path, headers, body)
        if st in (401, 403) and kind != "health":
            gw.limiter.fail(ip)
        self._send(st, data, ctype)
        return st, board

    def _close_conn(self):
        self.close_connection = True

    def _log(self, ip, method, path, board, status, t0):
        log.info("%s %s %s board=%s %s %.0fms", ip, method, path, board or "-", status, (time.monotonic() - t0) * 1000)


def _isnum(v):
    try:
        float(v)
        return True
    except ValueError:
        return False


def setup_logging():
    path = os.environ.get("BOARD_MAIL_GW_LOG") or os.path.join(
        os.environ.get("BOARD_MAIL_LOG_DIR") or os.path.expanduser("~/Library/Logs/board-mail"), "gateway.log")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    h = logging.handlers.WatchedFileHandler(path, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    log.addHandler(h)
    log.setLevel(logging.INFO)


def main():
    setup_logging()
    srv = Gateway(("127.0.0.1", PORT), upstream_url())
    log.info("게이트웨이 시작 127.0.0.1:%d → %s:%d", PORT, srv.up_host, srv.up_port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
