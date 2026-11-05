#!/usr/bin/env python3
"""board-mail HTTP API v0 서버.

실행:  python3 -m server.app [--host 127.0.0.1] [--port 8787] [--db PATH] [--web-dir DIR]
환경:  BOARD_MAIL_DB (DB 경로), BOARD_MAIL_HOST, BOARD_MAIL_PORT, BOARD_MAIL_WEB_DIR

계약은 저장소 루트 API.md 를 따른다.
"""
import argparse
import json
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
from server.store import Store, StoreError  # noqa: E402

MAX_BODY = 1024 * 1024
MAX_LIMIT = 500
DEFAULT_LIMIT = 100
MAX_WAIT = 30.0
IDLE_TIMEOUT = 75          # 초 — 요청 사이 유휴·느린 요청 읽기 상한. MAX_WAIT 보다 커야 한다
STARTED = time.time()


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
        if not getattr(self.server, "quiet", False):
            # 토큰은 헤더에만 있고 로그에는 경로만 남는다
            sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

    def send_json(self, status, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_error_json(self, status, code, message):
        self.send_json(status, {"error": code, "message": message})

    def read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise StoreError(413, "too_large", "본문이 1MB 를 넘는다")
        raw = self.rfile.read(n) if n else b""
        if not raw.strip():
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise StoreError(400, "bad_json", "JSON 을 읽을 수 없다")

    def principal(self, required=True):
        h = self.headers.get("Authorization", "")
        tok = h[7:].strip() if h[:7].lower() == "bearer " else ""
        p = self.store.auth(tok)
        if p is None and required:
            raise StoreError(401, "unauthorized", "유효한 Bearer 토큰이 필요하다")
        return p

    # --- 분기 ---------------------------------------------------------------
    def do_OPTIONS(self):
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

    def _dispatch(self, method):
        try:
            url = urllib.parse.urlsplit(self.path)
            q = dict(urllib.parse.parse_qsl(url.query, keep_blank_values=True))
            parts = [urllib.parse.unquote(p) for p in url.path.split("/") if p]
            if method == "POST" and self.command == "POST":
                # 본문을 먼저 비워야 keep-alive 연결이 꼬이지 않는다
                self._body = self.read_json()
            route = self._route(method, parts)
            if route is None:
                if method == "GET" and self._static(url.path):
                    return
                raise StoreError(404, "not_found", "경로가 없다: %s %s" % (method, url.path))
            route(q, *self._route_args)
        except StoreError as e:
            self.send_error_json(e.status, e.code, e.message)
        except BrokenPipeError:
            pass
        except Exception as e:  # pragma: no cover — 마지막 안전망
            self.log_message("오류: %r", e)
            self.send_error_json(500, "internal", "서버 내부 오류")
        finally:
            self.store.release()

    def _route(self, method, p):
        self._route_args = ()
        if len(p) < 2 or p[0] != API_VERSION:
            return None
        p = p[1:]
        if method == "GET":
            if p == ["health"]:
                return self.h_health
            if p == ["boards"]:
                return self.h_boards
            if p == ["export"]:
                return self.h_export
            if p == ["letters"]:
                return self.h_all_letters
            if len(p) == 3 and p[0] == "boards" and p[2] == "letters":
                self._route_args = (store_mod.addr_from_url(p[1]),)
                return self.h_board_letters
            if len(p) == 2 and p[0] == "letters":
                self._route_args = (p[1],)
                return self.h_get_letter
            if len(p) == 3 and p[0] == "letters" and p[2] == "md":
                self._route_args = (p[1],)
                return self.h_get_letter_md
        elif method == "POST":
            if p == ["letters"]:
                return self.h_post_letter
            if len(p) == 3 and p[0] == "letters" and p[2] == "ack":
                self._route_args = (p[1],)
                return self.h_ack
        return None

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

    # --- 처리기 --------------------------------------------------------------
    def h_health(self, q):
        c = self.store.counts()
        self.send_json(200, {
            "ok": True, "api": API_VERSION, "version": SERVER_VERSION,
            "time": store_mod.iso(store_mod.now()),
            "uptime_s": int(time.time() - STARTED),
            "letters": c["letters"], "acks": c["acks"],
            "waiting": self.store.notifier.waiting,
            "push": self.server.push.status() if self.server.push else {"enabled": False},
            "cursor": str(self.store.max_seq()),
        })

    def h_boards(self, q):
        p = self.principal()
        boards = self.store.boards() if p["admin"] else [p["address"]]
        self.send_json(200, {"boards": [{"address": a, "url": store_mod.addr_to_url(a)}
                                        for a in boards]})

    def h_post_letter(self, q):
        p = self.principal()
        summary, created = self.store.post_letter(self._body, p)
        out = {"id": summary["id"], "created_at": summary["created_at"],
               "masked_count": summary["masked_count"], "duplicate": not created,
               "cursor": str(summary["seq"])}
        self.send_json(201 if created else 200, out)

    def _limit(self, q):
        return min(_int(q.get("limit"), DEFAULT_LIMIT, "limit"), MAX_LIMIT) or DEFAULT_LIMIT

    def h_board_letters(self, q, board):
        p = self.principal()
        if not p["admin"] and p["address"] != board:
            raise StoreError(403, "forbidden", "이 토큰으로는 %s 게시판을 볼 수 없다" % board)
        since = _int(q.get("since"), 0, "since")
        state = q.get("state") or "all"
        if state not in ("all", "unread"):
            raise StoreError(400, "bad_request", "state 는 all 또는 unread")
        limit = self._limit(q)
        reader = q.get("reader") or None
        if reader and not p["admin"] and reader != board:
            raise StoreError(403, "forbidden", "reader 는 관리자만 바꾼다")
        wait = min(float(_int(q.get("wait"), 0, "wait")), MAX_WAIT)
        seen = self.store.max_seq()      # 조회 **전에** 읽어야 그 사이 온 편지를 놓치지 않는다
        letters = self.store.board_letters(board, since, state == "unread", limit, reader)
        if not letters and wait > 0:
            deadline = time.monotonic() + wait
            while not letters:
                left = deadline - time.monotonic()
                if left <= 0 or not self.store.wait_for_board(board, seen, left):
                    break
                seen = self.store.max_seq()
                letters = self.store.board_letters(board, since, state == "unread", limit,
                                                   reader)
        next_cursor = letters[-1]["seq"] if letters else since
        self.send_json(200, {"board": board, "letters": letters,
                             "next_cursor": str(next_cursor),
                             "has_more": len(letters) >= limit})

    def h_all_letters(self, q):
        p = self.principal()
        if not p["admin"]:
            raise StoreError(403, "forbidden", "관리자 토큰만 전체 목록을 본다")
        since = _int(q.get("since"), 0, "since")
        limit = self._limit(q)
        letters = self.store.all_letters(since, limit)
        next_cursor = letters[-1]["seq"] if letters else since
        self.send_json(200, {"letters": letters, "next_cursor": str(next_cursor),
                             "has_more": len(letters) >= limit})

    def _readable_letter(self, lid):
        p = self.principal()
        letter = self.store.get_letter(lid)
        if letter is None:
            raise StoreError(404, "not_found", "편지가 없다")
        if not p["admin"] and letter["from"] != p["address"] \
                and not store_mod.is_recipient(letter, p["address"]):
            raise StoreError(403, "forbidden", "이 편지의 발신·수신 게시판이 아니다")
        return letter

    def h_get_letter(self, q, lid):
        self.send_json(200, self._readable_letter(lid))

    def h_get_letter_md(self, q, lid):
        letter = self._readable_letter(lid)
        data = letterfmt.to_markdown(letter).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/markdown; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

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
        letter = self.store.get_letter(lid)
        if letter is None:
            raise StoreError(404, "not_found", "편지가 없다")
        if not p["admin"] and not store_mod.is_recipient(letter, board):
            raise StoreError(403, "forbidden", "이 편지의 수신 게시판이 아니다")
        acked_at, created = self.store.ack(lid, board)
        self.send_json(200, {"id": lid, "board": board, "acked_at": acked_at,
                             "created_at": letter["created_at"], "acked": True,
                             "already": not created})

    def h_export(self, q):
        p = self.principal()
        if not p["admin"]:
            raise StoreError(403, "forbidden", "내보내기는 관리자 토큰만")
        since = _int(q.get("since"), 0, "since")
        limit = self._limit(q)
        letters = self.store.all_letters(since, limit)
        items = [{"id": l["id"], "seq": l["seq"], "filename": letterfmt.filename(l),
                  "created_at": l["created_at"], "masked_count": l["masked_count"],
                  "markdown": letterfmt.to_markdown(l)} for l in letters]
        next_cursor = letters[-1]["seq"] if letters else since
        self.send_json(200, {"letters": items, "next_cursor": str(next_cursor),
                             "has_more": len(letters) >= limit})


class BoardServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 256           # 80세션이 한꺼번에 다시 붙어도 받는다

    def __init__(self, addr, store, web_dir=None, quiet=False, push=None):
        super().__init__(addr, Handler)
        self.store = store
        self.push = push
        if push is not None:
            store.listeners.append(push)
        self.quiet = quiet
        self.web_dir = pathlib.Path(web_dir).resolve() if web_dir else None


def make_server(host="127.0.0.1", port=8787, db=None, web_dir=None, quiet=False,
                ntfy_config=None):
    push = notify.NtfyNotifier(notify.load_config(ntfy_config)) if ntfy_config else None
    return BoardServer((host, port), Store(db), web_dir=web_dir, quiet=quiet, push=push)


def main(argv=None):
    default_web = pathlib.Path(__file__).resolve().parents[1] / "web"
    ap = argparse.ArgumentParser(description="board-mail API v0 서버")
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
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)
    try:
        srv = make_server(a.host, a.port, a.db, a.web_dir, a.quiet, a.ntfy_config)
    except (OSError, ValueError) as e:
        print("시작 실패: %s" % e, file=sys.stderr)
        return 2
    if a.tokens:
        n = srv.store.import_tokens_file(a.tokens)
        print("토큰 파일에서 %d 개 새로 등록" % n, flush=True)
    print("board-mail %s 서버 — http://%s:%d  DB=%s  web=%s  push=%s"
          % (SERVER_VERSION, a.host, srv.server_address[1], srv.store.path, srv.web_dir,
             srv.push.cfg["server"] if srv.push else "꺼짐"), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
