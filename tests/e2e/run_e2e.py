#!/usr/bin/env python3
"""board-mail e2e — SPEC 공통 측정 항목을 실제 서버로 잰다.

  S1 latency   전달 지연 중앙값/최대 (올리기 → 수신 쪽 ack 완료), 커서 폴링·unread 폴링 두 방식
  S2 noloss    누락 0 · 중복 0 (동시 발신 · to/cc/방송 · 같은 id 재전송 · 폴링 중 쓰기)
  S3 restart   서버 재시작 후 복구 (SIGTERM · 쓰는 중 SIGKILL · 폴링 클라이언트 재접속 회수)
  S4 fallback  서버 내림 → iCloud 마크다운 편지 폴백 → 복구 뒤 reconcile.py 같은 id 대조(재실행 무변화)
  S5 load      80게시판 동시 폴링 부하 (요청 응답 시간 · 오류 · 부하 중 전달 지연)
  S6 mask      비밀 마스킹 (WP5 최소) · S7 auth 게시판 권한 분리 (WP1)

쓰는 법: README.md. 기본은 목 서버(mock_server.py)로 하네스 자기시험.
  python3 tests/e2e/run_e2e.py                               # 목 서버, 전 시나리오
  python3 tests/e2e/run_e2e.py --server-cmd "{python} server/app.py --port {port} --db {db} --tokens {tokens}"
  python3 tests/e2e/run_e2e.py --quick                       # 축소판(약 1분)
반환: 0=모든 합격 기준 통과 · 1=불합격 있음 · 2=실행 오류
"""
import argparse
import collections
import datetime
import json
import os
import random
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bm  # noqa: E402
import fallback as fb  # noqa: E402
import reconcile as rc  # noqa: E402

MOCK = "{python} " + os.path.join(bm.HERE, "mock_server.py") + " --port {port} --db {db} --tokens {tokens}"


# ───────────────────────── 실행 문맥 ─────────────────────────

class Ctx:
    def __init__(self, a):
        self.a = a
        self.dir = a.workdir or tempfile.mkdtemp(prefix="bm-e2e-")
        os.makedirs(self.dir, exist_ok=True)
        self.tokens_file = os.path.join(self.dir, "tokens.json")
        self.addrs = ([f"proj:e2e-s{i}" for i in range(4)] + [f"proj:e2e-r{i}" for i in range(6)]
                      + ["proj:e2e-lat", "proj:e2e-lat2", "proj:e2e-lat3", "proj:e2e-rs", "proj:e2e-fb", "proj:e2e-mask"]
                      + [f"proj:load-{i:02d}" for i in range(a.load_boards)])
        if a.provision_cmd:
            t = provision(a, self.dir, self.addrs)
            with open(self.tokens_file, "w", encoding="utf-8") as fh:
                json.dump(t, fh, ensure_ascii=False, indent=1)
        elif a.tokens:
            t = json.load(open(a.tokens, encoding="utf-8"))
            missing = [x for x in self.addrs if x not in t["boards"]]
            if missing:
                raise SystemExit(f"--tokens 에 없는 게시판 {len(missing)}개: {missing[:5]} …")
            shutil.copy(a.tokens, self.tokens_file)
        else:
            t = {"admin": "adm-" + secrets.token_hex(16),
                 "boards": {x: "brd-" + secrets.token_hex(16) for x in self.addrs}}
            with open(self.tokens_file, "w", encoding="utf-8") as fh:
                json.dump(t, fh, ensure_ascii=False, indent=1)
        self.admin_token = a.admin_token or t["admin"]
        self.tok = t["boards"]
        self.server = None
        if a.base_url:
            self.base = a.base_url
        else:
            port = a.port or bm.free_port()
            self.server = bm.Server(a.server_cmd or MOCK, port, self.dir, self.tokens_file,
                                    os.path.join(self.dir, "server.log"))
            self.base = self.server.url

    def c(self, addr, timeout=None):
        return bm.Client(self.base, self.tok[addr], timeout or self.a.timeout)

    def admin(self):
        return bm.Client(self.base, self.admin_token, self.a.timeout)


def provision(a, workdir, addrs):
    """서버 쪽 토큰 발급 CLI 로 게시판마다 토큰을 받는다(서버 시작 전, 같은 DB).

    --provision-cmd       "{python} …/server/admin.py --db {db} issue {addr} --json"
    --provision-admin-cmd "{python} …/server/admin.py --db {db} issue --admin --json"
    표준출력 마지막 줄이 JSON 이면 그 "token", 아니면 그 줄 자체를 토큰으로 본다.
    """
    db = os.path.join(workdir, "board.db")

    def run(tpl, addr=""):
        cmd = tpl.format(python=sys.executable, db=db, dir=workdir, repo=bm.REPO, addr=addr)
        out = subprocess.run(shlex.split(cmd), capture_output=True, text=True, cwd=bm.REPO)
        if out.returncode:
            raise SystemExit(f"토큰 발급 실패({addr or 'admin'}): {out.stderr.strip()[:300]}")
        line = [x for x in out.stdout.strip().splitlines() if x.strip()][-1]
        try:
            return json.loads(line)["token"]
        except (ValueError, KeyError, TypeError):
            return line.strip()
    t0 = time.monotonic()
    boards = {x: run(a.provision_cmd, x) for x in addrs}
    adm = run(a.provision_admin_cmd) if a.provision_admin_cmd else a.admin_token
    print(f"  토큰 {len(boards)}+1개 발급 ({time.monotonic() - t0:.1f}s)", flush=True)
    return {"admin": adm, "boards": boards}


class Result:
    def __init__(self, key, title):
        self.key, self.title = key, title
        self.checks, self.metrics, self.notes = [], {}, []
        self.error = None
        self.skipped = None

    def check(self, item, value, criterion, ok, hard=True):
        self.checks.append({"item": item, "value": value, "criterion": criterion,
                            "pass": bool(ok), "hard": hard})
        return ok

    @property
    def passed(self):
        return self.error is None and self.skipped is None and all(c["pass"] for c in self.checks if c["hard"])

    def to_json(self):
        return {"key": self.key, "title": self.title, "passed": self.passed, "skipped": self.skipped,
                "error": self.error, "checks": self.checks, "metrics": self.metrics, "notes": self.notes}


def f3(x):
    return None if x is None else round(x, 3)


def sec(x):
    return "—" if x is None else f"{x:.3f}s"


# ───────────────────────── 폴링 수신자 ─────────────────────────

