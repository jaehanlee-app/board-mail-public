#!/usr/bin/env python3
"""장애 훈련 (WP9 앞당김 · 세션 G) — 실제 서버 프로세스를 죽이고 살리며 누락 0 · 중복 0 을 잰다.

    python3 tests/drills/run_drills.py                 # 전부
    python3 tests/drills/run_drills.py kill_restart same_id
    BM_SERVER_ROOT=../wp1 python3 tests/drills/run_drills.py

훈련
  kill_restart   쓰기·감시가 도는 중 서버 SIGKILL → 재시작 ×3. 발신은 같은 id 로 재시도(편지함 outbox 흉내),
                 감시는 자기 커서로 이어 받는다. 모든 수신 게시판이 모든 편지를 정확히 한 번 받는가.
  kill_mid_write 큰 편지(64KB) 100개를 동시에 쓰는 도중 SIGKILL. 재시작 후 integrity_check,
                 2xx 받은 편지는 전부 있는가(내구성), 수신자 없는 반쪽 편지 0, 같은 id 재전송 후 정확히 한 통.
  backup_restore 쓰는 중 온라인 백업 → 더 쓰고 → 서버 멈춤 → 복원 → 재시작. 백업분 보존, 백업 뒤 편지는
                 같은 id 재전송으로 메움, **복원 뒤 새 편지를 커서가 앞서 있던 감시가 받는가**.
  concurrent_100 100개 연결이 동시에(장벽) 편지 1통씩 ×5회 + 같은 편지에 동시 ack 100.
  same_id        같은 id 동시 50건·재시작 뒤 재전송·본문 바꿔 재전송·다른 발신자(409).
  slow_net       느린 망 흉내 프록시(왕복 지연·대역 제한·응답 중간 끊김) 너머 감시·발신,
                 반쯤 보낸 요청으로 연결을 붙잡는 클라이언트 200개(slowloris) 동안 정상 클라이언트 지연.

결과: tests/drills/results/<시각>/drills.json · drills.md
"""
import argparse
import json
import os
import pathlib
import random
import socket
import sqlite3
import subprocess
import sys
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "load"))
import bmload as bm  # noqa: E402


# ── 공통 행위자 ──────────────────────────────────────────────────────────────
class Watcher(threading.Thread):
    """board_watch.py 흉내: since=커서&state=unread, 본 편지 ack, 서버가 죽어도 계속 두드린다."""

    def __init__(self, base, board, token, cursor="0", interval=0.1, ack=True, base_fn=None):
        super().__init__(daemon=True)
        self.base, self.board, self.token = base, board, token
        self.base_fn = base_fn
        self.cursor, self.interval, self.ack = cursor, interval, ack
        self.seen = {}           # id → 서로 다른 seq 로 받은 횟수(2 이상 = 서버 쪽 중복)
        self.seqs = {}           # id → 처음 본 seq
        self.relisted = 0        # 같은 id·같은 seq 가 다시 나온 것(ack 가 실패해 unread 로 남음 — 클라이언트가 걸러냄)
        self.errors = 0
        self.stop_ev = threading.Event()
        self.last_ok = 0.0

    def run(self):
        c = None
        while not self.stop_ev.is_set():
            base = self.base_fn() if self.base_fn else self.base
            if c is None or c.base != base:
                c = bm.Conn(base, self.token, timeout=10)
            try:
                st, d = c.req("GET", "/v0/boards/%s/letters?since=%s&state=unread&limit=100"
                              % (bm.url_addr(self.board), self.cursor))
                if st != 200:
                    raise OSError("status %s" % st)
                for l in d["letters"]:
                    if self.seqs.get(l["id"]) == l["seq"]:
                        self.relisted += 1
                    else:
                        self.seqs.setdefault(l["id"], l["seq"])
                        self.seen[l["id"]] = self.seen.get(l["id"], 0) + 1
                    if self.ack:
                        c.req("POST", "/v0/letters/%s/ack" % l["id"], {})
                self.cursor = d["next_cursor"]
                self.last_ok = time.time()
                if d.get("has_more"):
                    continue
            except Exception:      # 끊김·불완전 응답(IncompleteRead)·빈 본문 모두 「실패, 다시」
                self.errors += 1
                c.close()
            self.stop_ev.wait(self.interval)
        if c:
            c.close()


