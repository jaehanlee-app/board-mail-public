#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""board-mail 클라이언트 공통 — 설정·토큰·HTTP·frontmatter (WP2, 세션 B).

표준 라이브러리만 쓴다. Python 3.8+ (macOS 기본 python3 포함).

설정 찾는 순서 (앞이 이긴다):
  서버 주소  : --server  >  $BOARD_URL  >  <설정폴더>/server  >  http://127.0.0.1:8787
  토큰       : --token   >  $BOARD_TOKEN  >  <설정폴더>/tokens/<주소__>  >  <설정폴더>/token
  설정폴더   : $BOARD_MAIL_HOME  >  $XDG_CONFIG_HOME/board-mail  >  ~/.config/board-mail
  상태(커서) : <설정폴더>/state/<주소__>.json

토큰 하나 = 게시판 하나(API.md v0). 한 기기에 세션 여럿이면 `tokens/role__coordinator` 처럼
주소별 파일을 두고, 한 세션뿐이면 `token` 하나로 충분하다. 토큰은 편지 본문·로그에 찍지 않는다.
"""
import datetime
import json
import os
import random
import re
import socket
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_SERVER = "http://127.0.0.1:8787"
API = "/v0"
TIMEOUT = 10
KST = datetime.timezone(datetime.timedelta(hours=9), "Asia/Seoul")


# ── 설정 ───────────────────────────────────────────────────────────────────
def config_dir():
    if os.environ.get("BOARD_MAIL_HOME"):
        return os.environ["BOARD_MAIL_HOME"]
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "board-mail")


def url_addr(addr):
    """URL·파일명용 주소: `role:coordinator` → `role__coordinator` (API.md v0)."""
    return addr.replace(":", "__")


def _read(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def server_url(cli=None):
    url = cli or os.environ.get("BOARD_URL") or _read(os.path.join(config_dir(), "server")) or DEFAULT_SERVER
    return url.rstrip("/")


def token_for(addr=None, cli=None):
    if cli:
        return cli
    if os.environ.get("BOARD_TOKEN"):
        return os.environ["BOARD_TOKEN"].strip()
    if addr:
        t = _read(os.path.join(config_dir(), "tokens", url_addr(addr)))
        if t:
            return t
    return _read(os.path.join(config_dir(), "token"))


def state_path(addr):
    return os.path.join(config_dir(), "state", url_addr(addr) + ".json")


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    """원자적 저장 — 쓰다 죽어도 이전 상태가 남는다."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def utf8_stdio():
    """Windows(cp949) 콘솔·파이프에서 이모지·한글 출력이 죽지 않게 UTF-8 로 맞춘다."""
    import sys
    if os.environ.get("PYTHONIOENCODING"):
        return
    for s in (sys.stdout, sys.stderr):
        enc = (getattr(s, "encoding", "") or "").lower().replace("-", "")
        if hasattr(s, "reconfigure") and enc != "utf8":
            try:
                s.reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


# ── HTTP ───────────────────────────────────────────────────────────────────
class Unreachable(Exception):
    """서버에 닿지 못함(접속 거부·시간 초과·5xx) — 폴백 대상."""


class ApiError(Exception):
    """서버가 답했지만 거절(4xx) — 폴백 대상 아님(설정 문제)."""

    def __init__(self, status, body):
        super().__init__(f"HTTP {status}: {body[:300]}")
        self.status = status
        self.body = body