class Poller(threading.Thread):
    """한 게시판을 interval 초마다 본다. 새 편지마다 ack 하고 ack 완료 시각을 남긴다.

    mode=cursor: since=<cursor> 로 새 것만 / mode=unread: state=unread 전체를 보고 ack 로 치운다.
    mode=both: since=<cursor>&state=unread (wp2-client board_watch 와 같은 질의).
    오류(서버 내려감 등)는 세고 계속 돈다 — 재접속 회수 확인용.
    """

    def __init__(self, ctx, addr, interval, mode="cursor", jitter=True, timeout=None, start_cursor="baseline", wait=None):
        super().__init__(daemon=True)
        self.ctx, self.addr, self.interval, self.mode = ctx, addr, interval, mode
        self.cl = ctx.c(addr, timeout)
        self.stop_evt = threading.Event()
        self.lock = threading.Lock()
        self.seen = {}           # id → 본 횟수
        self.acked_at = {}       # id → monotonic (ack 응답 받은 때)
        self.req_times, self.errors, self.err_samples = [], 0, []
        self.jitter = jitter
        self.cursor = None
        self.ready = threading.Event()
        self.start_cursor = start_cursor
        self.wait = wait                 # 긴 폴링(API v1 ⊕ wait=초): 빈 답이면 바로 다시 묻는다
        if wait:
            self.cl.timeout = max(self.cl.timeout, wait + 10)

    def _timed(self, fn, *a, **k):
        t0 = time.monotonic()
        try:
            return fn(*a, **k)
        finally:
            with self.lock:
                self.req_times.append(time.monotonic() - t0)

    def run(self):
        if self.mode in ("cursor", "both") and self.start_cursor == "baseline":
            while not self.stop_evt.is_set():
                try:
                    _, self.cursor, _ = self.cl.list_all(self.addr)
                    break
                except Exception as e:
                    self._err(e)
                    time.sleep(0.2)
        self.ready.set()
        if self.jitter:
            self.stop_evt.wait(random.random() * self.interval)
        while not self.stop_evt.is_set():
            t0 = time.monotonic()
            try:
                self.poll_once()
            except Exception as e:
                self._err(e)
                self.stop_evt.wait(max(self.interval, 0.5))
                continue
            # 짧은 폴링이면 쉰다. 긴 폴링인데 서버가 바로 빈 답을 줬으면(wait 무시) 짧은 폴링처럼 쉰다(board_watch 와 같은 규칙)
            if not self.wait or time.monotonic() - t0 < 0.2:
                self.stop_evt.wait(self.interval)

    def _err(self, e):
        with self.lock:
            self.errors += 1
            if len(self.err_samples) < 5:
                self.err_samples.append(str(e)[:160])

    def poll_once(self):
        while True:
            if self.mode == "cursor":
                ls, nxt = self._timed(self.cl.list_page, self.addr, since=self.cursor, wait=self.wait)
            elif self.mode == "both":     # wp2-client board_watch 방식: since + state=unread
                ls, nxt = self._timed(self.cl.list_page, self.addr, since=self.cursor, state="unread")
            else:
                ls, nxt = self._timed(self.cl.list_page, self.addr, state="unread")
            fresh = []
            for it in ls:
                lid = bm.lid_of(it)
                with self.lock:
                    self.seen[lid] = self.seen.get(lid, 0) + 1
                    first = lid not in self.acked_at
                if first:
                    fresh.append(lid)
            for lid in fresh:
                self._timed(self.cl.ack, lid)
                with self.lock:
                    self.acked_at.setdefault(lid, time.monotonic())
            if self.mode in ("cursor", "both"):
                done = not ls or nxt is None or nxt == self.cursor
                if nxt is not None:
                    self.cursor = nxt
            else:
                done = not fresh
            if done:
                return

    def stop(self):
        self.stop_evt.set()
        self.join(0.5 if self.wait else 10)    # 긴 폴링 중인 스레드는 기다리지 않는다(데몬)


def wait_until(pred, timeout, step=0.05):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        time.sleep(step)
    return pred()


def post_retry(cl, d, deadline, stats=None, gap=0.05):
    """같은 id 로 될 때까지 다시 보낸다(서버 내려가 있어도). 성공 시 응답, deadline 넘기면 None."""
    while time.monotonic() < deadline:
        try:
            return cl.post(d)
        except Exception:
            if stats is not None:
                stats["post_fail"] = stats.get("post_fail", 0) + 1
            time.sleep(gap)
    return None


# ───────────────────────── 시나리오 ─────────────────────────

def s1_latency(ctx, R):
    a = ctx.a
    poll = a.poll
    lim_med, lim_max = poll + a.lat_slack, 2 * poll + 2 * a.lat_slack
    for mode, recv in (("cursor", "proj:e2e-lat"), ("unread", "proj:e2e-lat2"), ("both", "proj:e2e-lat3")):
        p = Poller(ctx, recv, poll, mode)
        p.start()
        p.ready.wait(10)
        snd = ctx.c("proj:e2e-s0")
        t_post, fail = {}, 0
        for i in range(a.lat_n):
            lid = bm.new_id("proj:e2e-s0")
            t_post[lid] = time.monotonic()
            try:
                snd.post(bm.letter("proj:e2e-s0", [recv], subject=f"lat {mode} {i}", body=f"n={i}", lid=lid))
            except Exception:
                fail += 1
            time.sleep(random.uniform(0.05, poll * 1.3))
        wait_until(lambda: all(x in p.acked_at for x in t_post), poll * 3 + 5)
        p.stop()
        lat = [p.acked_at[x] - t_post[x] for x in t_post if x in p.acked_at]
        s = bm.summarize(lat)
        missing = [x for x in t_post if x not in p.acked_at]
        dup = [x for x, n in p.seen.items() if n > 1 and x in t_post]
        R.metrics[mode] = {"latency": {k: f3(v) for k, v in s.items()}, "post_fail": fail,
                           "poll_errors": p.errors, "requests": len(p.req_times)}
        lab = {"cursor": "커서", "unread": "unread", "both": "커서+unread"}[mode]
        R.check(f"[{lab}] 전달 지연 중앙값 (n={s['n']}, 폴링 {poll}s)", sec(s.get("median")),
                f"≤ {lim_med:.1f}s (잠정)", s["n"] and s["median"] <= lim_med)
        R.check(f"[{lab}] 전달 지연 최대", sec(s.get("max")), f"≤ {lim_max:.1f}s (잠정)",
                s["n"] and s["max"] <= lim_max)
        R.check(f"[{lab}] 누락", len(missing), "0", not missing and not fail)
        R.check(f"[{lab}] 중복 수신", len(dup), "0", not dup)