class Sender(threading.Thread):
    """같은 id 로 될 때까지 재시도하는 발신기(편지함 outbox 흉내)."""

    def __init__(self, base, frm, token, targets, n, rate=20, size=600, base_fn=None, tag="s"):
        super().__init__(daemon=True)
        self.base, self.frm, self.token, self.targets = base, frm, token, targets
        self.base_fn = base_fn
        self.n, self.rate, self.size, self.tag = n, rate, size, tag
        self.sent = []          # (id, to) — 2xx 받은 것
        self.retries = 0
        self.dup_replies = 0
        self.stop_ev = threading.Event()

    def run(self):
        rnd = random.Random(self.frm + self.tag)
        c = None
        for i in range(self.n):
            to = [rnd.choice(self.targets)]
            lid = "%s_%s_%06d" % (self.tag, self.frm.replace(":", "__"), i)
            d = bm.letter(self.frm, to, lid, size=self.size)
            while not self.stop_ev.is_set():
                base = self.base_fn() if self.base_fn else self.base
                if c is None or c.base != base:
                    c = bm.Conn(base, self.token, timeout=10)
                try:
                    st, r = c.req("POST", "/v0/letters", d, retry=False)
                    if st in (200, 201):
                        if st == 200:
                            self.dup_replies += 1
                        self.sent.append((lid, to))
                        break
                    raise OSError("status %s" % st)
                except Exception:      # 응답을 못 받았다 — 같은 id 로 다시
                    self.retries += 1
                    c.close()
                    time.sleep(0.1)
            time.sleep(1.0 / self.rate)
        if c:
            c.close()


def check_delivery(sent, watchers):
    """(누락, 중복, 기대 전달 수). 방송은 쓰지 않는다 — to 는 한 게시판."""
    by_board = {w.board: w for w in watchers}
    missing = dup = expected = 0
    for lid, to in sent:
        for b in to:
            w = by_board.get(b)
            if w is None:
                continue
            expected += 1
            k = w.seen.get(lid, 0)
            if k == 0:
                missing += 1
            elif k > 1:
                dup += k - 1
    return missing, dup, expected


def db_check(path):
    c = sqlite3.connect(path)
    try:
        ok = c.execute("PRAGMA integrity_check").fetchone()[0]
        n = c.execute("SELECT COUNT(*) FROM letters").fetchone()[0]
        nid = c.execute("SELECT COUNT(DISTINCT id) FROM letters").fetchone()[0]
        orphan = c.execute("SELECT COUNT(*) FROM letters l WHERE NOT EXISTS"
                           " (SELECT 1 FROM recipients r WHERE r.letter_seq=l.seq)").fetchone()[0]
        mx = c.execute("SELECT COALESCE(MAX(seq),0) FROM letters").fetchone()[0]
    finally:
        c.close()
    return {"integrity": ok, "letters": n, "distinct_ids": nid, "orphans": orphan, "max_seq": mx}