class Client:
    def __init__(self, server=None, token=None, timeout=TIMEOUT):
        self.server = server_url(server)
        self.token = token
        self.timeout = timeout

    def request(self, method, path, body=None, query=None):
        url = self.server + API + path
        if query:
            q = {k: v for k, v in query.items() if v not in (None, "")}
            if q:
                url += "?" + urllib.parse.urlencode(q)
        data = None
        headers = {"Accept": "application/json", "User-Agent": "board-mail-client/0"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        if self.token:
            if not self.token.isascii():
                # HTTP 헤더에 못 싣는다 — 잘못 붙여 넣은 토큰. 서버가 401 을 준 것과 같이 다룬다(폴백 아님)
                raise ApiError(401, '{"error": "unauthorized", "message": "토큰에 ASCII 아닌 문자가 있다"}')
            headers["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            text = e.read().decode("utf-8", "replace")
            if e.code >= 500:
                raise Unreachable(f"HTTP {e.code}: {text[:200]}")
            raise ApiError(e.code, text)
        except (urllib.error.URLError, socket.timeout, ConnectionError, OSError) as e:
            raise Unreachable(str(getattr(e, "reason", e)))
        if not raw.strip():
            return {}
        try:
            return json.loads(raw)
        except ValueError:
            raise Unreachable("JSON 아닌 응답: " + raw[:200])

    # API.md v0 ------------------------------------------------------------
    def health(self):
        return self.request("GET", "/health")

    def letters(self, addr, since=None, state="unread", wait=0):
        """한 쪽 → (편지 목록, next_cursor, has_more 또는 None).

        wait>0 이면 서버 장기 폴링(API.md v1 `wait`, 최대 30초): 줄 편지가 없으면 서버가
        새 편지가 생길 때까지 붙들고 있다가 답한다. 요청 시간 제한은 wait 만큼 늘린다.
        """
        query = {"since": since, "state": state}
        if wait:
            query["wait"] = int(wait)
        old = self.timeout
        if wait:
            self.timeout = max(old, wait + TIMEOUT)
        try:
            r = self.request("GET", f"/boards/{urllib.parse.quote(url_addr(addr))}/letters",
                             query=query)
        finally:
            self.timeout = old
        if isinstance(r, dict):
            return letter_list(r), r.get("next_cursor"), r.get("has_more")
        return letter_list(r), None, False

    def all_letters(self, addr, since=None, state="unread", max_pages=50, wait=0):
        """next_cursor 를 따라 끝까지 → (편지 목록, 마지막 커서). 장기 폴링은 첫 쪽만."""
        out, cur = [], since
        for i in range(max_pages):
            batch, nxt, more = self.letters(addr, since=cur, state=state, wait=wait if i == 0 else 0)
            out.extend(batch)
            if not batch or not nxt or nxt == cur:
                cur = nxt or cur
                break
            cur = nxt
            if more is False:           # 서버가 끝이라고 했다(has_more 를 안 주면 빈 쪽까지 따라간다)
                break
        return out, cur

    def letter(self, lid):
        return self.request("GET", f"/letters/{urllib.parse.quote(lid)}")

    def ack(self, lid):
        return self.request("POST", f"/letters/{urllib.parse.quote(lid)}/ack", body={})

    def post(self, letter):
        return self.request("POST", "/letters", body=letter)


def letter_list(r):
    """응답 모양에 너그럽게: `{letters:[..]}` · `{items:[..]}` · `[..]`."""
    if isinstance(r, list):
        return r
    if isinstance(r, dict):
        for k in ("letters", "items", "data"):
            if isinstance(r.get(k), list):
                return r[k]
    return []


# ── 편지 ───────────────────────────────────────────────────────────────────
def id_part(addr):
    """편지 id 안의 발신자 표기 — `role:coordinator` → `role__coordinator` (서버 `store.id_part` 와 같다).

    id 에는 `:` 를 쓰지 않는다(API.md v1): URL 경로·볼트 파일명(Windows)에 그대로 쓰기 때문.
    """
    return re.sub(r"[^A-Za-z0-9_.\-]", "-", str(addr).replace(":", "__"))


def new_letter_id(sender, now=None):
    """`YYMMDD-HHMMSS_<from__>_<6자리 난수>` (Asia/Seoul). 예: `261105-122210_role__coordinator_119658`."""
    now = now or datetime.datetime.now(KST)
    return f"{now:%y%m%d-%H%M%S}_{id_part(sender)}_{random.SystemRandom().randrange(10**6):06d}"


def normalize_id(lid):
    """옛 클라이언트가 만든 `…_role:coordinator_…` 꼴 id 를 서버가 받는 꼴로 — `:` → `__`."""
    return str(lid).strip().replace(":", "__")


def as_list(v):
    if v is None:
        return []
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    v = str(v).strip().strip("[]")
    return [s.strip().strip("'\"") for s in re.split(r"[,\s]+", v) if s.strip().strip("'\"")]


def summary_line(l, width=60):
    subj = (l.get("subject") or "").strip() or first_heading(l.get("body_md", "")) or "(제목 없음)"
    if len(subj) > width:
        subj = subj[: width - 1] + "…"
    imp = l.get("impact") or "?"
    mark = "🔴" if imp == "high" else "  "
    return f"{mark} {imp:<6} {l.get('from', '?'):<24} {subj}  [{l.get('id', '?')}]"


FM = re.compile(r"\A﻿?---\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)


def parse_frontmatter(text):
    """간이 YAML: `k: v` 한 줄씩, `[a, b]` 목록, 따옴표 벗김. → (dict, 본문)."""
    m = FM.match(text)
    if not m:
        return {}, text
    d = {}
    for line in m.group(1).splitlines():
        if not line.strip() or line.lstrip().startswith("#") or ":" not in line:
            continue
        k, v = line.split(":", 1)
        v = v.strip()
        if v.startswith("[") and v.endswith("]"):
            d[k.strip()] = as_list(v)
        else:
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                v = v[1:-1]
            d[k.strip()] = v
    return d, text[m.end():]


def first_heading(body):
    for line in (body or "").splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return ""