def s2_noloss(ctx, R):
    a = ctx.a
    rec = [f"proj:e2e-r{i}" for i in range(6)]
    snds = [f"proj:e2e-s{i}" for i in range(4)]
    pollers = {r: Poller(ctx, r, 0.3, "cursor") for r in rec}
    for p in pollers.values():
        p.start()
    for p in pollers.values():
        p.ready.wait(10)
    sent, lock = {}, threading.Lock()   # id → 받아야 할 게시판 집합
    sent_from = {}
    resp_ids, errs, dup_flags = [], [], []

    def sender(frm, n):
        cl = ctx.c(frm)
        mine = []
        for i in range(n):
            if random.random() < 0.1:
                to, cc = ["all"], []
            else:
                to = random.sample(rec, random.randint(1, 2))
                cc = random.sample([x for x in rec if x not in to], random.randint(0, 1))
            lid = bm.new_id(frm)
            d = bm.letter(frm, to, cc, subject=f"noloss {i}", body=f"{lid}\n한글 본문 ✅", lid=lid)
            want = set(rec) if to == ["all"] else set(to) | set(cc)
            with lock:
                sent[lid] = want
                sent_from[lid] = frm
            try:
                r = cl.post(d)
                resp_ids.append((lid, (r or {}).get("id")))
            except Exception as e:
                errs.append(str(e)[:120])
            mine.append(d)
            if random.random() < 0.2:      # 재시도 흉내: 같은 id 재전송(곧바로)
                try:
                    r2 = cl.post(d)
                    dup_flags.append((r2 or {}).get("id") == lid)
                except Exception as e:
                    errs.append("retry " + str(e)[:120])
        for d in random.sample(mine, max(1, len(mine) // 10)):   # 늦은 재전송
            try:
                cl.post(d)
            except Exception as e:
                errs.append("late " + str(e)[:120])

    def racer(n):
        """같은 id 를 두 스레드가 동시에 올리는 경합."""
        for i in range(n):
            frm = "proj:e2e-s3"
            lid = bm.new_id(frm)
            d = bm.letter(frm, ["proj:e2e-r0"], subject=f"race {i}", body=f"race {lid}", lid=lid)
            with lock:
                sent[lid] = {"proj:e2e-r0"}
            ts = [threading.Thread(target=lambda: _quiet(ctx.c(frm).post, d)) for _ in range(3)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()

    per = a.noloss_n // len(snds)
    ths = [threading.Thread(target=sender, args=(s, per)) for s in snds] + [threading.Thread(target=racer, args=(10,))]
    t0 = time.monotonic()
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    R.metrics["post_seconds"] = f3(time.monotonic() - t0)

    def caught_up():
        return all(all(x in pollers[r].seen for x, w in sent.items() if r in w) for r in rec)
    wait_until(caught_up, 20)
    for p in pollers.values():
        p.stop()

    miss_poll = dup_poll = 0
    miss_full = dup_full = 0
    unread_left = 0
    pages = 0
    ghost = 0          # 모르는 id 로 생긴 우리 편지 사본(멱등 깨짐 — 서버가 재전송에 새 id 를 붙임)
    for r in rec:
        want = {x for x, w in sent.items() if r in w}
        got = pollers[r].seen
        miss_poll += len(want - set(got))
        dup_poll += sum(1 for x in want if got.get(x, 0) > 1)
        full, _, pg = ctx.c(r).list_all(r)
        pages += pg
        cnt = {}
        for it in full:
            cnt[bm.lid_of(it)] = cnt.get(bm.lid_of(it), 0) + 1
        miss_full += len(want - set(cnt))
        for it in full:        # 본문 첫 줄(또는 "race <id>")에 원래 id 를 적어 두었다
            b0 = str(it.get("body_md", "")).split("\n")[0].replace("race ", "")
            if b0 in sent and bm.lid_of(it) != b0:
                ghost += 1
        dup_full += sum(1 for x in want if cnt.get(x, 0) > 1)
        un, _, _ = ctx.c(r).list_all(r, state="unread")
        unread_left += len(want & {bm.lid_of(i) for i in un})
    total = sum(len(w) for w in sent.values())
    R.metrics.update({"letters": len(sent), "deliveries": total, "post_errors": len(errs),
                      "err_samples": errs[:3], "full_list_pages": pages})
    R.check(f"누락 — 폴링 수신 ({len(sent)}통 · 배달 {total}건 · 발신 4+경합 1 스레드)", miss_poll, "0", miss_poll == 0)
    R.check("중복 — 폴링 수신", dup_poll, "0", dup_poll == 0)
    R.check("누락 — 전체 목록(처음부터 커서 끝까지)", miss_full, "0", miss_full == 0)
    R.check("중복 — 전체 목록 (같은 id 재전송·동시 재전송 포함)", dup_full, "0", dup_full == 0)
    R.check("중복 — 다른 id 로 생긴 같은 내용 사본", ghost, "0", ghost == 0)
    bad_resp = sum(1 for lid, rid in resp_ids if rid != lid)
    R.check("올리기 응답 id = 보낸 id", bad_resp, "0", bad_resp == 0)
    R.check("같은 id 재전송 응답이 같은 id", f"{sum(dup_flags)}/{len(dup_flags)}", "전부",
            all(dup_flags))
    R.check("올리기 오류", len(errs), "0", not errs)
    R.check("ack 후 unread 잔여", unread_left, "0", unread_left == 0)
    # 접두어 없는 이름 · 내가 보낸 방송
    s0 = ctx.c("proj:e2e-s0")
    bare = bm.new_id("proj:e2e-s0")
    s0.post(bm.letter("proj:e2e-s0", ["e2e-r3"], subject="bare", body="접두어 없는 이름", lid=bare))
    r3 = {bm.lid_of(x) for x in ctx.c("proj:e2e-r3").list_all("proj:e2e-r3")[0]}
    R.check("접두어 없는 이름 `e2e-r3` 앞 편지 → proj:e2e-r3 게시판", bare in r3, "True", bare in r3)
    own = [x for x, w in sent.items() if w == set(rec)]          # 방송(수신 6곳 전부)
    own_seen = [x for x in own if x in _board_of(ctx, sent_from[x])]
    R.check(f"내가 보낸 방송({len(own)}통)은 내 게시판에 안 뜸", len(own_seen), "0", not own_seen and len(own) > 0)


def _board_of(ctx, addr, _cache={}):
    if addr not in _cache:
        _cache[addr] = {bm.lid_of(x) for x in ctx.c(addr).list_all(addr)[0]}
    return _cache[addr]


def _quiet(fn, *a):
    try:
        return fn(*a)
    except Exception:
        return None


def s3_restart(ctx, R):
    if not ctx.server:
        R.skipped = "--base-url 외부 서버 — 재시작을 하네스가 못 한다"
        return
    a, srv = ctx.a, ctx.server
    rcv, frm = "proj:e2e-rs", "proj:e2e-s0"
    snd, rc_ = ctx.c(frm), ctx.c(rcv)
    watcher = Poller(ctx, rcv, 0.5, "cursor", timeout=2.0)
    watcher.start()
    watcher.ready.wait(10)
    ids = []
    for i in range(a.restart_n):
        lid = bm.new_id(frm)
        snd.post(bm.letter(frm, [rcv], subject=f"rs {i}", body=f"before restart {i}", lid=lid))
        ids.append(lid)
    wait_until(lambda: all(x in watcher.acked_at for x in ids), 10)
    # watcher 가 전부 ack 했으므로, 별도 미처리분을 만든다: 다른 수신자 r5 에게 보내고 절반만 ack
    half_ids = []
    for i in range(a.restart_n):
        lid = bm.new_id(frm)
        snd.post(bm.letter(frm, ["proj:e2e-r5"], subject=f"rs-unread {i}", body="x", lid=lid))
        half_ids.append(lid)
    r5 = ctx.c("proj:e2e-r5")
    for lid in half_ids[: len(half_ids) // 2]:
        r5.ack(lid)
    _, c_mid, _ = r5.list_all("proj:e2e-r5")

    # ── ① SIGTERM 정상 재시작 ──
    srv.stop(signal.SIGTERM)
    t_down = time.monotonic()
    rec1 = srv.start()
    R.metrics["sigterm_restart_to_health_s"] = f3(rec1)
    R.metrics["sigterm_downtime_s"] = f3(time.monotonic() - t_down)
    got_ok = sum(1 for x in ids + half_ids if _quiet(snd.get, x) is not None)
    R.check("SIGTERM 재시작 → health 응답", sec(rec1), f"≤ {a.recover_limit:.0f}s", rec1 <= a.recover_limit)
    R.check("재시작 후 편지 보존 (GET id)", f"{got_ok}/{len(ids) + len(half_ids)}", "전부",
            got_ok == len(ids) + len(half_ids))
    un, _, _ = r5.list_all("proj:e2e-r5", state="unread")
    un_ids = {bm.lid_of(i) for i in un} & set(half_ids)
    R.check("재시작 후 미처리(unread) 상태 보존", f"{len(un_ids)}/{len(half_ids) - len(half_ids) // 2}",
            "ack 안 한 것 = unread, ack 한 것 ≠ unread", un_ids == set(half_ids[len(half_ids) // 2:]))
    new5 = []
    for i in range(5):
        lid = bm.new_id(frm)
        snd.post(bm.letter(frm, ["proj:e2e-r5"], subject=f"after {i}", body="after", lid=lid))
        new5.append(lid)
    after, _, _ = r5.list_all("proj:e2e-r5", since=c_mid)
    aft = {bm.lid_of(i) for i in after}
    R.check("재시작 전 커서로 이어 받기", f"새 {len(aft & set(new5))}/5 · 옛것 {len(aft & set(half_ids))}",
            "새 5 · 옛것 0", aft & set(new5) == set(new5) and not (aft & set(half_ids)))

    # ── ② 쓰는 중 SIGKILL ──
    stats, confirmed, lock = {}, [], threading.Lock()
    plan = [bm.new_id(frm) for _ in range(a.restart_n)]
    gaps = []

    def writer():
        dl = time.monotonic() + 60
        for i, lid in enumerate(plan):
            t0 = time.monotonic()
            r = post_retry(snd, bm.letter(frm, [rcv], subject=f"kill {i}", body=f"during kill {i}", lid=lid), dl, stats)
            gaps.append(time.monotonic() - t0)
            if r is not None:
                with lock:
                    confirmed.append(lid)
            time.sleep(0.03)
    w = threading.Thread(target=writer)
    w.start()
    wait_until(lambda: len(confirmed) >= max(2, len(plan) // 4), 10)
    n_before_kill = len(confirmed)
    srv.kill()
    time.sleep(1.0)
    rec2 = srv.start()
    w.join(70)
    R.metrics["sigkill"] = {"restart_to_health_s": f3(rec2), "confirmed_before_kill": n_before_kill,
                            "post_fail_while_down": stats.get("post_fail", 0),
                            "max_post_wait_s": f3(max(gaps) if gaps else None)}
    R.check("쓰는 중 SIGKILL → health 응답", sec(rec2), f"≤ {a.recover_limit:.0f}s", rec2 <= a.recover_limit)
    R.check("정말 쓰는 중에 죽였나 (죽일 때 확정 < 전체 · 다운 중 실패 > 0)",
            f"확정 {n_before_kill}/{len(plan)} · 실패 {stats.get('post_fail', 0)}", "< 전체 · > 0",
            0 < n_before_kill < len(plan) and stats.get("post_fail", 0) > 0)
    wait_until(lambda: all(x in watcher.acked_at for x in plan), 10)
    watcher.stop()
    full, _, _ = rc_.list_all(rcv)
    cnt = {}
    for it in full:
        cnt[bm.lid_of(it)] = cnt.get(bm.lid_of(it), 0) + 1
    lost_confirmed = [x for x in confirmed if x not in cnt]
    R.check("SIGKILL 전 확정(2xx) 편지 유실", len(lost_confirmed), "0", not lost_confirmed)
    allp = ids + plan
    miss = [x for x in allp if x not in cnt]
    dup = [x for x in allp if cnt.get(x, 0) > 1]
    R.check(f"재시도(같은 id) 후 누락 ({len(allp)}통)", len(miss), "0", not miss)
    R.check("재시도(같은 id) 후 중복", len(dup), "0", not dup)
    wmiss = [x for x in allp if x not in watcher.seen]
    wdup = [x for x in allp if watcher.seen.get(x, 0) > 1]
    R.metrics["watcher"] = {"errors_while_down": watcher.errors, "err_samples": watcher.err_samples[:2]}
    R.check("폴링 클라이언트 재접속 회수 — 누락", len(wmiss), "0", not wmiss)
    R.check("폴링 클라이언트 재접속 회수 — 중복", len(wdup), "0", not wdup)


def s4_fallback(ctx, R):
    if not ctx.server:
        R.skipped = "--base-url 외부 서버 — 서버를 내릴 수 없다"
        return
    srv = ctx.server
    vault = os.path.join(ctx.dir, "vault")
    if os.path.exists(vault):
        shutil.rmtree(vault)
    os.makedirs(os.path.join(vault, "_meta", "tools"))
    shutil.copy(os.path.join(bm.REPO, "reference", "inbox.py"), os.path.join(vault, "_meta", "tools", "inbox.py"))
    frm, rcv = "proj:e2e-s1", "proj:e2e-fb"
    snd = ctx.c(frm, timeout=2.0)
    up_ids, down_ids = [], []
    for i in range(5):
        w, _, lid = fb.send(snd, vault, bm.letter(frm, [rcv], cc=["proj:e2e-r0"], subject=f"fb up {i}",
                                                  body=f"서버 정상 {i}\n\n- 목록\n- 항목", impact="medium"))
        up_ids.append((w, lid))
    srv.stop(signal.SIGTERM)
    t0 = time.monotonic()
    for i in range(5):
        body = f"서버 다운 {i}" + ("\n토큰 sk-ant-api03-FAKEFAKEFAKEFAKE0000 노출" if i == 0 else "")
        w, _, lid = fb.send(snd, vault, bm.letter(frm, [rcv], subject=f"fb down {i}", body=body, impact="high"))
        down_ids.append((w, lid))
    R.metrics["fallback_5_letters_s"] = f3(time.monotonic() - t0)
    R.check("서버 정상 → 서버로 전달", sum(w == "server" for w, _ in up_ids), "5/5", all(w == "server" for w, _ in up_ids))
    R.check("서버 내림 → 볼트 마크다운 폴백", sum(w == "vault" for w, _ in down_ids), "5/5",
            all(w == "vault" for w, _ in down_ids))
    # 현행 inbox.py 가 폴백 편지를 그대로 읽는가
    out = subprocess.run([sys.executable, os.path.join(vault, "_meta", "tools", "inbox.py"), rcv],
                         capture_output=True, text=True).stdout
    seen = sum(fb.fname(lid) in out for _, lid in down_ids)
    R.check("폴백 편지를 현행 reference/inbox.py 가 인식", f"{seen}/5", "5/5", seen == 5)
    leaked = any("FAKEFAKEFAKEFAKE0000" in open(os.path.join(fb.box(vault), n), encoding="utf-8").read()
                 for n in os.listdir(fb.box(vault)))
    R.check("폴백 사본 비밀 마스킹", "노출" if leaked else "가림", "가림", not leaked)

    before = {lid: open(os.path.join(fb.box(vault), fb.fname(lid)), encoding="utf-8").read() for _, lid in down_ids}
    rec = srv.start()
    R.metrics["restart_to_health_s"] = f3(rec)
    adm = ctx.admin()
    toks = ctx.tok
    r1 = rc.reconcile(vault, adm, toks)
    R.metrics["reconcile_1"] = {k: (len(v) if isinstance(v, list) else v) for k, v in r1.items()}
    want_up = {lid for _, lid in down_ids}
    R.check("1차 대조: 볼트에만 있던 편지 → 서버로 올림", f"{len(set(r1['uploaded']) & want_up)}/5 (실패 {len(r1['upload_failed'])})",
            "5/5 · 실패 0", set(r1["uploaded"]) >= want_up and not r1["upload_failed"])
    want_w = {lid for _, lid in up_ids}
    R.check("1차 대조: 서버에만 있던 편지 → 볼트 사본", f"{len(set(r1['written']) & want_w)}/5", "5/5",
            set(r1["written"]) >= want_w)
    R.check("1차 대조: 불일치", len(r1["mismatch"]), "0", not r1["mismatch"])
    if r1["mismatch"]:
        R.notes.append("불일치 예: " + json.dumps(r1["mismatch"][:2], ensure_ascii=False)[:600])
    if r1["export_has_id_in_markdown"] is not None:
        R.check("export 마크다운에 같은 id 포함 (WP4)", r1["export_has_id_in_markdown"], "True",
                r1["export_has_id_in_markdown"], hard=False)
    kept = sum(open(os.path.join(fb.box(vault), fb.fname(lid)), encoding="utf-8").read()
               == before[lid].replace("board_sync: pending", "board_sync: synced") for lid in before)
    R.check("대조가 볼트 원본을 다시 쓰지 않음 (board_sync 한 줄만 바뀜)", f"{kept}/{len(before)}", "전부", kept == len(before))
    r2 = rc.reconcile(vault, adm, toks)
    ch2 = len(r2["uploaded"]) + len(r2["written"]) + len(r2["marked_synced"]) + len(r2["mismatch"])
    R.check("2차 대조(재실행): 변화·불일치", ch2, "0 (멱등)", ch2 == 0)
    R.check("서버·볼트 중복 id", len(r2["server_dup_ids"]) + len(r2["vault_dup_ids"]), "0",
            not r2["server_dup_ids"] and not r2["vault_dup_ids"])
    full, _, _ = ctx.c(rcv).list_all(rcv)
    cnt = {}
    for it in full:
        cnt[bm.lid_of(it)] = cnt.get(bm.lid_of(it), 0) + 1
    ten = [lid for _, lid in up_ids + down_ids]
    R.check("수신 게시판에 10통 각 1번", f"누락 {sum(x not in cnt for x in ten)} · 중복 {sum(cnt.get(x, 0) > 1 for x in ten)}",
            "누락 0 · 중복 0", all(cnt.get(x) == 1 for x in ten))
    # 대조가 실제로 불일치를 잡는가 — 볼트 사본 하나를 고쳐 본다
    p = os.path.join(fb.box(vault), fb.fname(up_ids[0][1]))
    orig = open(p, encoding="utf-8").read()
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(orig.replace("서버 정상 0", "서버 정상 0 (볼트에서 고침)"))
    r3 = rc.reconcile(vault, adm, toks, dry=True)
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(orig)
    R.check("일부러 고친 사본 1통 → 불일치로 검출", len(r3["mismatch"]), "1",
            len(r3["mismatch"]) == 1 and r3["mismatch"][0]["fields"] == ["body_md"])


def s5_load(ctx, R, wait=None):
    a = ctx.a
    boards = [f"proj:load-{i:02d}" for i in range(a.load_boards)]
    pollers = [Poller(ctx, b, a.load_poll, "cursor", wait=wait) for b in boards]
    for p in pollers:
        p.start()
    for p in pollers:
        p.ready.wait(20)
    for p in pollers:                      # 기준선 잡는 요청은 부하 통계에서 뺀다
        with p.lock:
            p.req_times.clear()
    if wait:
        try:
            h = bm.Client(ctx.base, None).health()
        except Exception:
            h = {}
        if "waiting" not in (h or {}):
            for p in pollers:
                p.stop()
            R.skipped = "서버가 긴 폴링(health.waiting)을 모름"
            return
    rss0 = ctx.server.rss_kb() if ctx.server else None
    t_post, to_of, post_err = {}, {}, []
    stop = threading.Event()

    def sender():
        clients = {}
        gap = 1.0 / a.load_rate
        nxt = time.monotonic()
        while not stop.is_set():
            frm, to = random.sample(boards, 2)
            cl = clients.setdefault(frm, ctx.c(frm))
            lid = bm.new_id(frm)
            t_post[lid] = time.monotonic()
            to_of[lid] = to
            try:
                cl.post(bm.letter(frm, [to], subject="load", body="부하 시험", lid=lid))
            except Exception as e:
                post_err.append(str(e)[:120])
            nxt += gap
            stop.wait(max(0, nxt - time.monotonic()))
    t0 = time.monotonic()
    s = threading.Thread(target=sender)
    s.start()
    time.sleep(a.load_duration / 2)
    try:
        waiting = bm.Client(ctx.base, None).health().get("waiting")
    except Exception:
        waiting = None
    time.sleep(a.load_duration / 2)
    stop.set()
    s.join()
    drain = a.load_poll * 2 + 5
    by = {p.addr: p for p in pollers}
    wait_until(lambda: all(x in by[to_of[x]].acked_at for x in t_post), drain)
    for p in pollers:
        p.stop()
    wall = time.monotonic() - t0
    rss1 = ctx.server.rss_kb() if ctx.server else None
    rt = [x for p in pollers for x in p.req_times]
    errs = sum(p.errors for p in pollers)
    lat = [by[to_of[x]].acked_at[x] - t_post[x] for x in t_post if x in by[to_of[x]].acked_at]
    miss = [x for x in t_post if x not in by[to_of[x]].acked_at]
    dup = [x for x in t_post if by[to_of[x]].seen.get(x, 0) > 1]
    rs, ls = bm.summarize(rt), bm.summarize(lat)
    R.metrics.update({"boards": len(boards), "poll_interval_s": a.load_poll, "duration_s": a.load_duration,
                      "letters": len(t_post), "poller_requests": len(rt), "req_per_s": f3(len(rt) / wall),
                      "req_time": {k: f3(v) for k, v in rs.items()}, "latency": {k: f3(v) for k, v in ls.items()},
                      "server_rss_kb": [rss0, rss1], "post_errors": len(post_err),
                      "err_samples": [e for p in pollers for e in p.err_samples][:3] + post_err[:2]})
    R.metrics["health_waiting_mid"] = waiting
    if wait:
        R.check(f"{len(boards)}게시판 긴 폴링 wait={wait} {a.load_duration:.0f}s — 요청 수",
                f"{len(rt)} ({len(rt) / wall:.1f} req/s)", f"< 짧은 폴링의 25% ({len(boards) / a.load_poll / 4:.0f} req/s)",
                len(rt) / wall < len(boards) / a.load_poll / 4)
        R.check("중간 /v0/health waiting (붙어 기다리는 감시 수)", waiting, f"≥ {int(len(boards) * 0.8)}",
                isinstance(waiting, int) and waiting >= len(boards) * 0.8)
    else:
        R.check(f"{len(boards)}게시판 × {a.load_poll}s 폴링 {a.load_duration:.0f}s — 요청 수",
                f"{len(rt)} ({len(rt) / wall:.1f} req/s)", "기록", True, hard=False)
        R.check("폴링 응답 시간 p95", sec(rs.get("p95")), f"≤ {a.load_p95:.2f}s (잠정)", rs["n"] and rs["p95"] <= a.load_p95)
    R.check("폴링 응답 시간 최대", sec(rs.get("max")), "기록", True, hard=False)
    R.check("요청 오류(폴링+올리기)", errs + len(post_err), "0", errs + len(post_err) == 0)
    lim = (1.0 + a.lat_slack) if wait else 2 * a.load_poll + 2 * a.lat_slack
    lmed = 0.5 if wait else a.load_poll + a.lat_slack
    R.check(f"부하 중 전달 지연 중앙값 (n={ls['n']})", sec(ls.get("median")), f"≤ {lmed:.1f}s (잠정)",
            ls["n"] and ls["median"] <= lmed)
    R.check("부하 중 전달 지연 최대", sec(ls.get("max")), f"≤ {lim:.1f}s (잠정)", ls["n"] and ls["max"] <= lim)
    R.check("부하 중 누락", len(miss), "0", not miss)
    R.check("부하 중 중복 수신", len(dup), "0", not dup)


def s6_mask(ctx, R):
    frm, rcv = "proj:e2e-s2", "proj:e2e-mask"
    fakes = ["sk-ant-" "api03-FAKEFAKEFAKEFAKE1234567890", "ghp_" "FAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKE"]
    lid = bm.new_id(frm)
    r = ctx.c(frm).post(bm.letter(frm, [rcv], subject="mask", body="키 " + fakes[0] + "\n깃 " + fakes[1], lid=lid))
    g = ctx.c(rcv).get(lid) or {}
    blob = json.dumps(g, ensure_ascii=False)
    ex, _ = ctx.admin().export_all()
    exb = json.dumps([x for x in ex if bm.lid_of(x) == lid], ensure_ascii=False)
    leaks = sum(f in blob for f in fakes) + sum(f in exb for f in fakes)
    R.check("비밀 패턴 2종 — 편지·export 에 원문 노출", leaks, "0", leaks == 0)
    mc = (r or {}).get("masked_count", g.get("masked_count"))
    R.check("masked_count 기록 (API v1 응답 필드)", mc, "≥ 2", isinstance(mc, int) and mc >= 2)


def s7_auth(ctx, R):
    c0 = ctx.c("proj:e2e-r0")

    def status(fn):
        try:
            fn()
            return 200
        except bm.HTTPFail as e:
            return e.status
    s_other = status(lambda: c0.list_page("proj:e2e-r1"))
    s_none = status(lambda: bm.Client(ctx.base, None).list_page("proj:e2e-r0"))
    s_bad = status(lambda: bm.Client(ctx.base, "wrong-token").list_page("proj:e2e-r0"))
    s_spoof = status(lambda: c0.post(bm.letter("proj:e2e-r1", ["proj:e2e-r2"], subject="spoof")))
    s_adm = status(lambda: ctx.admin().list_page("proj:e2e-r1"))
    R.check("남의 게시판 목록 (r0 토큰으로 r1)", s_other, "401/403", s_other in (401, 403))
    R.check("토큰 없음", s_none, "401", s_none == 401)
    R.check("틀린 토큰", s_bad, "401", s_bad == 401)
    R.check("남의 이름으로 올리기 (r0 토큰, from=r1)", s_spoof, "403", s_spoof == 403)
    R.check("관리자 토큰으로 아무 게시판", s_adm, "200", s_adm == 200)
    # 편지 단위 권한: r1 앞 편지를 r0 이 읽기·ack, 게시판 토큰으로 export, 같은 id·다른 from(409)
    lid = bm.new_id("proj:e2e-s1")
    ctx.c("proj:e2e-s1").post(bm.letter("proj:e2e-s1", ["proj:e2e-r1"], subject="auth", body="남의 편지", lid=lid))
    s_get = status(lambda: c0.get(lid))
    s_ack = status(lambda: c0.ack(lid))
    s_exp = status(lambda: c0.export_page())
    s_409 = status(lambda: ctx.c("proj:e2e-s2").post(bm.letter("proj:e2e-s2", ["proj:e2e-r1"], subject="x", lid=lid)))
    R.check("남의 편지 GET (r0 토큰, r1 앞 편지)", s_get, "403", s_get == 403)
    R.check("남의 편지 ack", s_ack, "403", s_ack == 403)
    R.check("게시판 토큰으로 /v0/export", s_exp, "403", s_exp == 403)
    R.check("같은 id · 다른 from 재전송", s_409, "409 id_conflict", s_409 == 409)
    un = {bm.lid_of(x) for x in ctx.c("proj:e2e-r1").list_all("proj:e2e-r1", state="unread")[0]}
    R.check("r0 의 거절된 ack 가 r1 읽음 상태를 안 바꿈", lid in un, "True(아직 안 읽음)", lid in un)


def s8_backup(ctx, R):
    """WP1 백업·복원: 서버가 도는 중 백업 → 더 받음 → 멈춤 → 복원 → 백업 시점까지 보존, 뒤의 것은 같은 id 재전송으로 회수."""
    a = ctx.a
    if not ctx.server or not a.wp1:
        R.skipped = "--wp1 서버가 아님(server/backup.py 필요)"
        return
    bk = os.path.join(os.path.abspath(a.wp1), "server", "backup.py")
    db = os.path.join(ctx.dir, "board.db")
    bdir = os.path.join(ctx.dir, "backups")
    frm, rcv = "proj:e2e-s2", "proj:e2e-r4"
    snd = ctx.c(frm)
    before, after = [], []
    for i in range(10):
        lid = bm.new_id(frm)
        snd.post(bm.letter(frm, [rcv], subject=f"bk {i}", body="백업 전", lid=lid))
        before.append(lid)
    ctx.c(rcv).ack(before[0])
    p = subprocess.run([sys.executable, bk, "backup", "--db", db, "--dir", bdir], capture_output=True, text=True)
    files = sorted(f for f in os.listdir(bdir) if f.endswith(".sqlite3")) if os.path.isdir(bdir) else []
    R.check("서버가 도는 중 backup", f"rc={p.returncode} · 파일 {len(files)}", "rc=0 · 1", p.returncode == 0 and len(files) == 1)
    if not files:
        R.notes.append("backup 출력: " + (p.stdout + p.stderr)[-300:])
        return
    f = os.path.join(bdir, files[-1])
    v = subprocess.run([sys.executable, bk, "verify", f], capture_output=True, text=True)
    R.check("backup verify", v.returncode, "0", v.returncode == 0)
    later = []
    for i in range(5):
        lid = bm.new_id(frm)
        d = bm.letter(frm, [rcv], subject=f"bk-after {i}", body="백업 뒤", lid=lid)
        snd.post(d)
        later.append(d)
    ctx.server.stop()
    r = subprocess.run([sys.executable, bk, "restore", f, "--db", db], capture_output=True, text=True)
    R.check("서버 멈춤 → restore", r.returncode, "0", r.returncode == 0)
    t = ctx.server.start()
    R.check("복원 뒤 기동 → health", sec(t), f"≤ {a.recover_limit:.0f}s", t <= a.recover_limit)
    got = {bm.lid_of(x) for x in ctx.c(rcv).list_all(rcv)[0]}
    un = {bm.lid_of(x) for x in ctx.c(rcv).list_all(rcv, state="unread")[0]}
    R.check("백업 시점 편지 보존 · 그 시점 ack 보존", f"{len(set(before) & got)}/10 · ack {before[0] not in un}", "10/10 · True",
            set(before) <= got and before[0] not in un)
    lost = [d["id"] for d in later if d["id"] not in got]
    R.check("백업 뒤 편지는 복원으로 사라짐(기대한 손실 — 기록)", f"{len(lost)}/5", "기록", True, hard=False)
    for d in later:                       # 회수: 보낸 쪽이 같은 id 로 다시(또는 볼트 대조 reconcile)
        snd.post(d)
    got2 = collections.Counter(bm.lid_of(x) for x in ctx.c(rcv).list_all(rcv)[0])
    ok = all(got2.get(d["id"]) == 1 for d in later) and all(got2.get(x) == 1 for x in before)
    R.check("같은 id 재전송으로 회수 → 15통 각 1번", ok, "True", ok)


SCEN = [("auth", "S7 권한 분리", s7_auth), ("latency", "S1 전달 지연", s1_latency),
        ("noloss", "S2 누락 0 · 중복 0", s2_noloss), ("mask", "S6 비밀 마스킹", s6_mask),
        ("restart", "S3 서버 재시작 후 복구", s3_restart), ("fallback", "S4 폴백 · reconcile", s4_fallback),
        ("load", "S5 80게시판 동시 폴링 부하", s5_load),
        ("backup", "S8 백업·복원 (WP1)", s8_backup),
        ("loadwait", "S5b 80게시판 긴 폴링(wait=25) 부하", lambda c, R: s5_load(c, R, wait=25))]


# ───────────────────────── 보고 ─────────────────────────

def write_report(ctx, results, out, t_start):
    os.makedirs(out, exist_ok=True)
    meta = {"started_kst": t_start, "finished_kst": datetime.datetime.now(bm.KST).isoformat(timespec="seconds"),
            "server_cmd": None if ctx.a.base_url else (ctx.a.server_cmd or "mock_server.py"),
            "base_url": ctx.base, "python": sys.version.split()[0], "platform": sys.platform,
            "quirks": sorted(bm.Client.quirks), "args": {k: v for k, v in vars(ctx.a).items() if "token" not in k}}
    try:
        meta["git"] = subprocess.run(["git", "-C", bm.REPO, "log", "-1", "--format=%h %s"],
                                     capture_output=True, text=True).stdout.strip()
    except Exception:
        pass
    with open(os.path.join(out, "results.json"), "w", encoding="utf-8") as fh:
        json.dump({"meta": meta, "results": [r.to_json() for r in results]}, fh, ensure_ascii=False, indent=2)
    L = [f"# board-mail e2e 결과 — {meta['finished_kst']}", "",
         f"- 서버: `{meta['server_cmd'] or meta['base_url']}`",
         f"- 커밋: `{meta.get('git', '?')}` · Python {meta['python']} · {meta['platform']}",
         *(getattr(ctx, "header", None) or [f"- 폴링 {ctx.a.poll}s · 부하 {ctx.a.load_boards}게시판 × {ctx.a.load_poll}s × {ctx.a.load_duration:.0f}s"]),
         "- **잠정** 기준은 SPEC 「허용 상한 미확인(P0에서 정함)」이라 하네스 기본값이다.", ""]
    if meta["quirks"]:
        L += ["- 계약(API.md v0)과 다른 응답 모양을 흡수함: " + " · ".join(meta["quirks"]), ""]
    ok_all = bool(results) and all(r.passed for r in results)     # 건너뜀도 합격이 아니다
    known = [f"{r.title}: {c['item']}" for r in results for c in r.checks if not c["hard"] and not c["pass"] and "알려진 결함" in c["item"]]
    verdict = ('🟠 조건부 합격 — 알려진 결함 ' + str(len(known)) + '건' if known else '🟢 합격') if ok_all else '🔴 불합격 있음'
    L += [f"**종합: {verdict}**", ""] + [f"- 🟠 {k}" for k in known] + ["",
          "| 시나리오 | 항목 | 측정값 | 기준 | 판정 |", "|---|---|---|---|---|"]
    for r in results:
        if r.skipped:
            L.append(f"| {r.title} | — | 건너뜀: {r.skipped} | — | ⏭ (합격 아님) |")
            continue
        if r.error:
            L.append(f"| {r.title} | 실행 오류 | `{r.error.splitlines()[-1][:150]}` | — | 🔴 |")
        for c in r.checks:
            mark = ("✅" if c["pass"] else "🔴") if c["hard"] else ("ℹ️" if c["pass"] else "⚠️")
            L.append(f"| {r.title} | {c['item']} | {c['value']} | {c['criterion']} | {mark} |")
    L += ["", "ℹ️/⚠️ = 참고 항목(합격 판정에 안 들어감).", ""]
    for r in results:
        if r.notes:
            L += [f"- {r.title}: " + " / ".join(r.notes)]
    with open(os.path.join(out, "summary.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")
    return ok_all, "\n".join(L)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--server-cmd", help="서버 실행 템플릿. 자리표시자 {python} {port} {db} {dir} {tokens} {repo}")
    ap.add_argument("--wp1", metavar="저장소경로", help="wp1-server 체크아웃(server/ 가 있는 곳) — 서버·토큰 템플릿을 채운다. "
                    "현재 저장소면 '.'")
    ap.add_argument("--base-url", help="이미 떠 있는 서버(재시작·폴백 시나리오는 건너뜀)")
    ap.add_argument("--port", type=int)
    ap.add_argument("--tokens", help='{"admin": "...", "boards": {"proj:x": "..."}} — 없으면 만들어서 {tokens} 로 넘김')
    ap.add_argument("--admin-token")
    ap.add_argument("--provision-cmd", help="게시판 토큰 발급 템플릿 {python} {db} {addr} {dir} {repo}")
    ap.add_argument("--provision-admin-cmd", help="관리자 토큰 발급 템플릿")
    ap.add_argument("--workdir")
    ap.add_argument("--out", help="결과 폴더 (기본 tests/e2e/results/<시각>)")
    ap.add_argument("--only", help="쉼표 구분: " + ",".join(k for k, _, _ in SCEN))
    ap.add_argument("--quick", action="store_true", help="축소판")
    ap.add_argument("--timeout", type=float, default=10.0)
    ap.add_argument("--poll", type=float, default=1.0, help="S1 수신 폴링 간격")
    ap.add_argument("--lat-n", type=int, default=30)
    ap.add_argument("--lat-slack", type=float, default=1.0, help="잠정 지연 기준 여유(초)")
    ap.add_argument("--noloss-n", type=int, default=400)
    ap.add_argument("--restart-n", type=int, default=40)
    ap.add_argument("--recover-limit", type=float, default=10.0)
    ap.add_argument("--load-boards", type=int, default=80)
    ap.add_argument("--load-poll", type=float, default=2.0)
    ap.add_argument("--load-duration", type=float, default=60.0)
    ap.add_argument("--load-rate", type=float, default=2.0, help="부하 중 초당 편지")
    ap.add_argument("--load-p95", type=float, default=0.5)
    ap.add_argument("--seed", type=int)
    a = ap.parse_args()
    if a.out:
        a.out = os.path.abspath(a.out)      # 하위 프로세스(node 등)는 다른 cwd 에서 돈다
    if a.wp1:
        a.wp1 = os.path.abspath(a.wp1)
        sv = os.path.join(os.path.abspath(a.wp1), "server")
        if not os.path.isfile(os.path.join(sv, "app.py")):
            raise SystemExit(f"--wp1: {sv}/app.py 가 없다")
        a.server_cmd = a.server_cmd or f"{{python}} {sv}/app.py --port {{port}} --db {{db}} --quiet"
        a.provision_cmd = a.provision_cmd or f"{{python}} {sv}/admin.py --db {{db}} issue {{addr}} --json"
        a.provision_admin_cmd = a.provision_admin_cmd or f"{{python}} {sv}/admin.py --db {{db}} issue --admin --json"
    if a.quick:
        a.lat_n, a.noloss_n, a.restart_n, a.load_duration = 10, 120, 20, 15.0
    if a.seed is not None:
        random.seed(a.seed)
    t_start = datetime.datetime.now(bm.KST).isoformat(timespec="seconds")
    ctx = Ctx(a)
    out = a.out or os.path.join(bm.HERE, "results", datetime.datetime.now(bm.KST).strftime("%y%m%d-%H%M%S"))
    only = set(a.only.split(",")) if a.only else None
    results = []
    try:
        if ctx.server:
            ctx.server.start()
        bm.Client(ctx.base, None).health()
        for key, title, fn in SCEN:
            if only and key not in only:
                continue
            R = Result(key, title)
            print(f"▶ {title} …", flush=True)
            t0 = time.monotonic()
            try:
                if ctx.server and (ctx.server.proc is None or ctx.server.proc.poll() is not None):
                    ctx.server.start()
                fn(ctx, R)
            except Exception:
                R.error = traceback.format_exc()
                print(R.error, file=sys.stderr)
            R.metrics["scenario_seconds"] = f3(time.monotonic() - t0)
            mark = "⏭" if R.skipped else ("✅" if R.passed else "🔴")
            print(f"  {mark} {title} ({R.metrics['scenario_seconds']}s)"
                  + "".join(f"\n     {'✅' if c['pass'] else ('🔴' if c['hard'] else '⚠️')} {c['item']}: {c['value']}"
                            for c in R.checks), flush=True)
            results.append(R)
    finally:
        if ctx.server:
            ctx.server.stop()
            try:
                shutil.copy(ctx.server.log_path, os.path.join(out, "server.log")) if os.path.isdir(out) else None
            except Exception:
                pass
    ok, _ = write_report(ctx, results, out, t_start)
    if ctx.server:
        shutil.copy(ctx.server.log_path, os.path.join(out, "server.log"))
    print(f"\n결과: {os.path.relpath(out, bm.REPO)}/summary.md — {'🟢 합격' if ok else '🔴 불합격 있음'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
