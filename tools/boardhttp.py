"""tools/ 공용 — 게시판 서버 주소·토큰 찾기와 HTTP (표준 라이브러리만)."""
import json
import os
import pathlib
import time
import urllib.error
import urllib.request

DEFAULT_URL = "http://127.0.0.1:8787"


def config_home():
    return pathlib.Path(os.environ.get("BOARD_MAIL_HOME") or (pathlib.Path.home() / ".config" / "board-mail"))


def resolve_url(cli=None):
    if cli:
        return cli.rstrip("/")
    for k in ("BOARD_MAIL_URL", "BOARD_URL"):
        if os.environ.get(k):
            return os.environ[k].rstrip("/")
    f = config_home() / "server"
    if f.is_file():
        return f.read_text(encoding="utf-8").strip().rstrip("/")
    return DEFAULT_URL


def resolve_token(cli=None):
    """관리자 토큰: --token > BOARD_MAIL_ADMIN_TOKEN > BOARD_MAIL_TOKEN > BOARD_TOKEN > ~/.config/board-mail/admin_token."""
    if cli:
        return cli
    for k in ("BOARD_MAIL_ADMIN_TOKEN", "BOARD_MAIL_TOKEN", "BOARD_TOKEN"):
        if os.environ.get(k):
            return os.environ[k]
    for name in ("admin_token", "token"):
        f = config_home() / name
        if f.is_file():
            return f.read_text(encoding="utf-8").strip()
    return None


class HttpError(Exception):
    def __init__(self, status, payload):
        super().__init__("HTTP %s: %s" % (status, payload))
        self.status = status
        self.payload = payload


class Client:
    def __init__(self, base, token, retries=4, timeout=30):
        self.base = base.rstrip("/")
        self.token = token
        self.retries = retries
        self.timeout = timeout

    def req(self, method, path, body=None):
        """JSON 요청. 접속 실패·5xx 는 2,4,8,16초 쉬며 다시(멱등 id 라 안전). 4xx 는 HttpError."""
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        delay = 2
        for attempt in range(self.retries + 1):
            r = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(r, timeout=self.timeout) as resp:
                    txt = resp.read().decode("utf-8")
                    return resp.status, (json.loads(txt) if txt else None)
            except urllib.error.HTTPError as e:
                txt = e.read().decode("utf-8", "replace")
                try:
                    payload = json.loads(txt)
                except ValueError:
                    payload = txt
                if e.code < 500 or attempt == self.retries:
                    raise HttpError(e.code, payload)
            except (urllib.error.URLError, OSError):
                if attempt == self.retries:
                    raise
            time.sleep(delay)
            delay *= 2

    def paged(self, path, since="0", limit=500):
        """since 커서부터 has_more 가 끝날 때까지 편지를 낸다. (편지, next_cursor)."""
        cur = str(since or "0")
        while True:
            sep = "&" if "?" in path else "?"
            _, page = self.req("GET", "%s%ssince=%s&limit=%d" % (path, sep, cur, limit))
            for lt in page.get("letters", []):
                yield lt, page.get("next_cursor", cur)
            nxt = page.get("next_cursor", cur)
            if not page.get("has_more") or nxt == cur:
                self.last_cursor = nxt
                return
            cur = nxt
