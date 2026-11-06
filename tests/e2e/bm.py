#!/usr/bin/env python3
"""e2e 공통 부품 — API v0 클라이언트 · 서버 프로세스 관리 · 편지 id · 통계.

표준 라이브러리만 쓴다. 서버 구현(세션 A)·클라이언트 구현(세션 B)을 import 하지 않는다 —
**API.md v0 계약만** 보고 검사한다. 계약과 실제 응답 모양이 다를 수 있는 곳은 `_letters()`·
`_cursor()`처럼 한곳에서 흡수하고, 흡수한 사실을 결과에 남긴다(`Client.quirks`).
"""
import datetime
import json
import os
import random
import shlex
import signal
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

KST = datetime.timezone(datetime.timedelta(hours=9))
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))

# 로컬·Tailscale 주소로 가는 요청이 사내 프록시(HTTP(S)_PROXY)를 타지 않게 한다.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def board_path(addr):
    """주소 → URL 조각. API.md: URL에서는 `:`를 `__`로."""
    return addr.replace(":", "__")


def new_id(frm, now=None):
    """API.md 편지 id: `YYMMDD-HHMMSS_<from>_<6자리 난수>` (Asia/Seoul)."""
    now = now or datetime.datetime.now(KST)
    return f"{now:%y%m%d-%H%M%S}_{board_path(frm)}_{random.randint(0, 999999):06d}"


def kst_today():
    return datetime.datetime.now(KST).strftime("%y%m%d")


# ───────────────────────── HTTP 클라이언트 ─────────────────────────

class HTTPFail(Exception):
    def __init__(self, status, body, url):
        super().__init__(f"HTTP {status} {url}: {str(body)[:200]}")
        self.status, self.body, self.url = status, body, url


class Client:
    """게시판 토큰 하나 = 게시판 하나. 관리자 토큰은 모든 게시판."""

    quirks = set()          # 계약과 다르게 흡수한 응답 모양(전역 — 결과표에 적는다)
    _qlock = threading.Lock()

    def __init__(self, base, token, timeout=10.0):
        self.base = base.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _quirk(self, s):
        with self._qlock:
            self.quirks.add(s)

    def req(self, method, path, body=None, query=None, auth=True):
        url = self.base + path
        if query:
            q = {k: v for k, v in query.items() if v is not None}
            if q:
                url += "?" + urllib.parse.urlencode(q)
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        if auth and self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        r = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with _OPENER.open(r, timeout=self.timeout) as resp:
                raw = resp.read()
                status = resp.status
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                j = json.loads(raw or b"null")
            except ValueError:
                j = raw.decode("utf-8", "replace")
            raise HTTPFail(e.code, j, url) from None
        if not raw:
            return status, None
        try:
            return status, json.loads(raw)
        except ValueError:
            return status, raw.decode("utf-8", "replace")

    # ── 계약 v0 ──
    def health(self):
        return self.req("GET", "/v0/health", auth=False)[1]

    def post(self, letter):
        return self.req("POST", "/v0/letters", body=letter)[1]

    def get(self, lid):
        return self.req("GET", f"/v0/letters/{urllib.parse.quote(lid, safe='')}")[1]

    def ack(self, lid):
        return self.req("POST", f"/v0/letters/{urllib.parse.quote(lid, safe='')}/ack", body={})[1]

    def list_page(self, addr, since=None, state=None, limit=None, wait=None):
        j = self.req("GET", f"/v0/boards/{board_path(addr)}/letters",
                     query={"since": since, "state": state, "limit": limit, "wait": wait})[1]
        return self._letters(j), self._cursor(j, since)

    def export_page(self, since=None):
        j = self.req("GET", "/v0/export", query={"since": since})[1]
        return self._letters(j), self._cursor(j, since)

    # ── 모양 흡수 ──
    def _letters(self, j):
        if isinstance(j, list):
            self._quirk("목록 응답이 객체가 아니라 배열")
            return j
        if not isinstance(j, dict):
            raise ValueError(f"목록 응답 모양을 모름: {str(j)[:200]}")
        for k in ("letters", "items", "data", "results"):
            if isinstance(j.get(k), list):
                if k != "letters":
                    self._quirk(f"목록 키가 `{k}`")
                return j[k]
        raise ValueError(f"목록 키를 못 찾음: {list(j)}")

    def _cursor(self, j, since):
        if isinstance(j, dict):
            c = j.get("next_cursor", j.get("cursor"))
            if "next_cursor" not in j and "cursor" in j:
                self._quirk("커서 키가 `cursor`")
            return c
        return since

    def list_all(self, addr, since=None, state=None, max_pages=10000):
        """커서를 끝까지 따라간다. (편지 목록, 마지막 커서, 페이지 수)를 돌려준다."""
        out, pages, cur = [], 0, since
        while pages < max_pages:
            ls, nxt = self.list_page(addr, since=cur, state=state)
            pages += 1
            out.extend(ls)
            if not ls or nxt is None or nxt == cur:
                return out, (nxt if nxt is not None else cur), pages
            cur = nxt
        raise RuntimeError(f"{addr}: 커서가 {max_pages}쪽 넘게 끝나지 않음")

    def export_all(self, since=None, max_pages=10000):
        out, pages, cur = [], 0, since
        while pages < max_pages:
            ls, nxt = self.export_page(since=cur)
            pages += 1
            out.extend(ls)
            if not ls or nxt is None or nxt == cur:
                return out, (nxt if nxt is not None else cur)
            cur = nxt
        raise RuntimeError("export 커서가 끝나지 않음")


