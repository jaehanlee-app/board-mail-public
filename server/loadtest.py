#!/usr/bin/env python3
"""부하·복구 시험 — 80 게시판 × 편지 수천 통, 긴 폴링 감시, 재시작, 백업·복원.

    python3 -m server.loadtest                       # 기본: 80게시판 · 미리 3000통 · 감시 중 600통
    python3 -m server.loadtest --boards 80 --seed 5000 --live 1000 --rate 20 --out report.md
    python3 -m server.loadtest --quick               # 약 20초 축소판

임시 폴더에 DB 를 만들고 서버를 **별도 프로세스**로 띄운다(재시작을 진짜로 하려고).
운영 DB 는 건드리지 않는다. 결과는 표준출력(+ --out 파일)에 마크다운 표로.

단계
  1. 채우기   : 무작위 발신자가 to/cc/방송 섞어 --seed 통을 동시 --conc 연결로 올린다(같은 id 재전송 10% 섞음)
  2. 감시     : 게시판마다 감시 1개(긴 폴링 wait=25, 커서+unread, 받으면 바로 ack)가 붙은 채
                --live 통을 초당 --rate 통으로 보낸다 → 전달 지연·누락·중복
  3. 재시작   : SIGTERM → 다시 띄움 → 편지 수·unread·커서 이어받기, 쓰는 중 SIGKILL → 확정분 유실 0
  4. 백업·복원: 감시가 붙은 채 백업 → 다른 경로로 복원 → 편지·ack·토큰 수 일치, export 통수 일치
"""
import argparse
import http.client
import json
import os
import pathlib
import random
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from server import backup  # noqa: E402
from server.store import Store, make_letter_id  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parents[1]


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Conn:
    """keep-alive HTTP 연결 하나 (스레드마다 하나씩)."""

    def __init__(self, port, token, timeout=40):
        self.port, self.token, self.timeout = port, token, timeout
        self.c = None

    def req(self, method, path, body=None):
        for attempt in range(3):
            try:
                if self.c is None:
                    self.c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=self.timeout)
                data = json.dumps(body).encode() if body is not None else None
                self.c.request(method, path, body=data, headers={
                    "Authorization": "Bearer " + self.token,
                    "Content-Type": "application/json"})
                r = self.c.getresponse()
                raw = r.read()
                return r.status, json.loads(raw) if raw else None
            except (ConnectionError, http.client.HTTPException, socket.timeout, OSError):
                if self.c is not None:
                    self.c.close()
                self.c = None
                if attempt == 2:
                    raise
                time.sleep(0.2)

    def close(self):
        if self.c is not None:
            self.c.close()


class ServerProc:
    def __init__(self, db, port, log):
        self.db, self.port, self.log = db, port, log
        self.p = None

    def start(self):
        logf = open(self.log, "ab")
        self.p = subprocess.Popen([sys.executable, "-X", "faulthandler", "-m", "server.app", "--port", str(self.port),
                                   "--db", str(self.db), "--quiet", "--web-dir", ""],
                                  cwd=str(REPO), stdout=logf, stderr=subprocess.STDOUT)
        t0 = time.monotonic()
        while time.monotonic() - t0 < 30:          # CI(macOS) 첫 기동은 느리다
            if self.p.poll() is not None:
                break
            try:
                c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=1)
                c.request("GET", "/v0/health")
                if c.getresponse().status == 200:
                    c.close()
                    return time.monotonic() - t0
            except OSError:
                time.sleep(0.05)
        if self.p.poll() is None:
            # 떠 있는데 답이 없다(macOS CI) — 스택을 로그에 떨구게 하고 끝낸다(-X faulthandler + SIGABRT)
            try:
                self.p.send_signal(signal.SIGABRT)
                self.p.wait(5)
            except (OSError, subprocess.TimeoutExpired):
                self.p.kill()
        logf.flush()
        try:
            tail = pathlib.Path(self.log).read_text(errors="replace")[-3000:]
        except OSError:
            tail = ""
        raise RuntimeError("서버가 안 뜬다(종료코드 %s) — %s\n%s" % (self.p.poll(), self.log, tail))

    def stop(self, sig=signal.SIGTERM):
        if self.p and self.p.poll() is None:
            self.p.send_signal(sig)
            try:
                self.p.wait(10)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()

    def rss_mb(self):
        try:
            out = subprocess.run(["ps", "-o", "rss=", "-p", str(self.p.pid)],
                                 capture_output=True, text=True).stdout.strip()
            return int(out) / 1024 if out else None
        except (OSError, ValueError):
            return None


