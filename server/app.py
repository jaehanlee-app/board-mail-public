#!/usr/bin/env python3
"""board-mail HTTP API 서버 (계약 API.md v1, 경로 접두어 /v0/).

실행:  python3 -m server.app [--host 127.0.0.1] [--port 8787] [--db PATH] [--web-dir DIR]
                            [--log-file PATH] [--ntfy-config FILE]
환경:  BOARD_MAIL_DB, BOARD_MAIL_HOST, BOARD_MAIL_PORT, BOARD_MAIL_WEB_DIR,
       BOARD_MAIL_LOG, BOARD_MAIL_NTFY_CONFIG, BOARD_MAIL_PAGE_BYTES
"""
import argparse
import json
import logging
import logging.handlers
import mimetypes
import os
import pathlib
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from server import API_VERSION, SERVER_VERSION, letterfmt, notify, store as store_mod  # noqa: E402
from server.metrics import Metrics  # noqa: E402
from server.store import Store, StoreError  # noqa: E402

MAX_BODY = 8 * 1024 * 1024          # 요청 본문 상한. JSON 이 한글을 \uXXXX(6바이트)로, 제어 문자를 \u0001 로 써도 body_md 1MB 가 들어간다
DRAIN_MAX = 16 * 1024 * 1024        # 너무 큰 본문도 이만큼은 읽어 버리고 413 을 돌려준다(그 위는 연결을 끊는다)
MAX_BODY_MD = 1024 * 1024           # 편지 본문(body_md) 상한, UTF-8 바이트
MAX_LIMIT = 500
DEFAULT_LIMIT = 100
MAX_WAIT = 30.0
MAX_BATCH = 200
IDLE_TIMEOUT = 75          # 초 — 요청 사이 유휴·느린 요청 읽기 상한. MAX_WAIT 보다 커야 한다
PAGE_BYTES = int(os.environ.get("BOARD_MAIL_PAGE_BYTES", str(8 * 1024 * 1024)))
STARTED = time.time()

log = logging.getLogger("board-mail")


def _int(v, default, name):
    if v is None or v == "":
        return default
    try:
        n = int(v)
    except ValueError:
        raise StoreError(400, "bad_request", "%s 는 정수여야 한다" % name)
    if n < 0:
        raise StoreError(400, "bad_request", "%s 는 0 이상" % name)
    return n


def _float(v, default, name):
    if v is None or v == "":
        return default
    try:
        n = float(v)
    except ValueError:
        raise StoreError(400, "bad_request", "%s 는 수여야 한다" % name)
    if n != n or n < 0:
        raise StoreError(400, "bad_request", "%s 는 0 이상" % name)
    return n


def _bool(v):
    return str(v).lower() in ("1", "true", "yes", "on")


# 경로 표: (메서드, 조각들, 처리기 이름, metrics 경로 이름). "*" 는 한 조각을 인자로 받는다.
ROUTES = [
    ("GET", ("health",), "h_health", "/v0/health"),
    ("GET", ("metrics",), "h_metrics", "/v0/metrics"),
    ("GET", ("boards",), "h_boards", "/v0/boards"),
    ("GET", ("boards", "*"), "h_board_one", "/v0/boards/{b}"),
    ("GET", ("boards", "*", "letters"), "h_board_letters", "/v0/boards/{b}/letters"),
    ("POST", ("boards", "*", "ack"), "h_board_ack", "/v0/boards/{b}/ack"),
    ("GET", ("letters",), "h_all_letters", "/v0/letters"),
    ("POST", ("letters",), "h_post_letter", "/v0/letters"),
    ("POST", ("letters", "batch"), "h_post_batch", "/v0/letters/batch"),
    ("GET", ("letters", "*"), "h_get_letter", "/v0/letters/{id}"),
    ("GET", ("letters", "*", "md"), "h_get_letter_md", "/v0/letters/{id}/md"),
    ("POST", ("letters", "*", "ack"), "h_ack", "/v0/letters/{id}/ack"),
    ("POST", ("letters", "*", "status"), "h_status", "/v0/letters/{id}/status"),
    ("GET", ("export",), "h_export", "/v0/export"),
    ("GET", ("admin", "stats"), "h_admin_stats", "/v0/admin/stats"),
    ("GET", ("admin", "waiting"), "h_admin_waiting", "/v0/admin/waiting"),
    ("GET", ("admin", "boards"), "h_admin_boards", "/v0/admin/boards"),
    ("POST", ("admin", "boards"), "h_admin_board_create", "/v0/admin/boards"),
    ("POST", ("admin", "boards", "meta"), "h_admin_boards_meta", "/v0/admin/boards/meta"),
    ("GET", ("admin", "shadows"), "h_admin_shadows", "/v0/admin/shadows"),
    ("POST", ("admin", "shadows"), "h_admin_shadows_set", "/v0/admin/shadows"),
    ("POST", ("admin", "shadows", "delete"), "h_admin_shadows_delete", "/v0/admin/shadows/delete"),
    ("GET", ("admin", "boards", "*"), "h_admin_board_get", "/v0/admin/boards/{b}"),
    ("DELETE", ("admin", "boards", "*"), "h_admin_board_delete", "/v0/admin/boards/{b}"),
    ("POST", ("admin", "boards", "*", "delete"), "h_admin_board_delete", "/v0/admin/boards/{b}"),
    ("GET", ("admin", "tokens"), "h_admin_tokens", "/v0/admin/tokens"),
    ("POST", ("admin", "tokens"), "h_admin_token_issue", "/v0/admin/tokens"),
    ("DELETE", ("admin", "tokens", "*"), "h_admin_token_revoke", "/v0/admin/tokens/{id}"),
    ("POST", ("admin", "tokens", "*", "revoke"), "h_admin_token_revoke", "/v0/admin/tokens/{id}"),
]
TOP_ROUTES = {"healthz": ("h_healthz", "/healthz"), "metrics": ("h_metrics", "/metrics")}