def wait_drained(watchers, srv_base, timeout=20):
    """모든 감시 커서가 서버 끝에 닿고 한 바퀴 더 돌 때까지."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            _, h = bm.request(srv_base, "GET", "/v0/health")
            head = int(h["cursor"])
        except OSError:
            time.sleep(0.2)
            continue
        time.sleep(0.6)
        if all(time.time() - w.last_ok < 0.5 for w in watchers):
            # 커서는 자기 게시판 마지막 편지까지만 가므로 head 비교 대신 한 바퀴 더 확인
            return True
    return False


def setup(nboards, workdir):
    boards = bm.board_names(nboards)
    tok_path = pathlib.Path(workdir) / "tokens.json"
    toks = bm.make_tokens(boards, tok_path)
    srv = bm.ServerProc(workdir=workdir, tokens=tok_path)
    srv.start()
    return srv, boards, toks


# ── 훈련 ────────────────────────────────────────────────────────────────────
def drill_kill_restart(wd, cycles=3):
    srv, boards, toks = setup(20, wd)
    ws = [Watcher(srv.base, b, toks["boards"][b], interval=0.1) for b in boards]
    senders = [Sender(srv.base, b, toks["boards"][b], [x for x in boards if x != b], n=60,
                      rate=15, tag="kr") for b in boards[:6]]
    for t in ws + senders:
        t.start()
    downs = []
    for i in range(cycles):
        time.sleep(1.5)
        srv.kill()
        t0 = time.time()
        time.sleep(0.5)
        boot = srv.start()
        downs.append(round((time.time() - t0) * 1000))
    for s in senders:
        s.join(60)
    wait_drained(ws, srv.base)
    time.sleep(1)
    for w in ws:
        w.stop_ev.set()
    for w in ws:
        w.join()
    sent = [x for s in senders for x in s.sent]
    missing, dup, exp = check_delivery(sent, ws)
    srv.stop()
    dbc = db_check(srv.db)
    ok = missing == 0 and dup == 0 and dbc["letters"] == len({x[0] for x in sent}) \
        and dbc["integrity"] == "ok"
    return {"drill": "kill_restart", "ok": ok,
            "summary": "SIGKILL %d회(중단 %s ms) · 발신 %d통(재시도 %d · 중복응답 %d) · 전달 기대 %d · "
                       "누락 %d · 중복 %d (ack 실패로 다시 보인 것 %d — 같은 seq, 클라이언트가 거름) · DB %d통 · integrity %s"
                       % (cycles, "/".join(map(str, downs)), len(sent),
                          sum(s.retries for s in senders), sum(s.dup_replies for s in senders),
                          exp, missing, dup, sum(w.relisted for w in ws), dbc["letters"],
                          dbc["integrity"]),
            "detail": {"db": dbc, "watch_errors": sum(w.errors for w in ws)}}


def drill_kill_mid_write(wd):
    srv, boards, toks = setup(10, wd)
    N = 100
    plan = []
    for i in range(N):
        frm = boards[i % len(boards)]
        plan.append((frm, "kmw_%03d" % i, [boards[(i + 1) % len(boards)]]))
    confirmed, lock = set(), threading.Lock()
    killed = threading.Event()

    def post(frm, lid, to):
        c = bm.Conn(srv.base, toks["boards"][frm], timeout=10)
        try:
            st, _ = c.req("POST", "/v0/letters", bm.letter(frm, to, lid, size=64000), retry=False)
            if st in (200, 201):
                with lock:
                    confirmed.add(lid)
        except OSError:
            pass
        finally:
            c.close()

    ths = [threading.Thread(target=post, args=p) for p in plan]
    for t in ths:
        t.start()
    time.sleep(0.15)            # 쓰기 한가운데
    srv.kill()
    killed.set()
    for t in ths:
        t.join()
    at_kill = len(confirmed)
    dbc0 = db_check(srv.db)     # 서버 꺼진 채 바로 열어 본다(WAL 복구 포함)
    srv.start()
    # 응답 못 받은 것 재전송 + 받은 것도 일부 재전송(멱등 확인)
    redo = [p for p in plan if p[1] not in confirmed] + [p for p in plan if p[1] in confirmed][:10]
    dup_ok = 0
    for frm, lid, to in redo:
        st, r = bm.request(srv.base, "POST", "/v0/letters", toks["boards"][frm],
                           bm.letter(frm, to, lid, size=64000))
        if lid in confirmed and st == 200 and r.get("duplicate"):
            dup_ok += 1
    srv.stop()
    dbc = db_check(srv.db)
    present = set()
    c = sqlite3.connect(srv.db)
    present = {r[0] for r in c.execute("SELECT id FROM letters")}
    c.close()
    lost = len([x for x in confirmed if x not in present])
    ok = dbc0["integrity"] == "ok" and dbc0["orphans"] == 0 and lost == 0 \
        and dbc["letters"] == N and dbc["distinct_ids"] == N and dup_ok == min(10, at_kill)
    return {"drill": "kill_mid_write", "ok": ok,
            "summary": "64KB × %d 동시 쓰기 중 SIGKILL: 죽기 전 2xx %d통 · 재시작 직후 DB %d통 "
                       "(integrity %s · 반쪽 편지 %d · 2xx 받고 사라진 편지 %d) → 재전송 %d건 후 %d통 "
                       "(중복 0 — 2xx 받은 것 재전송 %d건 모두 duplicate)"
                       % (N, at_kill, dbc0["letters"], dbc0["integrity"], dbc0["orphans"], lost,
                          len(redo), dbc["letters"], dup_ok),
            "detail": {"db_after_kill": dbc0, "db_final": dbc}}


def drill_backup_restore(wd):
    srv, boards, toks = setup(10, wd)
    # 1) 시드 1000통
    seed = [Sender(srv.base, b, toks["boards"][b], [x for x in boards if x != b], n=100,
                   rate=1000, tag="br0") for b in boards]
    for s in seed:
        s.start()
    for s in seed:
        s.join()
    ws = [Watcher(srv.base, b, toks["boards"][b], interval=0.1) for b in boards]
    for w in ws:
        w.start()
    # 2) 쓰는 중 온라인 백업
    mid = [Sender(srv.base, b, toks["boards"][b], [x for x in boards if x != b], n=40, rate=40,
                  tag="br1") for b in boards]
    for s in mid:
        s.start()
    time.sleep(0.5)
    bdir = pathlib.Path(wd) / "backups"
    t0 = time.time()
    out = subprocess.run([sys.executable, "-m", "server.backup", "backup", "--db", srv.db,
                          "--dir", str(bdir)], cwd=str(srv.root), capture_output=True, text=True)
    backup_ms = (time.time() - t0) * 1000
    bfile = sorted(bdir.glob("board-mail-*.sqlite3"))[-1]
    for s in mid:
        s.join()
    wait_drained(ws, srv.base)
    before = db_check(srv.db)
    # 3) 멈춤 → 복원 → 재시작
    srv.stop()
    for w in ws:
        w.stop_ev.set()
    for w in ws:
        w.join()
    rs = subprocess.run([sys.executable, "-m", "server.backup", "restore", str(bfile), "--db",
                         srv.db], cwd=str(srv.root), capture_output=True, text=True)
    restored = db_check(srv.db)
    srv.start()
    # 감시는 복원 전 커서를 그대로 들고 다시 붙는다(상태 파일 흉내)
    ws2 = []
    for w in ws:
        w2 = Watcher(srv.base, w.board, w.token, cursor=w.cursor, interval=0.1)
        w2.seen, w2.seqs = dict(w.seen), dict(w.seqs)
        ws2.append(w2)
    for w in ws2:
        w.start()
    # 4) 복원 직후 세션들은 바로 새 편지를 보낸다(볼트 대조·재전송은 나중에 온다)
    post = [Sender(srv.base, b, toks["boards"][b], [x for x in boards if x != b], n=20, rate=50,
                   tag="br2") for b in boards]
    for s in post:
        s.start()
    for s in post:
        s.join()
    wait_drained(ws2, srv.base)
    time.sleep(1)
    # 5) 그다음 백업 뒤 편지를 같은 id 로 재전송(볼트 대조·outbox 흉내)
    all_sent = [x for s in seed + mid for x in s.sent]
    re_n = 0
    c = sqlite3.connect(srv.db)
    have = {r[0] for r in c.execute("SELECT id FROM letters WHERE id NOT LIKE 'br2_%'")}
    c.close()
    resend = [(lid, to) for lid, to in all_sent if lid not in have]
    for lid, to in resend:
        frm = [b for b in boards if "_" + b.replace(":", "__") + "_" in lid][0]
        st, _ = bm.request(srv.base, "POST", "/v0/letters", toks["boards"][frm],
                           bm.letter(frm, to, lid))
        re_n += st == 201
    wait_drained(ws2, srv.base)
    time.sleep(1)
    for w in ws2:
        w.stop_ev.set()
    for w in ws2:
        w.join()
    new_sent = [x for s in post for x in s.sent]
    miss_new, dup_new, exp_new = check_delivery(new_sent, ws2)
    miss_old, dup_old, exp_old = check_delivery(all_sent, ws2)   # dup_old = 재전송분이 새 seq 로 다시 보임(클라이언트 seen 이 거름)
    srv.stop()
    final = db_check(srv.db)
    ok = rs.returncode == 0 and restored["integrity"] == "ok" and miss_new == 0 and dup_new == 0 \
        and miss_old == 0 and final["letters"] == len(all_sent) + len(new_sent)
    return {"drill": "backup_restore", "ok": ok,
            "summary": "온라인 백업 %.0f ms(쓰는 중) · 백업 %d통/전체 %d통 → 복원 %d통(integrity %s, 커서 %d→%d) · "
                       "백업 뒤 %d통 같은 id 재전송(201 %d) · 복원 뒤 새 편지 %d통: 감시 누락 %d · 중복 %d · "
                       "옛 편지 누락 %d(재전송분 새 seq 로 다시 보임 %d — 클라이언트 seen 이 거름) · 최종 %d통"
                       % (backup_ms, int(out.stdout.split("편지")[1].split()[0]) if "편지" in out.stdout else -1,
                          before["letters"], restored["letters"], restored["integrity"],
                          before["max_seq"], restored["max_seq"], len(resend), re_n,
                          len(new_sent), miss_new, dup_new, miss_old, dup_old, final["letters"]),
            "detail": {"before": before, "restored": restored, "final": final,
                       "backup_out": out.stdout.strip(), "restore_out": rs.stdout.strip() + rs.stderr.strip()}}


def drill_concurrent_100(wd, rounds=5):
    srv, boards, toks = setup(100, wd)
    lat, errs, codes = [], 0, {}
    for r in range(rounds):
        bar = threading.Barrier(100)
        res = []

        def one(i):
            frm = boards[i]
            d = bm.letter(frm, [boards[(i + 1) % 100]], "c100_%d_%03d" % (r, i))
            c = bm.Conn(srv.base, toks["boards"][frm], timeout=30)
            bar.wait()
            t0 = time.time()
            try:
                st, _ = c.req("POST", "/v0/letters", d, retry=False)
                res.append((st, (time.time() - t0) * 1000))
            except OSError as e:
                res.append((type(e).__name__, (time.time() - t0) * 1000))
            c.close()
        ths = [threading.Thread(target=one, args=(i,)) for i in range(100)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        for st, ms in res:
            codes[st] = codes.get(st, 0) + 1
            lat.append(ms)
    # 같은 편지 하나(방송)에 100 게시판이 동시 ack
    st, r = bm.request(srv.base, "POST", "/v0/letters", toks["admin"],
                       bm.letter("role:coordinator", ["all"], "c100_bcast"))
    bar = threading.Barrier(99)
    ack_res = []

    def ack(i):
        c = bm.Conn(srv.base, toks["boards"][boards[i]], timeout=30)
        bar.wait()
        t0 = time.time()
        try:
            st, d = c.req("POST", "/v0/letters/c100_bcast/ack", {}, retry=False)
            ack_res.append((st, (time.time() - t0) * 1000, d.get("already")))
        except OSError as e:
            ack_res.append((type(e).__name__, (time.time() - t0) * 1000, None))
        c.close()
    ths = [threading.Thread(target=ack, args=(i,)) for i in range(1, 100)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    srv.stop()
    dbc = db_check(srv.db)
    c = sqlite3.connect(srv.db)
    nack = c.execute("SELECT COUNT(*) FROM acks a JOIN letters l ON l.seq=a.letter_seq"
                     " WHERE l.id='c100_bcast'").fetchone()[0]
    c.close()
    s = bm.summ(lat)
    sa = bm.summ([x[1] for x in ack_res])
    ok = codes.get(201, 0) == 100 * rounds and dbc["letters"] == 100 * rounds + 1 and nack == 99 \
        and all(x[0] == 200 for x in ack_res)
    return {"drill": "concurrent_100", "ok": ok,
            "summary": "동시 쓰기 100건 ×%d: 응답 %s · 지연 p50 %s / p95 %s / 최대 %s ms · DB %d통 · "
                       "동시 ack 99: p50 %s / 최대 %s ms, 기록 %d"
                       % (rounds, codes, bm.fmt_ms(s["p50"]), bm.fmt_ms(s["p95"]), bm.fmt_ms(s["max"]),
                          dbc["letters"], bm.fmt_ms(sa["p50"]), bm.fmt_ms(sa["max"]), nack),
            "detail": {"post": s, "ack": sa, "codes": {str(k): v for k, v in codes.items()}}}


def drill_same_id(wd):
    srv, boards, toks = setup(4, wd)
    a, b = boards[0], boards[1]
    lid = bm.letter_id(a, "-same")
    w = Watcher(srv.base, b, toks["boards"][b], interval=0.05)
    w.start()
    bar = threading.Barrier(50)
    res = []

    def one(i):
        c = bm.Conn(srv.base, toks["boards"][a])
        bar.wait()
        try:
            st, r = c.req("POST", "/v0/letters", bm.letter(a, [b], lid, subject="same %d" % i),
                          retry=False)
            res.append((st, r.get("id"), r.get("created_at"), r.get("duplicate")))
        except OSError as e:
            res.append((type(e).__name__, None, None, None))
        c.close()
    ths = [threading.Thread(target=one, args=(i,)) for i in range(50)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    n201 = sum(1 for x in res if x[0] == 201)
    n200 = sum(1 for x in res if x[0] == 200 and x[3])
    same_ts = len({x[2] for x in res if x[2]}) == 1
    conn_err = sum(1 for x in res if not isinstance(x[0], int))
    # 재시작 뒤 재전송, 본문 바꿔 재전송
    srv.kill()
    srv.start()
    st2, r2 = bm.request(srv.base, "POST", "/v0/letters", toks["boards"][a],
                         bm.letter(a, [b], lid, subject="바뀐 제목"))
    st3, r3 = bm.request(srv.base, "GET", "/v0/letters/" + lid, toks["boards"][a])
    # 다른 발신자가 같은 id (관리자 토큰으로 c 이름)
    st4, r4 = bm.request(srv.base, "POST", "/v0/letters", toks["admin"],
                         bm.letter(boards[2], [b], lid))
    w2 = Watcher(srv.base, b, toks["boards"][b], cursor=w.cursor, interval=0.05)
    time.sleep(0.5)
    w.stop_ev.set()
    w.join()
    w2.seen, w2.seqs = dict(w.seen), dict(w.seqs)
    w2.start()
    time.sleep(0.5)
    w2.stop_ev.set()
    w2.join()
    srv.stop()
    dbc = db_check(srv.db)
    ok = n201 == 1 and n200 == 49 and same_ts and st2 == 200 and r2.get("duplicate") \
        and r3.get("subject", "").startswith("same") and st4 == 409 and dbc["letters"] == 1 \
        and w2.seen.get(lid) == 1
    return {"drill": "same_id", "ok": ok,
            "summary": "동시 50건: 201 ×%d · 200(duplicate) ×%d · 연결 오류 %d · created_at 하나 %s · 재시작 뒤 본문 바꿔 재전송 %d(dup %s, "
                       "정본 유지 %s) · 다른 발신자 %d · DB %d통 · 감시가 본 횟수 %d"
                       % (n201, n200, conn_err, same_ts, st2, r2.get("duplicate"),
                          r3.get("subject", "").startswith("same"), st4, dbc["letters"],
                          w2.seen.get(lid, 0)),
            "detail": {}}


class SlowProxy(threading.Thread):
    """느린 망: 조각마다 지연(편도 delay_ms), 대역 제한(bps), 일정 확률로 응답 도중 끊기."""

    def __init__(self, target, delay_ms=150, bps=40000, cut_ratio=0.0, chunk=1024):
        super().__init__(daemon=True)
        self.target, self.delay, self.bps, self.cut, self.chunk = target, delay_ms / 1000.0, bps, cut_ratio, chunk
        self.ls = socket.socket()
        self.ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.ls.bind(("127.0.0.1", 0))
        self.ls.listen(256)
        self.port = self.ls.getsockname()[1]
        self.cuts = 0
        self.rnd = random.Random(3)

    @property
    def base(self):
        return "127.0.0.1", self.port

    def _pipe(self, src, dst, may_cut):
        cut_at = None
        if may_cut and self.rnd.random() < self.cut:
            cut_at = self.rnd.randint(50, 3000)
            self.cuts += 1
        sent = 0
        try:
            while True:
                data = src.recv(self.chunk)
                if not data:
                    break
                time.sleep(self.delay + len(data) / float(self.bps))
                if cut_at is not None and sent + len(data) > cut_at:
                    dst.sendall(data[:max(0, cut_at - sent)])
                    break
                dst.sendall(data)
                sent += len(data)
                if cut_at is not None:
                    pass
        except OSError:
            pass
        for s in (src, dst):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()

    def run(self):
        while True:
            try:
                cs, _ = self.ls.accept()
            except OSError:
                return
            try:
                ss = socket.create_connection(self.target)
            except OSError:
                cs.close()
                continue
            threading.Thread(target=self._pipe, args=(cs, ss, False), daemon=True).start()
            threading.Thread(target=self._pipe, args=(ss, cs, True), daemon=True).start()

    def close(self):
        self.ls.close()


def drill_slow_net(wd):
    srv, boards, toks = setup(10, wd)
    out = {}
    # (a) 느린 망(편도 150ms·40KB/s·응답 30% 도중 끊김) 너머 감시 10 + 발신 같은 id 재시도
    px = SlowProxy(srv.base, delay_ms=150, bps=40000, cut_ratio=0.30)
    px.start()
    ws = [Watcher(px.base, b, toks["boards"][b], interval=0.3) for b in boards]
    ss = [Sender(px.base, b, toks["boards"][b], [x for x in boards if x != b], n=15, rate=3,
                 tag="sn") for b in boards[:5]]
    t0 = time.time()
    for t in ws + ss:
        t.start()
    for s in ss:
        s.join(120)
    # 끊긴 응답 때문에 재전송된 편지가 있으면 중복 응답(200 duplicate)으로 돌아온다
    deadline = time.time() + 30
    sent = [x for s in ss for x in s.sent]
    while time.time() < deadline:
        missing, dup, exp = check_delivery(sent, ws)
        if missing == 0:
            break
        time.sleep(0.5)
    time.sleep(1.0)
    for w in ws:
        w.stop_ev.set()
    for w in ws:
        w.join()
    missing, dup, exp = check_delivery(sent, ws)
    out["slow"] = {"sent": len(sent), "retries": sum(s.retries for s in ss),
                   "dup_replies": sum(s.dup_replies for s in ss), "missing": missing, "dup": dup,
                   "cuts": px.cuts, "elapsed_s": round(time.time() - t0, 1),
                   "watch_errors": sum(w.errors for w in ws)}
    px.close()
    # (b) slowloris: 요청 머리를 반쯤 보내고 붙잡는 연결 200개 + 본문을 덜 보낸 POST 20개
    hold = []
    for i in range(200):
        try:
            s = socket.create_connection(srv.base, timeout=5)
            s.sendall(b"GET /v0/health HTTP/1.1\r\nHost: x\r\n")
            hold.append(s)
        except OSError:
            break
    for i in range(20):
        try:
            s = socket.create_connection(srv.base, timeout=5)
            s.sendall(b"POST /v0/letters HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                      b"Content-Length: 5000\r\nAuthorization: Bearer " + toks["admin"].encode()
                      + b"\r\n\r\n{\"from\":")
            hold.append(s)
        except OSError:
            break
    time.sleep(0.5)
    st0 = srv.status()
    lat = []
    for i in range(50):
        frm = boards[i % 10]
        t1 = time.time()
        try:
            st, _ = bm.request(srv.base, "POST", "/v0/letters", toks["boards"][frm],
                               bm.letter(frm, [boards[(i + 1) % 10]], "slo_%02d" % i), timeout=10)
            lat.append((time.time() - t1) * 1000 if st == 201 else 99999)
        except OSError:
            lat.append(99999)
    t_hold = time.time()
    # 서버가 붙잡힌 연결을 스스로 끊는지(유휴 시간 제한) 90초까지 본다
    reaped_after = None
    while time.time() - t_hold < 90:
        st1 = srv.status()
        if st0.get("Threads") is None or st1.get("Threads") is None:
            break                                   # 스레드 수 측정 불가 — 회수 판정 생략
        if st1["Threads"] <= st0["Threads"] - 150:
            reaped_after = round(time.time() - t_hold, 1)
            break
        time.sleep(1)
    st1 = srv.status()
    for s in hold:
        s.close()
    srv.stop()
    sl = bm.summ(lat)
    out["loris"] = {"held": len(hold), "threads_held": st0.get("Threads"),
                    "threads_after": st1.get("Threads"),
                    "reaped_after_s": reaped_after, "post": sl,
                    "post_fail": sum(1 for x in lat if x >= 99999)}
    s, l = out["slow"], out["loris"]
    ok = s["missing"] == 0 and s["dup"] == 0 and l["post_fail"] == 0 and sl["max"] < 1000
    return {"drill": "slow_net", "ok": ok,
            "summary": "느린 망(편도 150ms·40KB/s·응답 30%% 끊김 %d회): 발신 %d통·재시도 %d·중복응답 %d → 누락 %d · 중복 %d (%.0fs) | "
                       "slowloris 연결 %d개 붙잡힘(서버 스레드 %s): 그동안 정상 쓰기 50건 p50 %s / 최대 %s ms · 실패 %d · "
                       "붙잡힌 연결 회수 %s"
                       % (s["cuts"], s["sent"], s["retries"], s["dup_replies"], s["missing"], s["dup"],
                          s["elapsed_s"], l["held"], l["threads_held"], bm.fmt_ms(sl["p50"]),
                          bm.fmt_ms(sl["max"]), l["post_fail"],
                          ("%ss 뒤" % l["reaped_after_s"]) if l["reaped_after_s"] is not None
                          else "안 함(90s 동안 스레드 %s 유지)" % l["threads_after"]),
            "detail": out}


DRILLS = {
    "kill_restart": drill_kill_restart,
    "kill_mid_write": drill_kill_mid_write,
    "backup_restore": drill_backup_restore,
    "concurrent_100": drill_concurrent_100,
    "same_id": drill_same_id,
    "slow_net": drill_slow_net,
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="*")
    ap.add_argument("--label", default="")
    ap.add_argument("--out")
    a = ap.parse_args()
    names = a.names or list(DRILLS)
    stamp = time.strftime("%y%m%d-%H%M%S") + (("-" + a.label) if a.label else "")
    out_dir = pathlib.Path(a.out or HERE / "results" / stamp)
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for n in names:
        wd = out_dir / n
        wd.mkdir(exist_ok=True)
        print("▶ %s …" % n, flush=True)
        t0 = time.time()
        try:
            r = DRILLS[n](str(wd))
        except Exception as e:  # 훈련 하나가 터져도 나머지는 돈다
            import traceback
            traceback.print_exc()
            r = {"drill": n, "ok": False, "summary": "하네스 오류: %r" % e, "detail": {}}
        finally:
            bm.stop_all()                   # 예외로 빠진 훈련의 서버도 남기지 않는다
        r["elapsed_s"] = round(time.time() - t0, 1)
        rows.append(r)
        print("  %s %s" % ("합격" if r["ok"] else "불합격", r["summary"]), flush=True)
    (out_dir / "drills.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1, default=str),
                                         encoding="utf-8")
    md = ["| 훈련 | 판정 | 결과 | 걸린 시간 |", "|---|---|---|---|"]
    for r in rows:
        md.append("| %s | %s | %s | %ss |" % (r["drill"], "✅ 합격" if r["ok"] else "❌ 불합격",
                                              r["summary"].replace("|", "/"), r["elapsed_s"]))
    (out_dir / "drills.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))
    print("결과:", out_dir)
    return 0 if all(r["ok"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