def pct(xs, q):
    if not xs:
        return float("nan")
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))]


def recipients(frm, to, cc, boards):
    if to == ["all"]:
        return {b for b in boards if b != frm}
    return (set(to) | set(cc))


def make_letter(rng, boards, i, tag):
    frm = rng.choice(boards)
    r = rng.random()
    if r < 0.05:
        to, cc = ["all"], []
    else:
        others = [b for b in boards if b != frm]
        to = rng.sample(others, 1 if r < 0.8 else 2)
        cc = rng.sample([b for b in others if b not in to], rng.choice([0, 0, 1, 2]))
    body = "부하 시험 %s #%d\n\n" % (tag, i) + ("본문 줄 %d\n" % i) * rng.randint(1, 30)
    if rng.random() < 0.02:
        body += "token=" + "z" * 24 + "\n"
    return {"id": make_letter_id(frm), "from": frm, "to": to, "cc": cc,
            "subject": "%s %d" % (tag, i), "body_md": body,
            "impact": rng.choice(["low", "medium", "high"]), "for_program": "teams"}


class Report:
    def __init__(self):
        self.rows = []
        self.fail = 0

    def add(self, stage, name, value, ok=True):
        self.rows.append((stage, name, value, ok))
        if not ok:
            self.fail += 1
        print("  %s %-6s %-44s %s" % ("✅" if ok else "❌", stage, name, value), flush=True)

    def markdown(self, title):
        out = ["# %s" % title, "", "| 단계 | 항목 | 값 | 판정 |", "|---|---|---|---|"]
        for s, n, v, ok in self.rows:
            out.append("| %s | %s | %s | %s |" % (s, n, v, "✅" if ok else "❌"))
        out.append("")
        out.append("결과: " + ("🟢 합격" if not self.fail else "🔴 실패 %d건" % self.fail))
        return "\n".join(out) + "\n"