class Handler(BaseHTTPRequestHandler):
    server_version = "board-mail/" + SERVER_VERSION
    protocol_version = "HTTP/1.1"
    # 부하 시험: 응답 머리와 본문을 send() 두 번으로 보내서, keep-alive 연결의 두 번째 요청부터
    # Nagle + 지연 ACK 로 **매번 ~40ms** 가 붙었다(ack p50 44ms). 폰 웹(브라우저)은 keep-alive 다.
    disable_nagle_algorithm = True
    # 머리를 반쯤 보내고 멈춘 연결·끊긴 유휴 연결이 스레드를 영영 붙잡지 않게(긴 폴링 30초보다 길게)
    timeout = IDLE_TIMEOUT

    # --- 응답 도우미 ---------------------------------------------------------
    @property
    def store(self):
        return self.server.store

    def log_message(self, fmt, *args):
        # BaseHTTPRequestHandler 의 기본 접근 로그는 끄고, _dispatch 가 한 줄씩 남긴다.
        pass

    def log_error(self, fmt, *args):
        log.warning("http: " + fmt, *args)

    def send_response(self, code, message=None):
        self._status = code
        super().send_response(code, message)

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")

    def send_bytes(self, status, data, ctype):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        if getattr(self, "_close_after", False):
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_json(self, status, obj):
        self.send_bytes(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8")

    def send_error_json(self, status, code, message):
        self.send_json(status, {"error": code, "message": message})

    def read_body(self):
        """본문을 읽는다. 읽지 못하면 연결을 닫게 표시한다(남은 바이트가 다음 요청으로 섞이지 않게)."""
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            self._close_after = True
            raise StoreError(411, "length_required", "Content-Length 가 필요하다(chunked 미지원)")
        raw_n = self.headers.get("Content-Length")
        try:
            n = int(raw_n or 0)
            if n < 0:
                raise ValueError
        except ValueError:
            self._close_after = True
            raise StoreError(400, "bad_request", "Content-Length 가 잘못됐다")
        if n > MAX_BODY:
            if n <= DRAIN_MAX:                  # 읽어 버려야 클라이언트가 413 응답을 받는다
                left = n
                while left > 0:
                    chunk = self.rfile.read(min(left, 65536))
                    if not chunk:
                        break
                    left -= len(chunk)
            else:
                self._close_after = True
            raise StoreError(413, "too_large", "요청 본문이 %dMB 를 넘는다" % (MAX_BODY // 1048576))
        raw = b""
        while len(raw) < n:
            chunk = self.rfile.read(n - len(raw))
            if not chunk:
                self._close_after = True
                raise StoreError(400, "bad_request", "본문이 Content-Length 보다 짧다")
            raw += chunk
        return raw

    def parse_json(self, raw):
        if not raw.strip():
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError, MemoryError):
            raise StoreError(400, "bad_json", "JSON 을 읽을 수 없다")

    def principal(self, required=True):
        h = self.headers.get("Authorization", "")
        tok = h[7:].strip() if h[:7].lower() == "bearer " else ""
        try:
            p = self.store.auth(tok)
        except UnicodeError:
            p = None
        if p is None and required:
            raise StoreError(401, "unauthorized", "유효한 Bearer 토큰이 필요하다")
        return p

    def admin(self):
        p = self.principal()
        if not p["admin"]:
            raise StoreError(403, "forbidden", "관리자 토큰이 필요하다")
        return p

    # --- 분기 ---------------------------------------------------------------
    def do_OPTIONS(self):
        self._dispatch("OPTIONS")

    def _options(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        self._dispatch("GET")

    def do_HEAD(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def _dispatch(self, method):
        t0 = time.monotonic()
        self._status = 0
        self._close_after = False
        self._route_name = "other"
        self._body = {}
        url = urllib.parse.urlsplit(self.path)
        try:
            q = dict(urllib.parse.parse_qsl(url.query, keep_blank_values=True))
            parts = [urllib.parse.unquote(p) for p in url.path.split("/") if p]
            # 본문은 메서드와 상관없이 먼저 비운다 — GET 에 본문이 붙어 와도 그 바이트가 다음 요청으로
            # 읽히지 않게(검토 2: GET + Content-Length 로 응답이 두 개 나갔다)
            self._raw = self.read_body()
            if method == "OPTIONS":
                self._route_name = "options"
                self._options()
                return
            handler, args = self._route(method, parts)
            if handler is None:
                if method == "GET" and self._static(url.path):
                    self._route_name = "static"
                    return
                raise StoreError(404, "not_found", "경로가 없다: %s %s" % (method, url.path))
            if method in ("POST", "DELETE"):
                self._body = self.parse_json(self._raw)
            handler(q, *args)
        except StoreError as e:
            self.send_error_json(e.status, e.code, e.message)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception:  # pragma: no cover — 마지막 안전망
            log.exception("처리 중 오류: %s %s", method, url.path)
            try:
                self.send_error_json(500, "internal", "서버 내부 오류")
            except OSError:
                self.close_connection = True
        finally:
            self.store.release()
            dt = time.monotonic() - t0
            route = self._route_name
            if route == "/v0/boards/{b}/letters" and q_wait(self.path):
                route += "?wait"
            self.server.metrics.observe(method if self.command != "HEAD" else "HEAD", route,
                                        self._status, dt)
            if self.server.access_log:
                # 토큰은 머리에만 있다 — 경로·상태·시간만 남긴다
                self.server.access_log.info("%s %s %s %d %.1fms", self.address_string(),
                                            self.command, self.path[:300], self._status, dt * 1000)

    def _route(self, method, p):
        if len(p) == 1 and p[0] in TOP_ROUTES and method == "GET":
            name, rname = TOP_ROUTES[p[0]]
            self._route_name = rname
            return getattr(self, name), ()
        if len(p) < 2 or p[0] != API_VERSION:
            return None, ()
        p = p[1:]
        for m, pat, name, rname in ROUTES:
            if m != method or len(pat) != len(p):
                continue
            args = []
            for want, got in zip(pat, p):
                if want == "*":
                    args.append(got)
                elif want != got:
                    break
            else:
                self._route_name = rname
                return getattr(self, name), tuple(args)
        return None, ()

    # --- 정적 파일(폰 웹) ----------------------------------------------------
    def _static(self, path):
        root = self.server.web_dir
        if not root:
            return False
        rel = urllib.parse.unquote(path).lstrip("/")
        if rel == "web" or rel.startswith("web/"):     # 폰 웹은 /web/ 아래로도 연다
            rel = rel[4:]
        rel = rel or "index.html"
        target = (root / rel).resolve()
        if root not in target.parents and target != root:
            return False
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            return False
        if path.rstrip("/") == "/web" and not path.endswith("/"):
            self.send_response(301)                   # 상대 경로(app.js 등)가 맞게 풀리도록
            self.send_header("Location", "/web/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return True
        data = target.read_bytes()
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)
        return True

    # --- 상태 ----------------------------------------------------------------
    def h_health(self, q):
        c = self.store.counts()
        self.send_json(200, {
            "ok": True, "api": API_VERSION, "contract": "v1", "version": SERVER_VERSION,
            "schema_version": self.store.schema_version(),
            "time": store_mod.iso(store_mod.now()),
            "uptime_s": int(time.time() - STARTED),
            "letters": c["letters"], "acks": c["acks"],
            "waiting": self.store.notifier.waiting,
            "push": self.server.push.status() if self.server.push else {"enabled": False},
            "cursor": str(self.store.max_seq()),
        })

    def h_healthz(self, q):
        try:
            self.store.conn.execute("SELECT 1 FROM letters LIMIT 1").fetchall()
            self.send_bytes(200, b"ok\n", "text/plain; charset=utf-8")
        except Exception as e:  # DB 를 못 읽으면 503
            self.send_bytes(503, ("db: %s\n" % e).encode("utf-8"), "text/plain; charset=utf-8")

    def h_metrics(self, q):
        st = self.store
        c = st.counts()
        g = {
            "uptime_seconds": ("프로세스 가동 시간", int(time.time() - STARTED)),
            "letters": ("편지 수", c["letters"]),
            "acks": ("수신 확인 수", c["acks"]),
            "tokens_active": ("유효 토큰 수", c["tokens"]),
            "cursor": ("가장 큰 편지 seq", st.max_seq()),
            "longpoll_waiting": ("긴 폴링으로 기다리는 요청", st.notifier.waiting),
            "schema_version": ("DB 스키마 판", st.schema_version()),
        }
        try:
            g["db_bytes"] = ("DB 파일 크기(WAL 포함)", sum(
                os.path.getsize(st.path + s) for s in ("", "-wal") if os.path.exists(st.path + s)))
        except OSError:
            pass
        if self.server.push:
            ps = self.server.push.status()
            g["push_sent"] = ("푸시 보냄", ps["sent"])
            g["push_failed"] = ("푸시 실패", ps["failed"])
        self.send_bytes(200, self.server.metrics.render(g).encode("utf-8"),
                        "text/plain; version=0.0.4; charset=utf-8")

    # --- 게시판 -------------------------------------------------------------
    def _board_entry(self, b, reader=None, stats=True):
        e = {"address": b["address"], "url": b["url"], "label": b.get("label", ""),
             "registered": b.get("registered", True)}
        e.update(self.store.meta_of(self.store.board_meta_map(), b["address"]))
        if b.get("deleted_at"):
            e["deleted_at"] = b["deleted_at"]
        if stats:
            s = self.store.board_stats(b["address"], reader)
            e.update(unread=s["unread"], letters=s["letters"], open=s["open"],
                     last_activity=s["last_activity"])
        return e

    def h_boards(self, q):
        p = self.principal()
        stats = q.get("stats", "1") != "0"
        if p["admin"]:
            reader = q.get("reader") or None
            boards = self.store.list_boards(include_deleted=_bool(q.get("deleted")),
                                            with_user=_bool(q.get("user")))
        else:
            reader = None
            info = self.store.board_info(p["address"])
            boards = [{"address": p["address"], "url": store_mod.addr_to_url(p["address"]),
                       "label": info["label"] if info else "", "registered": bool(info)}]
        self.send_json(200, {"boards": [self._board_entry(b, reader, stats) for b in boards]})

    def h_board_one(self, q, b):
        board = store_mod.addr_from_url(b)
        p = self.principal()
        if not p["admin"] and p["address"] != board:
            raise StoreError(403, "forbidden", "이 토큰으로는 %s 게시판을 볼 수 없다" % board)
        info = self.store.board_info(board) or {}
        reader = (q.get("reader") or None) if p["admin"] else None
        out = {"address": board, "url": store_mod.addr_to_url(board),
               "label": info.get("label", ""), "registered": bool(info),
               "deleted_at": info.get("deleted_at")}
        out.update(self.store.meta_of(self.store.board_meta_map(), board))
        out.update(self.store.board_stats(board, reader))
        self.send_json(200, out)

    def _limit(self, q):
        return min(_int(q.get("limit"), DEFAULT_LIMIT, "limit"), MAX_LIMIT) or DEFAULT_LIMIT

    def _status_param(self, q):
        s = q.get("status") or None
        if s is not None and not store_mod.STATUS_RE.match(s):
            raise StoreError(400, "bad_request", "status 형식이 잘못됐다")
        return s

    def h_board_letters(self, q, b):
        board = store_mod.addr_from_url(b)
        p = self.principal()
        if not p["admin"] and p["address"] != board:
            raise StoreError(403, "forbidden", "이 토큰으로는 %s 게시판을 볼 수 없다" % board)
        since = _int(q.get("since"), 0, "since")
        state = q.get("state") or "all"
        if state not in ("all", "unread"):
            raise StoreError(400, "bad_request", "state 는 all 또는 unread")
        limit = self._limit(q)
        status = self._status_param(q)
        reader = q.get("reader") or None
        if reader and not p["admin"] and reader != board:
            raise StoreError(403, "forbidden", "reader 는 관리자만 바꾼다")
        wait = min(_float(q.get("wait"), 0.0, "wait"), MAX_WAIT)       # 소수 허용(통합 F)

        def fetch():
            return self.store.board_letters(board, since, state == "unread", limit + 1, reader,
                                            status=status, max_bytes=PAGE_BYTES)
        seen = self.store.max_seq()      # 조회 **전에** 읽어야 그 사이 온 편지를 놓치지 않는다
        if since > seen:
            # 커서가 서버보다 앞 — 새 DB·seq-floor 없는 복원 뒤. 빈 답을 주면 감시가 영영 조용히 놓친다(통합 F 검토)
            self.send_json(409, {"error": "cursor_ahead", "cursor": str(seen),
                                 "message": "since(%d)가 서버 마지막 커서(%d)보다 크다 — 커서를 버리고 처음부터"
                                            % (since, seen)})
            return
        letters = fetch()
        if not letters and wait > 0:
            self.store.release()         # 기다리는 동안 DB 연결(fd 2개)을 쥐지 않는다 — 80명 × ulimit 256(통합 F)
            deadline = time.monotonic() + wait
            while not letters:
                left = deadline - time.monotonic()
                if left <= 0 or not self.store.wait_for_board(board, seen, left):
                    break
                seen = self.store.max_seq()
                letters = fetch()
                self.store.release()
        self._send_page({"board": board}, letters, since, limit)

    def _cursor_ahead(self, since):
        """since 가 서버 마지막 커서보다 크면 409 cursor_ahead 를 보내고 True (새 DB·복원 뒤, 통합 F)."""
        seen = self.store.max_seq()
        if since <= seen:
            return False
        self.send_json(409, {"error": "cursor_ahead", "cursor": str(seen),
                             "message": "since(%d)가 서버 마지막 커서(%d)보다 크다 — 커서를 버리고 처음부터"
                                        % (since, seen)})
        return True

    def _send_page(self, head, letters, since, limit, items=None):
        # 호출 쪽은 limit+1 통을 읽는다 → 넘치면 다음 쪽이 있다. 마지막 쪽이 꽉 차도 false(통합 F 검토)
        has_more = len(letters) > limit or self.store.truncated()
        letters = letters[:limit]
        if items is not None:
            items = items[:limit]
        next_cursor = letters[-1]["seq"] if letters else since
        out = dict(head)
        out.update(letters=items if items is not None else letters,
                   next_cursor=str(next_cursor), has_more=has_more)
        self.send_json(200, out)

    def h_board_ack(self, q, b):
        """한꺼번에 확인: {"ids": [...]} 또는 {"until": "<커서>"} (그때까지 안 읽은 것 전부)."""
        board = store_mod.addr_from_url(b)
        p = self.principal()
        body = self._body if isinstance(self._body, dict) else {}
        if p["admin"]:
            reader = body.get("as") or store_mod.USER
            if reader not in (store_mod.USER, board):
                store_mod._check_addr(reader, "as", allow_stem=False)
        else:
            if p["address"] != board:
                raise StoreError(403, "forbidden", "자기 게시판만 확인할 수 있다")
            reader = board
            if body.get("as") not in (None, board):
                raise StoreError(403, "forbidden", "자기 이름으로만 확인할 수 있다")
        until = body.get("until")
        if until is not None:
            until = _int(str(until), 0, "until")
        if body.get("ids") is None and until is None:
            raise StoreError(400, "bad_request", "ids 또는 until 이 필요하다")
        self.send_json(200, self.store.ack_many(board, reader, ids=body.get("ids"), until=until))

    # --- 편지 ---------------------------------------------------------------
    def _check_body_size(self, data):
        if isinstance(data, dict) and isinstance(data.get("body_md"), str) \
                and len(data["body_md"].encode("utf-8")) > MAX_BODY_MD:
            raise StoreError(413, "too_large", "body_md 가 1MB 를 넘는다")

    def h_post_letter(self, q):
        p = self.principal()
        self._check_body_size(self._body)
        summary, created = self.store.post_letter(self._body, p)
        out = {"id": summary["id"], "created_at": summary["created_at"],
               "masked_count": summary["masked_count"], "duplicate": not created,
               "cursor": str(summary["seq"])}
        if summary.get("acked_for"):
            out["acked_for"] = summary["acked_for"]
        if summary.get("redirected"):
            out["redirected"] = summary["redirected"]      # {쓴 주소: 실제 배달된 주소}
        self.send_json(201 if created else 200, out)

    def h_post_batch(self, q):
        """여러 통을 한 요청으로. 한 통씩 따로 저장한다(한 통 실패가 나머지를 막지 않는다)."""
        p = self.principal()
        body = self._body if isinstance(self._body, dict) else {}
        letters = body.get("letters")
        if not isinstance(letters, list) or not letters:
            raise StoreError(400, "bad_request", "letters 는 비지 않은 목록")
        if len(letters) > MAX_BATCH:
            raise StoreError(400, "bad_request", "한 번에 %d통까지" % MAX_BATCH)
        results, n_new, n_dup, n_err = [], 0, 0, 0
        for i, data in enumerate(letters):
            try:
                self._check_body_size(data)
                s, created = self.store.post_letter(data, p)
                results.append({"index": i, "id": s["id"], "created_at": s["created_at"],
                                "masked_count": s["masked_count"], "duplicate": not created,
                                "cursor": str(s["seq"]), "status": 201 if created else 200})
                n_new += created
                n_dup += not created
            except StoreError as e:
                n_err += 1
                results.append({"index": i, "status": e.status, "error": e.code,
                                "message": e.message,
                                "id": data.get("id") if isinstance(data, dict) else None})
            except Exception as e:     # 한 통의 뜻밖 오류가 앞 통들을 저장한 채 500 이 되면 재시도가 중복을 만든다(검토 1)
                log.exception("일괄 올리기 %d번째 오류", i)
                n_err += 1
                results.append({"index": i, "status": 500, "error": "internal", "message": str(e)[:200],
                                "id": data.get("id") if isinstance(data, dict) else None})
        self.send_json(200, {"created": n_new, "duplicates": n_dup, "errors": n_err,
                             "results": results})

    def h_all_letters(self, q):
        self.admin()
        since = _int(q.get("since"), 0, "since")
        limit = self._limit(q)
        if self._cursor_ahead(since):
            return
        letters = self.store.all_letters(since, limit + 1, status=self._status_param(q),
                                         max_bytes=PAGE_BYTES)
        self._send_page({}, letters, since, limit)

    def _readable_letter(self, lid):
        p = self.principal()
        letter = self.store.get_letter(lid)
        if letter is None:
            raise StoreError(404, "not_found", "편지가 없다")
        if not p["admin"] and letter["from"] != p["address"] \
                and not store_mod.is_recipient(letter, p["address"]) \
                and not self.store.is_shadow(letter["seq"], p["address"]):
            raise StoreError(403, "forbidden", "이 편지의 발신·수신 게시판이 아니다")
        return p, letter

    def h_get_letter(self, q, lid):
        _, letter = self._readable_letter(lid)
        letter["status_history"] = self.store.status_history(lid)
        self.send_json(200, letter)

    def h_get_letter_md(self, q, lid):
        _, letter = self._readable_letter(lid)
        self.send_bytes(200, letterfmt.to_markdown(letter).encode("utf-8"),
                        "text/markdown; charset=utf-8")

    def h_ack(self, q, lid):
        p = self.principal()
        body = self._body if isinstance(self._body, dict) else {}
        if p["admin"]:
            board = body.get("board") or store_mod.USER
            if board != store_mod.USER:
                store_mod._check_addr(board, "board", allow_stem=False)
        else:
            board = p["address"]
            if body.get("board") not in (None, board):
                raise StoreError(403, "forbidden", "자기 게시판으로만 확인할 수 있다")
        letter = self.store.letter_brief(lid)       # 편지 전체가 아니라 수신 판정에 드는 것만
        if letter is None:
            raise StoreError(404, "not_found", "편지가 없다")
        if not p["admin"] and not store_mod.is_recipient(letter, board) \
                and not self.store.is_shadow(letter["seq"], board):
            raise StoreError(403, "forbidden", "이 편지의 수신 게시판이 아니다")
        acked_at, created = self.store.ack(lid, board, seq=letter["seq"])
        self.send_json(200, {"id": lid, "board": board, "acked_at": acked_at,
                             "created_at": letter["created_at"], "acked": True,
                             "already": not created})

    def h_status(self, q, lid):
        """편지 상태 바꾸기 {"status": "done"}. 관리자·보낸 게시판·받는 게시판."""
        p, letter = self._readable_letter(lid)
        if not p["admin"] and letter["from"] != p["address"] and not store_mod.is_recipient(letter, p["address"]):
            raise StoreError(403, "forbidden", "복사본(그림자) 게시판은 편지 상태를 바꾸지 못한다")
        body = self._body if isinstance(self._body, dict) else {}
        by = (body.get("by") or store_mod.USER) if p["admin"] else p["address"]
        if not isinstance(by, str):
            raise StoreError(400, "bad_request", "by 는 문자열")
        self.send_json(200, self.store.set_status(lid, body.get("status"), by))

    def h_export(self, q):
        self.admin()
        since = _int(q.get("since"), 0, "since")
        limit = self._limit(q)
        if self._cursor_ahead(since):
            return
        letters = self.store.all_letters(since, limit + 1, max_bytes=PAGE_BYTES)[:limit + 1]
        items = [{"id": l["id"], "seq": l["seq"], "filename": letterfmt.filename(l),
                  "created_at": l["created_at"], "masked_count": l["masked_count"],
                  "status": l["status"], "markdown": letterfmt.to_markdown(l)} for l in letters]
        self._send_page({}, letters, since, limit, items=items)

    # --- 관리 (/v0/admin) ------------------------------------------------------
    def h_admin_stats(self, q):
        self.admin()
        st = self.store
        boards = st.list_boards()
        out = st.global_stats()
        out["per_board"] = [dict(address=b["address"], registered=b["registered"],
                                 **st.board_stats(b["address"])) for b in boards]
        out["recent"] = st.recent_activity(_int(q.get("recent"), 20, "recent"))
        out["requests"] = self.server.metrics.summary()
        out["waiting"] = st.notifier.waiting
        out["push"] = self.server.push.status() if self.server.push else {"enabled": False}
        self.send_json(200, out)

    def h_admin_waiting(self, q):
        self.admin()
        nt = self.store.notifier
        self.send_json(200, {"now": store_mod.iso(store_mod.now()), "boards": nt.waiting_by_board()})

    def h_admin_boards(self, q):
        self.admin()
        boards = self.store.list_boards(include_deleted=_bool(q.get("deleted")),
                                        discovered=q.get("discovered", "1") != "0")
        out = []
        for b in boards:
            e = dict(b)
            e.update(self.store.board_stats(b["address"]))
            out.append(e)
        self.send_json(200, {"boards": out})

    def h_admin_board_create(self, q):
        self.admin()
        body = self._body if isinstance(self._body, dict) else {}
        addr = body.get("address")
        if not isinstance(addr, str):
            raise StoreError(400, "bad_request", "address 가 필요하다")
        info, created = self.store.create_board(addr, body.get("label") or "",
                                                backfill=bool(body.get("backfill")),
                                                from_now=bool(body.get("from_now")))
        out = dict(info, created=created)
        if body.get("token"):
            t = self.store.issue_token(addr, label=body.get("token_label") or body.get("label") or "")
            out["token"] = {"id": t["id"], "token": t["token"]}
        self.send_json(201 if created else 200, out)

    def h_admin_boards_meta(self, q):
        """조직 정보(team·lead·display_name) 통째로 교체: {"entries": [{"address", "team", "lead", "display_name"}]}"""
        self.admin()
        body = self._body if isinstance(self._body, dict) else {}
        self.send_json(200, {"count": self.store.set_board_meta(body.get("entries"))})

    def h_admin_shadows(self, q):
        """병존 시범 복사 배달표 보기."""
        self.admin()
        self.send_json(200, {"shadows": self.store.list_shadows()})

    def h_admin_shadows_set(self, q):
        """복사 배달표 올리기: {"entries": [{"source", "shadow"?, "hours"?}], "hours"?}. shadow 기본 `<source>-codex`, 기한 기본 48시간."""
        self.admin()
        body = self._body if isinstance(self._body, dict) else {}
        self.send_json(200, {"count": self.store.set_shadows(body.get("entries"), body.get("hours", 48))})

    def h_admin_shadows_delete(self, q):
        """복사 배달표에서 빼기: {"sources": [...]} (비우면 전부)."""
        self.admin()
        body = self._body if isinstance(self._body, dict) else {}
        self.send_json(200, {"deleted": self.store.delete_shadows(body.get("sources"))})

    def h_admin_board_get(self, q, b):
        self.h_board_one(q, b)

    def h_admin_board_delete(self, q, b):
        self.admin()
        board = store_mod.addr_from_url(b)
        removed, n_tok = self.store.delete_board(board)
        if not removed and self.store.board_info(board) is None:
            raise StoreError(404, "not_found", "등록된 게시판이 아니다")
        self.send_json(200, {"address": board, "deleted": removed, "tokens_revoked": n_tok})

    def h_admin_tokens(self, q):
        self.admin()
        rows = self.store.list_tokens()
        if not _bool(q.get("revoked", "1")):
            rows = [r for r in rows if not r["revoked_at"]]
        if q.get("address"):
            rows = [r for r in rows if r["address"] == q["address"]]
        self.send_json(200, {"tokens": rows})

    def h_admin_token_issue(self, q):
        self.admin()
        body = self._body if isinstance(self._body, dict) else {}
        t = self.store.issue_token(body.get("address"), admin=bool(body.get("admin")),
                                   label=body.get("label") or "")
        self.send_json(201, t)

    def h_admin_token_revoke(self, q, tid):
        self.admin()
        tid = _int(tid, 0, "id")
        ok = self.store.revoke_token(tid)
        if not ok and not any(t["id"] == tid for t in self.store.list_tokens()):
            raise StoreError(404, "not_found", "토큰이 없다")
        self.send_json(200, {"id": tid, "revoked": ok})


def q_wait(path):
    i = path.find("?")
    return i >= 0 and "wait=" in path[i:] and "wait=0" not in path[i:]


class BoardServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 256           # 80세션이 한꺼번에 다시 붙어도 받는다

    def server_bind(self):
        # HTTPServer.server_bind 는 socket.getfqdn() 으로 역DNS 를 묻는다 — macOS 에서 DNS 가 늦으면
        # 30초 넘게 멈춰 기동이 안 됐다(CI macOS 실측, faulthandler 스택). 이름은 안 쓰므로 묻지 않는다(통합 F).
        import socketserver
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host
        self.server_port = port

    def __init__(self, addr, store, web_dir=None, quiet=False, push=None, access_log=None):
        super().__init__(addr, Handler)
        self.store = store
        self.push = push
        if push is not None:
            store.listeners.append(push)
        self.quiet = quiet
        self.web_dir = pathlib.Path(web_dir).resolve() if web_dir else None
        self.metrics = Metrics()
        self.access_log = access_log

    def handle_error(self, request, client_address):
        log.exception("연결 처리 오류 %s", client_address)


def setup_logging(log_file=None, max_mb=10, backups=7, quiet=False):
    """오류·시작 로그(board-mail)와 접근 로그(board-mail.access)를 준비한다.

    log_file 을 주면 크기 회전(RotatingFileHandler, max_mb × backups). 없으면 표준오류(quiet 면 접근 로그 끔)."""
    root = logging.getLogger("board-mail")
    root.setLevel(logging.INFO)
    for h in list(root.handlers):
        root.removeHandler(h)
        h.close()
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    if log_file:
        pathlib.Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        h = logging.handlers.RotatingFileHandler(log_file, maxBytes=int(max_mb * 1048576),
                                                 backupCount=backups, encoding="utf-8")
    else:
        h = logging.StreamHandler(sys.stderr)
    h.setFormatter(fmt)
    root.addHandler(h)
    root.propagate = False
    access = logging.getLogger("board-mail.access")
    access.disabled = bool(quiet and not log_file)
    return access if not access.disabled else None


def make_server(host="127.0.0.1", port=8787, db=None, web_dir=None, quiet=False,
                ntfy_config=None, access_log=None):
    push = notify.NtfyNotifier(notify.load_config(ntfy_config)) if ntfy_config else None
    return BoardServer((host, port), Store(db), web_dir=web_dir, quiet=quiet, push=push,
                       access_log=access_log)


_LOCK_FH = None


def _hold_server_lock(db_path):
    """떠 있는 동안 `<DB>.server.lock` 에 flock 을 쥔다 — 복원(server.backup restore)이 서버를 켠 채 돌지 않게(통합 F)."""
    global _LOCK_FH
    try:
        import fcntl
        from server.backup import server_lock_path
        _LOCK_FH = open(server_lock_path(db_path), "a+")
        fcntl.flock(_LOCK_FH.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        _LOCK_FH.seek(0)
        _LOCK_FH.truncate()
        _LOCK_FH.write("%d\n" % os.getpid())
        _LOCK_FH.flush()
    except ImportError:
        pass                                   # Windows
    except OSError:
        print("⚠️ 같은 DB 로 다른 서버가 이미 떠 있다: %s" % db_path, file=sys.stderr, flush=True)


def _raise_nofile(want=4096):
    """열린 파일 상한(soft)을 올린다 — macOS 기본 256 이면 긴 폴링 80개 + 폰 + DB 로 바닥난다(통합 F 검토)."""
    try:
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        cap = want if hard == resource.RLIM_INFINITY else min(want, hard)
        if soft != resource.RLIM_INFINITY and soft < cap:
            resource.setrlimit(resource.RLIMIT_NOFILE, (cap, hard))
    except (ImportError, ValueError, OSError):
        pass


def main(argv=None):
    default_web = pathlib.Path(__file__).resolve().parents[1] / "web"
    ap = argparse.ArgumentParser(description="board-mail API 서버 (계약 v1, 경로 /v0/)")
    ap.add_argument("--host", default=os.environ.get("BOARD_MAIL_HOST", "127.0.0.1"),
                    help="듣는 주소 (Tailscale 이면 그 IP, 기본 127.0.0.1)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("BOARD_MAIL_PORT", "8787")))
    ap.add_argument("--db", default=None, help="SQLite 경로 (기본 BOARD_MAIL_DB 또는 server/data/)")
    ap.add_argument("--web-dir", default=os.environ.get("BOARD_MAIL_WEB_DIR")
                    or (str(default_web) if default_web.is_dir() else None),
                    help="폰 웹 정적 파일 폴더 (기본: 저장소 web/ 가 있으면 그것)")
    ap.add_argument("--tokens", default=None,
                    help='시작 때 등록할 토큰 JSON {"admin": "...", "boards": {"주소": "..."}} (시험용)')
    ap.add_argument("--ntfy-config", default=os.environ.get("BOARD_MAIL_NTFY_CONFIG"),
                    help="ntfy 푸시 설정 JSON (없으면 푸시 꺼짐) — server/notify.py 참고")
    ap.add_argument("--log-file", default=os.environ.get("BOARD_MAIL_LOG"),
                    help="접근·오류 로그 파일 (크기 회전). 없으면 표준오류")
    ap.add_argument("--log-max-mb", type=float, default=10, help="로그 한 파일 크기 상한 MB")
    ap.add_argument("--log-backups", type=int, default=7, help="남길 옛 로그 수")
    ap.add_argument("--quiet", action="store_true", help="접근 로그 끔(--log-file 이 없을 때)")
    a = ap.parse_args(argv)
    _raise_nofile()
    access = setup_logging(a.log_file, a.log_max_mb, a.log_backups, a.quiet)
    try:
        srv = make_server(a.host, a.port, a.db, a.web_dir, a.quiet, a.ntfy_config, access)
    except (OSError, ValueError, StoreError) as e:
        print("시작 실패: %s" % e, file=sys.stderr)
        return 2
    if srv.store.path != ":memory:":
        _hold_server_lock(srv.store.path)
    if a.tokens:
        n = srv.store.import_tokens_file(a.tokens)
        print("토큰 파일에서 %d 개 새로 등록" % n, flush=True)
    if srv.store.migration_backup:
        log.info("스키마를 올렸다 — 이전 DB 사본: %s", srv.store.migration_backup)
    msg = ("board-mail %s 서버 — http://%s:%d  DB=%s (스키마 v%d)  web=%s  push=%s  log=%s"
           % (SERVER_VERSION, a.host, srv.server_address[1], srv.store.path,
              srv.store.schema_version(), srv.web_dir,
              srv.push.cfg["server"] if srv.push else "꺼짐", a.log_file or "stderr"))
    print(msg, flush=True)
    log.info(msg)
    import signal
    import threading

    def on_term(signum, frame):
        # launchctl stop·kill 은 SIGTERM — 기본 동작(바로 끝)은 DB 연결을 안 닫아 `-shm` 이 남고
        # 백업 복원이 「쓰는 중」으로 막혔다(세션 G 훈련). 받던 요청을 끝내고 닫는다.
        log.info("신호 %d — 멈춘다", signum)
        threading.Thread(target=srv.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, on_term)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        if srv.push:
            srv.push.stop()
        srv.store.close()
        log.info("멈춤")
    return 0


if __name__ == "__main__":
    sys.exit(main())