def lid_of(item):
    """목록 원소에서 id. (`id` 가 계약, `letter_id` 는 흡수)"""
    return item.get("id") or item.get("letter_id")


# ───────────────────────── 서버 프로세스 ─────────────────────────

class Server:
    """`--server-cmd` 템플릿으로 서버를 띄우고 내리고 죽인다.

    템플릿 자리표시자: {port} {db} {dir} {tokens} {python} {repo}
    """

    def __init__(self, cmd, port, workdir, tokens_file, log_path, env=None, cwd=None):
        self.tpl, self.port, self.dir = cmd, port, workdir
        self.tokens, self.log_path = tokens_file, log_path
        self.env = dict(os.environ, **(env or {}))
        self.cwd = cwd or REPO
        self.proc = None
        self.url = f"http://127.0.0.1:{port}"
        self.starts = 0

    def argv(self):
        s = self.tpl.format(port=self.port, db=os.path.join(self.dir, "board.db"),
                            dir=self.dir, tokens=self.tokens, python=sys.executable, repo=REPO)
        return shlex.split(s)

    def start(self, wait=20.0):
        assert self.proc is None or self.proc.poll() is not None, "이미 떠 있음"
        log = open(self.log_path, "ab")
        log.write(f"\n=== start #{self.starts + 1} {datetime.datetime.now(KST).isoformat()} "
                  f"{' '.join(self.argv())}\n".encode())
        log.flush()
        t0 = time.monotonic()
        self.proc = subprocess.Popen(self.argv(), cwd=self.cwd, env=self.env,
                                     stdout=log, stderr=subprocess.STDOUT,
                                     start_new_session=True)
        self.starts += 1
        c = Client(self.url, None, timeout=1.0)
        while time.monotonic() - t0 < wait:
            if self.proc.poll() is not None:
                raise RuntimeError(f"서버가 바로 죽음 (코드 {self.proc.returncode}) — 로그 {self.log_path}")
            try:
                c.health()
                return time.monotonic() - t0
            except Exception:
                time.sleep(0.05)
        raise RuntimeError(f"서버가 {wait}초 안에 /v0/health 에 답하지 않음 — 로그 {self.log_path}")

    def stop(self, sig=signal.SIGTERM, wait=10.0):
        if not self.proc or self.proc.poll() is not None:
            return
        try:
            os.killpg(self.proc.pid, sig)
        except ProcessLookupError:
            return
        try:
            self.proc.wait(wait)
        except subprocess.TimeoutExpired:
            os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait(5)

    def kill(self):
        self.stop(signal.SIGKILL)

    def rss_kb(self):
        try:
            with open(f"/proc/{self.proc.pid}/status") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        return int(line.split()[1])
        except Exception:
            return None


def free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


# ───────────────────────── 통계 ─────────────────────────

def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def summarize(xs):
    if not xs:
        return {"n": 0}
    return {"n": len(xs), "median": statistics.median(xs), "p95": pct(xs, 95),
            "max": max(xs), "min": min(xs), "mean": statistics.fmean(xs)}


def letter(frm, to, cc=(), subject="e2e", body="", impact="low", for_program="teams", lid=None):
    d = {"from": frm, "to": list(to), "cc": list(cc), "subject": subject, "body_md": body,
         "impact": impact, "for_program": for_program}
    if lid:
        d["id"] = lid
    return d
