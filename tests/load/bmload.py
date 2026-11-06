"""부하·장애 시험 공통 도구 (세션 G) — 표준 라이브러리만.

- 서버 프로세스 띄우기·죽이기(SIGKILL)·재시작, CPU·RSS·스레드 수 측정(/proc)
- keep-alive HTTP 클라이언트(http.client — 환경 프록시를 타지 않는다)
- 토큰 파일·편지 id·백분위 도우미

서버 코드는 import 하지 않는다(시드용 `direct_seed` 만 예외 — 대량 시드를 빠르게 넣으려고 Store 를 직접 쓴다).
"""
import http.client
import json
import os
import pathlib
import random
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import atexit
import weakref
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
CLK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100


# ── 토큰·주소 ────────────────────────────────────────────────────────────────
def board_names(n):
    """시험용 게시판 주소 n 개 — role:/proj: 를 섞는다."""
    out = []
    for i in range(n):
        out.append(("role:lt%02d" if i % 2 == 0 else "proj:lt%02d") % i)
    return out


def make_tokens(boards, path):
    toks = {"admin": "bmt_admin_" + secrets.token_hex(12),
            "boards": {b: "bmt_" + secrets.token_hex(16) for b in boards}}
    pathlib.Path(path).write_text(json.dumps(toks), encoding="utf-8")
    return toks


def url_addr(addr):
    return addr.replace(":", "__", 1)


def letter_id(from_addr, tag=""):
    t = time.strftime("%y%m%d-%H%M%S")
    return "%s_%s_%06d%s" % (t, from_addr.replace(":", "__"), random.randrange(10 ** 6), tag)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


# ── 통계 ────────────────────────────────────────────────────────────────────
def pct(xs, p):
    if not xs:
        return float("nan")
    xs = sorted(xs)
    k = (len(xs) - 1) * p / 100.0
    lo = int(k)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def summ(xs_ms):
    return {"n": len(xs_ms), "p50": pct(xs_ms, 50), "p95": pct(xs_ms, 95),
            "p99": pct(xs_ms, 99), "max": max(xs_ms) if xs_ms else float("nan")}


def fmt_ms(v):
    if v != v:  # nan
        return "-"
    return "%.1f" % v if v < 100 else "%.0f" % v


# ── 서버 프로세스 ─────────────────────────────────────────────────────────────
_LIVE = weakref.WeakSet()


def stop_all():
    """아직 살아 있는 서버를 전부 멈춘다 — 하네스가 예외로 빠져도 고아(PPID 1)를 안 남긴다."""
    for s in list(_LIVE):
        try:
            s.stop()
        except Exception:
            pass


atexit.register(stop_all)


class ServerProc:
    """`python3 -m server.app` 을 실제 프로세스로 띄운다. kill() 은 SIGKILL."""

    def __init__(self, workdir=None, server_root=None, port=None, tokens=None, db=None,
                 env=None):
        self.tmp = None
        if workdir is None:
            self.tmp = tempfile.TemporaryDirectory(prefix="bm-load-")
            workdir = self.tmp.name
        self.workdir = pathlib.Path(workdir)
        self.root = pathlib.Path(server_root or os.environ.get("BM_SERVER_ROOT") or ROOT)
        self.port = port or free_port()
        self.db = str(db or self.workdir / "board.sqlite3")
        self.tokens = tokens
        self.env = env or {}
        self.proc = None
        self.log = open(self.workdir / "server.log", "ab")
        _LIVE.add(self)

    @property
    def base(self):
        return "127.0.0.1", self.port

    def start(self, timeout=15):
        cmd = [sys.executable, "-m", "server.app", "--host", "127.0.0.1",
               "--port", str(self.port), "--db", self.db, "--quiet"]
        if self.tokens:
            cmd += ["--tokens", str(self.tokens)]
        env = dict(os.environ)
        env.update(self.env)
        env.pop("BOARD_MAIL_WEB_DIR", None)
        self.proc = subprocess.Popen(cmd, cwd=str(self.root), stdout=self.log,
                                     stderr=subprocess.STDOUT, env=env)
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.proc.poll() is not None:
                raise RuntimeError("서버가 바로 죽었다 — %s/server.log" % self.workdir)
            try:
                st, _ = request(self.base, "GET", "/v0/health", timeout=1)
                if st == 200:
                    return time.time() - t0
            except OSError:
                pass
            time.sleep(0.05)
        raise RuntimeError("서버가 %ds 안에 안 떴다" % timeout)

    @property
    def pid(self):
        return self.proc.pid if self.proc else None

    def kill(self):
        """SIGKILL — 정리 없이 즉사(정전·강제 종료 흉내)."""
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGKILL)
            self.proc.wait()

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.kill()

    def close(self):
        self.stop()
        self.log.close()
        if self.tmp:
            self.tmp.cleanup()

    # /proc 측정 (없으면 ps 대체 — macOS) ------------------------------------
    def _ps(self):
        """ps로 (rss_kb, cpu_s, threads). /proc 없는 macOS용."""
        r = subprocess.run(["ps", "-o", "rss=,time=", "-p", str(self.pid)],
                           capture_output=True, text=True)
        f = r.stdout.split()
        if r.returncode != 0 or len(f) < 2:
            raise OSError("ps: pid %s 없음" % self.pid)
        sec = 0.0
        for x in f[1].split(":"):            # [[dd-]hh:]mm:ss.ss
            if "-" in x:
                d, x = x.split("-")
                sec = sec * 24 + int(d) * 24
            sec = sec * 60 + float(x)
        th = None
        m = subprocess.run(["ps", "-M", "-p", str(self.pid)], capture_output=True, text=True)
        if m.returncode == 0:
            th = max(len(m.stdout.strip().splitlines()) - 1, 0)
        return int(f[0]), sec, th

    def cpu_seconds(self):
        if not os.path.exists("/proc/%d/stat" % self.pid):
            return self._ps()[1]
        with open("/proc/%d/stat" % self.pid) as f:
            parts = f.read().rsplit(")", 1)[1].split()
        return (int(parts[11]) + int(parts[12])) / CLK      # utime + stime

    def status(self):
        """VmRSS(kB)·Threads. 측정 못 한 항목은 키가 없다."""
        out = {}
        if not os.path.exists("/proc/%d/status" % self.pid):
            rss, _, th = self._ps()
            out["VmRSS"] = rss
            if th is not None:
                out["Threads"] = th
            return out
        with open("/proc/%d/status" % self.pid) as f:
            for line in f:
                k, _, v = line.partition(":")
                if k in ("VmRSS", "Threads"):
                    out[k] = int(v.split()[0])
        return out