def run(a):
    rng = random.Random(a.random_seed)
    tmp = tempfile.TemporaryDirectory(prefix="bm-load-")
    d = pathlib.Path(tmp.name)
    db = d / "load.sqlite3"
    boards = ["proj:load-%02d" % i for i in range(a.boards)]
    st = Store(db)
    tokens = {b: st.issue_token(b, label="load")["token"] for b in boards}
    admin = st.issue_token(admin=True, label="load")["token"]
    st.close()
    port = free_port()
    srv = ServerProc(db, port, d / "server.log")
    srv.start()
    rep = Report()
    sent = {}                      # id -> (보낸 시각, 수신자 set)
    sent_lock = threading.Lock()

    # --- 1. 채우기 ------------------------------------------------------------
    print("▶ 1. 채우기 %d통 (동시 %d)" % (a.seed, a.conc), flush=True)
    letters = [make_letter(rng, boards, i, "seed") for i in range(a.seed)]
    post_lat, errors, dups = [], [0], [0]
    idx = [0]
    lock = threading.Lock()

    def seeder():
        conns = {}
        lrng = random.Random()
        while True:
            with lock:
                if idx[0] >= len(letters):
                    break
                l = letters[idx[0]]
                idx[0] += 1
            c = conns.get(l["from"]) or conns.setdefault(l["from"], Conn(port, tokens[l["from"]]))
            t0 = time.monotonic()
            s, b = c.req("POST", "/v0/letters", l)
            dt = time.monotonic() - t0
            with lock:
                post_lat.append(dt)
                if s not in (200, 201) or b["id"] != l["id"]:
                    errors[0] += 1
            with sent_lock:
                sent[l["id"]] = (time.time(), recipients(l["from"], l["to"], l["cc"], boards))
            if lrng.random() < 0.1:                      # 같은 id 재전송
                s2, b2 = c.req("POST", "/v0/letters", l)
                with lock:
                    if s2 != 200 or not b2.get("duplicate"):
                        dups[0] += 1
        for c in conns.values():
            c.close()

    t0 = time.monotonic()
    ths = [threading.Thread(target=seeder) for _ in range(a.conc)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    el = time.monotonic() - t0
    rep.add("1", "올리기 %d통 처리량" % a.seed, "%.0f 통/s (%.1fs)" % (a.seed / el, el))
    rep.add("1", "올리기 응답 p50 / p95 / 최대", "%.3f / %.3f / %.3fs"
            % (pct(post_lat, .5), pct(post_lat, .95), max(post_lat)), pct(post_lat, .95) < 0.5)
    rep.add("1", "올리기 오류", errors[0], errors[0] == 0)
    rep.add("1", "같은 id 재전송이 200+duplicate 아님", dups[0], dups[0] == 0)
    c_admin = Conn(port, admin)
    s, h = c_admin.req("GET", "/v0/health")
    rep.add("1", "서버 편지 수 = 보낸 통수", "%d / %d" % (h["letters"], a.seed), h["letters"] == a.seed)

    # 처음 읽기: 게시판마다 전체(unread) 목록 쪽 나눔 시간
    t_full = []
    for b in boards[:20]:
        c = Conn(port, tokens[b])
        since, n = "0", 0
        t0 = time.monotonic()
        while True:
            s, r = c.req("GET", "/v0/boards/%s/letters?since=%s&state=unread&limit=500"
                         % (b.replace(":", "__"), since))
            n += len(r["letters"])
            since = r["next_cursor"]
            if not r["has_more"]:
                break
        t_full.append(time.monotonic() - t0)
        c.close()
    rep.add("1", "게시판 첫 회수(전체 unread) 시간 p95 (20곳)", "%.3fs" % pct(t_full, .95),
            pct(t_full, .95) < 2)

    # --- 2. 감시 + 실시간 발송 ---------------------------------------------------
    print("▶ 2. 감시 %d개(wait=25) + %d통 @ %g통/s" % (a.boards, a.live, a.rate), flush=True)
    got = {b: {} for b in boards}          # board -> id -> 받은 시각
    dup_recv = [0]
    stop = threading.Event()
    cursors = {}
    poll_count = [0]
    poll_err = [0]

    # 감시 시작점: 지금 서버 커서 (앞 단계 편지는 이미 위에서 셈)
    s, h = c_admin.req("GET", "/v0/health")
    start_cursor = h["cursor"]
    for b in boards:
        cursors[b] = start_cursor

    def watcher(b):
        c = Conn(port, tokens[b], timeout=40)
        path = "/v0/boards/%s/letters" % urllib.parse.quote(b.replace(":", "__"))
        while not stop.is_set():
            try:
                s, r = c.req("GET", "%s?since=%s&state=unread&wait=%d"
                             % (path, cursors[b], a.wait))
            except Exception:
                poll_err[0] += 1
                time.sleep(0.5)
                continue
            poll_count[0] += 1
            if s != 200:
                poll_err[0] += 1
                time.sleep(0.5)
                continue
            now = time.time()
            for l in r["letters"]:
                if l["id"] in got[b]:
                    dup_recv[0] += 1
                else:
                    got[b][l["id"]] = now
                c.req("POST", "/v0/letters/%s/ack" % urllib.parse.quote(l["id"]))
            cursors[b] = r["next_cursor"]
        c.close()

    wths = [threading.Thread(target=watcher, args=(b,), daemon=True) for b in boards]
    [t.start() for t in wths]
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        s, h = c_admin.req("GET", "/v0/health")
        if h["waiting"] >= a.boards:
            break
        time.sleep(0.1)
    rep.add("2", "긴 폴링 대기 중인 감시", h["waiting"], h["waiting"] >= a.boards)
    # 한가할 때 부하: 3초 동안 감시 요청 수
    p0 = poll_count[0]
    cpu0 = _cpu(srv.p.pid)
    time.sleep(3)
    idle_rps = (poll_count[0] - p0) / 3
    cpu1 = _cpu(srv.p.pid)
    rep.add("2", "한가할 때 감시 요청 (80곳)", "%.1f req/s" % idle_rps, idle_rps < a.boards / 5)
    if cpu0 is not None and cpu1 is not None:
        rep.add("2", "한가할 때 서버 CPU", "%.1f%%" % ((cpu1 - cpu0) / 3 * 100), (cpu1 - cpu0) / 3 < 0.2)

    live = [make_letter(rng, boards, i, "live") for i in range(a.live)]
    live_ids = []
    sender_conns = {}
    t_start = time.monotonic()
    p_before = poll_count[0]
    for i, l in enumerate(live):
        target = t_start + i / a.rate
        delay = target - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        c = sender_conns.get(l["from"]) or sender_conns.setdefault(l["from"], Conn(port, tokens[l["from"]]))
        ts = time.time()
        s, b = c.req("POST", "/v0/letters", l)
        if s == 201:
            with sent_lock:
                sent[l["id"]] = (ts, recipients(l["from"], l["to"], l["cc"], boards))
            live_ids.append(l["id"])
    send_el = time.monotonic() - t_start
    for c in sender_conns.values():
        c.close()
    # 다 받을 때까지 최대 10초
    expect = {b: {i for i in live_ids if b in sent[i][1]} for b in boards}
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if all(expect[b] <= set(got[b]) for b in boards):
            break
        time.sleep(0.1)
    lat = []
    missing = 0
    extra = 0
    for b in boards:
        for i in expect[b]:
            if i in got[b]:
                lat.append(got[b][i] - sent[i][0])
            else:
                missing += 1
        extra += len([i for i in got[b] if i not in expect[b] and i in live_ids])
    n_deliv = sum(len(v) for v in expect.values())
    rep.add("2", "실시간 발송", "%d통 · 배달 %d건 · %.1fs" % (len(live_ids), n_deliv, send_el),
            len(live_ids) == a.live)
    rep.add("2", "전달 지연 p50 / p95 / 최대", "%.3f / %.3f / %.3fs"
            % (pct(lat, .5), pct(lat, .95), max(lat) if lat else float("nan")),
            bool(lat) and pct(lat, .95) < 1.0)
    rep.add("2", "누락", missing, missing == 0)
    rep.add("2", "중복 수신", dup_recv[0], dup_recv[0] == 0)
    rep.add("2", "남의 편지 수신", extra, extra == 0)
    rep.add("2", "감시 요청 수 (발송 중)", "%d (%.1f req/s)"
            % (poll_count[0] - p_before, (poll_count[0] - p_before) / max(send_el, 0.1)))
    rep.add("2", "감시 오류", poll_err[0], poll_err[0] == 0)
    rss = srv.rss_mb()
    if rss:
        rep.add("2", "서버 RSS", "%.0f MB" % rss, rss < 300)

    # --- 4. 백업 (감시가 붙은 채) ---------------------------------------------------
    print("▶ 4a. 감시가 붙은 채 백업", flush=True)
    t0 = time.monotonic()
    bk, info = backup.backup(db, d / "backups")
    rep.add("4", "온라인 백업 시간", "%.2fs (%d통)" % (time.monotonic() - t0, info["letters"]),
            info["letters"] == a.seed + len(live_ids))

    stop.set()
    for t in wths:
        t.join(a.wait + 5)

    # --- 3. 재시작 ------------------------------------------------------------
    print("▶ 3. 재시작", flush=True)
    s, h0 = c_admin.req("GET", "/v0/health")
    unread0 = {}
    for b in boards[:10]:
        c = Conn(port, tokens[b])
        s, r = c.req("GET", "/v0/boards/%s/letters?state=unread&limit=500" % b.replace(":", "__"))
        unread0[b] = [l["id"] for l in r["letters"]]
        c.close()
    c_admin.close()
    srv.stop(signal.SIGTERM)
    t_up = srv.start()
    rep.add("3", "SIGTERM 뒤 다시 뜨는 시간", "%.2fs" % t_up, t_up < 5)
    c_admin = Conn(port, admin)
    s, h1 = c_admin.req("GET", "/v0/health")
    rep.add("3", "재시작 후 편지·ack 수 그대로", "%d·%d → %d·%d"
            % (h0["letters"], h0["acks"], h1["letters"], h1["acks"]),
            (h0["letters"], h0["acks"]) == (h1["letters"], h1["acks"]))
    same = 0
    for b in boards[:10]:
        c = Conn(port, tokens[b])
        s, r = c.req("GET", "/v0/boards/%s/letters?state=unread&limit=500" % b.replace(":", "__"))
        same += [l["id"] for l in r["letters"]] == unread0[b]
        c.close()
    rep.add("3", "재시작 후 unread 상태 보존 (10곳)", "%d/10" % same, same == 10)
    # 옛 커서로 이어받기
    b = boards[0]
    c = Conn(port, tokens[b])
    l = make_letter(rng, boards, 0, "after-restart")
    l["from"], l["to"], l["cc"] = boards[1], [b], []
    sc = Conn(port, tokens[boards[1]])
    sc.req("POST", "/v0/letters", l)
    sc.close()
    s, r = c.req("GET", "/v0/boards/%s/letters?since=%s" % (b.replace(":", "__"), cursors[b]))
    rep.add("3", "재시작 전 커서로 이어받기", [x["id"] for x in r["letters"]] == [l["id"]],
            [x["id"] for x in r["letters"]] == [l["id"]])
    c.close()

    # 쓰는 중 SIGKILL — 2xx 받은 편지는 하나도 안 사라져야 한다
    confirmed = []
    kill_at = threading.Event()

    def writer():
        cc_ = Conn(port, tokens[boards[2]], timeout=5)
        i = 0
        while not kill_at.is_set():
            ll = make_letter(rng, boards, i, "kill")
            ll["from"], ll["to"], ll["cc"] = boards[2], [boards[3]], []
            try:
                s, r = cc_.req("POST", "/v0/letters", ll)
                if s in (200, 201):
                    confirmed.append(ll["id"])
            except Exception:
                break
            i += 1
        cc_.close()
    wt = threading.Thread(target=writer)
    wt.start()
    time.sleep(1.0)
    srv.stop(signal.SIGKILL)
    kill_at.set()
    wt.join(10)
    srv.start()
    c_admin = Conn(port, admin)
    lost = 0
    for i in confirmed:
        s, _ = c_admin.req("GET", "/v0/letters/" + urllib.parse.quote(i))
        lost += s != 200
    rep.add("3", "SIGKILL 전 확정(2xx) 편지 유실", "%d / %d" % (lost, len(confirmed)), lost == 0)
    rep.add("3", "SIGKILL 뒤 무결성", backup.verify(db)[0], backup.verify(db)[0])

    # --- 4b. 복원 -------------------------------------------------------------
    print("▶ 4b. 다른 경로로 복원·대조", flush=True)
    restored = d / "restored.sqlite3"
    _, _, rinfo = backup.restore(bk, restored)
    rep.add("4", "복원본 편지·ack·토큰 = 백업 시점", "%d·%d·%d" % (rinfo["letters"], rinfo["acks"],
            rinfo["tokens"]), (rinfo["letters"], rinfo["acks"], rinfo["tokens"])
            == (info["letters"], info["acks"], info["tokens"]))
    port2 = free_port()
    srv2 = ServerProc(restored, port2, d / "server2.log")
    srv2.start()
    c2 = Conn(port2, admin)
    since, n, ids = "0", 0, set()
    while True:
        s, r = c2.req("GET", "/v0/export?since=%s&limit=500" % since)
        for x in r["letters"]:
            ids.add(x["id"])
        n += len(r["letters"])
        since = r["next_cursor"]
        if not r["has_more"]:
            break
    rep.add("4", "복원 서버 export 통수 = 백업 시점", "%d / %d" % (n, info["letters"]),
            n == info["letters"] == len(ids))
    with sent_lock:
        sent_ids = set(sent)
    rep.add("4", "보낸 편지가 복원본에 모두 있음", "%d / %d" % (len(sent_ids & ids), len(sent_ids)),
            sent_ids <= ids)
    bc = Conn(port2, tokens[boards[0]])
    s, r = bc.req("GET", "/v0/boards/%s/letters?state=unread" % boards[0].replace(":", "__"))
    bc.close()
    rep.add("4", "복원 서버에서 게시판 토큰 인증", s, s == 200)
    c2.close()
    srv2.stop()
    c_admin.close()
    srv.stop()
    tmp.cleanup()
    return rep


def _cpu(pid):
    """프로세스 누적 CPU 초 (ps). 없으면 None."""
    try:
        out = subprocess.run(["ps", "-o", "time=", "-p", str(pid)], capture_output=True,
                             text=True).stdout.strip()
    except OSError:
        return None
    if not out:
        return None
    parts = out.replace("-", ":").split(":")
    try:
        secs = 0.0
        for p in parts:
            secs = secs * 60 + float(p)
        return secs
    except ValueError:
        return None


def main(argv=None):
    ap = argparse.ArgumentParser(description="board-mail 부하·복구 시험")
    ap.add_argument("--boards", type=int, default=80)
    ap.add_argument("--seed", type=int, default=3000, help="미리 채울 편지 수")
    ap.add_argument("--live", type=int, default=600, help="감시 중 보낼 편지 수")
    ap.add_argument("--rate", type=float, default=20, help="감시 중 초당 발송")
    ap.add_argument("--conc", type=int, default=16, help="채우기 동시 연결")
    ap.add_argument("--wait", type=int, default=25, help="긴 폴링 wait 초")
    ap.add_argument("--random-seed", type=int, default=261105)
    ap.add_argument("--quick", action="store_true", help="축소판(약 20초)")
    ap.add_argument("--out", help="마크다운 결과 파일")
    a = ap.parse_args(argv)
    if a.quick:
        a.seed, a.live, a.rate = 600, 150, 30
    t0 = time.monotonic()
    rep = run(a)
    title = "board-mail 부하·복구 시험 — %d게시판 · 채움 %d · 실시간 %d @%g/s (%.0fs)" % (
        a.boards, a.seed, a.live, a.rate, time.monotonic() - t0)
    md = rep.markdown(title)
    print()
    print(md)
    if a.out:
        pathlib.Path(a.out).write_text(md, encoding="utf-8")
    return 0 if rep.fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