class CpuMeter:
    """구간 동안 서버 CPU(%) — 1코어=100%. 0.5초마다 표본, 최고치도 본다."""

    def __init__(self, srv, every=0.5):
        self.srv, self.every = srv, every
        self.samples = []
        self.rss = []
        self.threads = []
        self._stop = threading.Event()
        self._th = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        last_c, last_t = self.srv.cpu_seconds(), time.time()
        while not self._stop.wait(self.every):
            try:
                c, t = self.srv.cpu_seconds(), time.time()
                st = self.srv.status()
            except (OSError, ValueError):
                return
            self.samples.append(100.0 * (c - last_c) / (t - last_t))
            if "VmRSS" in st:
                self.rss.append(st["VmRSS"] / 1024.0)
            if "Threads" in st:
                self.threads.append(st["Threads"])
            last_c, last_t = c, t

    def __enter__(self):
        self.c0, self.t0 = self.srv.cpu_seconds(), time.time()
        self._th.start()
        return self

    def __exit__(self, *a):
        self._stop.set()
        self._th.join()
        self.c1, self.t1 = self.srv.cpu_seconds(), time.time()

    def result(self):
        return {"cpu_avg": 100.0 * (self.c1 - self.c0) / (self.t1 - self.t0),
                "cpu_peak": max(self.samples) if self.samples else 0.0,
                "rss_mb": max(self.rss) if self.rss else None,
                "threads_max": max(self.threads) if self.threads else None}


# ── HTTP ────────────────────────────────────────────────────────────────────
class Conn:
    """keep-alive 연결 하나. 끊기면 한 번 다시 잇는다(retry=False 면 그대로 올린다)."""

    def __init__(self, base, token=None, timeout=40):
        self.base, self.token, self.timeout = base, token, timeout
        self.c = None

    def _conn(self):
        if self.c is None:
            self.c = http.client.HTTPConnection(*self.base, timeout=self.timeout)
        return self.c

    def close(self):
        if self.c is not None:
            self.c.close()
            self.c = None

    def req(self, method, path, body=None, retry=True):
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json"} if data is not None else {}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        for attempt in (0, 1):
            try:
                c = self._conn()
                c.request(method, path, body=data, headers=headers)
                r = c.getresponse()
                raw = r.read()
                if r.getheader("Connection", "").lower() == "close":
                    self.close()
                return r.status, (json.loads(raw) if raw else None)
            except (http.client.HTTPException, OSError):
                self.close()
                if attempt or not retry:
                    raise
        raise AssertionError


def request(base, method, path, token=None, body=None, timeout=10):
    c = Conn(base, token, timeout)
    try:
        return c.req(method, path, body, retry=False)
    finally:
        c.close()


# ── 편지 만들기 ──────────────────────────────────────────────────────────────
KO = ("게시판 편지 부하 시험 본문이다. 기기 간 전달 지연을 줄이고 누락 0·중복 0 을 확인한다. "
      "재시작 뒤에도 커서로 이어 받는다. ")


def body_text(size):
    reps = max(1, size // len(KO.encode("utf-8")))
    return "# 부하 시험\n\n" + KO * reps


def letter(from_addr, to, lid=None, cc=None, size=800, subject=None):
    d = {"from": from_addr, "to": to if isinstance(to, list) else [to], "cc": cc or [],
         "subject": subject or "부하 %s" % (lid or ""), "body_md": body_text(size),
         "impact": random.choice(["low", "medium", "high", ""]), "for_program": "teams"}
    if lid:
        d["id"] = lid
    return d


def direct_seed(db, boards, per_board, broadcast_ratio=0.01, cc_ratio=0.2, size=800, seed=1):
    """Store 를 직접 써서 대량으로 넣는다(HTTP 시드는 느려서). 넣은 편지 수를 준다.

    per_board: {board: 받을 편지 수}. 발신자는 다른 게시판 중 무작위.
    """
    sys.path.insert(0, str(os.environ.get("BM_SERVER_ROOT") or ROOT))
    from server.store import Store  # noqa: WPS433
    rnd = random.Random(seed)
    st = Store(db)
    admin = {"admin": True, "address": None}
    plan = []
    for b, n in per_board.items():
        for _ in range(n):
            plan.append(b)
    rnd.shuffle(plan)
    n_total = 0
    for i, b in enumerate(plan):
        frm = rnd.choice([x for x in boards[:8] if x != b])
        if rnd.random() < broadcast_ratio:
            to, cc = ["all"], []
        else:
            to = [b]
            cc = [rnd.choice(boards)] if rnd.random() < cc_ratio else []
            cc = [c for c in cc if c != b]
        st.post_letter({"id": "seed-%07d" % i, "from": frm, "to": to, "cc": cc,
                        "subject": "seed %d" % i, "body_md": body_text(size),
                        "impact": "low", "for_program": "teams"}, admin)
        n_total += 1
    st.close()
    return n_total
