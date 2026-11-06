#!/usr/bin/env python3
"""부하 시험 — 게시판 80개 × 수백~수천 통, 감시 클라이언트 80개 동시 폴링 (세션 G).

    python3 tests/load/run_load.py                       # 기본: 80 게시판, 300~2500통, 시나리오 전부
    python3 tests/load/run_load.py --quick               # 축소판(약 1분)
    python3 tests/load/run_load.py --scenarios steady5,long
    BM_SERVER_ROOT=../wp1 python3 tests/load/run_load.py # 다른 체크아웃의 server/ 로

시나리오 (각 --duration 초)
  steady5  : 감시 80 × 5초 간격(board_watch.py 기본) · since=내 커서 · state=unread · 새 편지마다 ack
  steady1  : 같은 것을 1초 간격
  flood    : 쉬지 않고 연달아 폴링(간격 0) — 서버 한계
  long     : 긴 폴링 wait=25 (API ⊕)
  cold     : 80개가 동시에 since=0 state=unread 로 밀린 편지 전부를 쪽(limit=100)으로 받아 낸다
  writes   : 감시 80 × 5초 + 편지 쓰기 20통/초
발신기는 steady*/flood/long 에서 초당 --rate 통(5%는 방송 `all`)을 무작위 게시판에 보낸다.
전달 지연 = 발신 POST 직전 시각 → 감시가 목록에서 처음 본 시각(같은 기계 시계).

결과: tests/load/results/<시각>/load.json · load.md (표)
"""
import argparse
import json
import multiprocessing as mp
import os
import pathlib
import random
import sys
import threading
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import bmload as bm  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent


# ── 감시 프로세스(프로세스 4개 × 스레드 20개 — 클라이언트 GIL 이 측정을 왜곡하지 않게) ──
def _watch_thread(base, board, token, cursor, cfg, out, end_at):
    c = bm.Conn(base, token, timeout=60)
    rnd = random.Random(hash(board))
    lat, ack_lat, deliv, errs, seen, dups, polls = [], [], [], 0, set(), 0, 0
    drain_s = None
    t_start = time.time()
    path = "/v0/boards/%s/letters" % bm.url_addr(board)
    interval = cfg["interval"]
    if interval > 0 and not cfg.get("sync"):
        time.sleep(rnd.uniform(0, interval))
    while time.time() < end_at:
        q = "?since=%s&state=unread&limit=%d" % (cursor, cfg.get("limit", 100))
        if cfg.get("wait"):
            q += "&wait=%d" % cfg["wait"]
        t0 = time.time()
        try:
            st, d = c.req("GET", path + q)
        except OSError:
            errs += 1
            time.sleep(0.2)
            continue
        dt = (time.time() - t0) * 1000
        polls += 1
        if st != 200:
            errs += 1
            time.sleep(0.2)
            continue
        if not cfg.get("wait") or dt < 1000:
            lat.append(dt)        # 긴 폴링은 기다린 시간이 아닌, 바로 답한 것만 지연으로 센다
        now = time.time()
        for l in d["letters"]:
            if l["id"] in seen:
                dups += 1
                continue
            seen.add(l["id"])
            s = l.get("subject", "")
            if s.startswith("lt t="):
                deliv.append((now - float(s[5:].split()[0])) * 1000)
            if cfg.get("ack"):
                t1 = time.time()
                try:
                    st2, _ = c.req("POST", "/v0/letters/%s/ack" % l["id"], {})
                    ack_lat.append((time.time() - t1) * 1000)
                    if st2 != 200:
                        errs += 1
                except OSError:
                    errs += 1
        cursor = d["next_cursor"]
        if d.get("has_more"):
            continue
        if cfg.get("drain"):
            drain_s = time.time() - t_start
            break
        if interval > 0:
            time.sleep(interval)
    c.close()
    out.append({"lat": lat, "ack": ack_lat, "deliv": deliv, "errs": errs, "seen": len(seen),
                "dups": dups, "polls": polls, "drain_s": drain_s, "cursor": cursor,
                "board": board, "seen_ids": sorted(seen) if cfg.get("keep_ids") else None})


def _watch_proc(base, items, cfg, end_at, q):
    out = []
    ths = [threading.Thread(target=_watch_thread, args=(base, b, t, c, cfg, out, end_at))
           for b, t, c in items]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    q.put(out)


def run_watchers(base, items, cfg, duration, procs=4):
    q = mp.Queue()
    end_at = time.time() + duration
    chunks = [items[i::procs] for i in range(procs)]
    ps = [mp.Process(target=_watch_proc, args=(base, ch, cfg, end_at, q)) for ch in chunks if ch]
    for p in ps:
        p.start()
    res = []
    for _ in ps:
        res.extend(q.get())
    for p in ps:
        p.join()
    return res


# ── 발신기 ──────────────────────────────────────────────────────────────────
class Writer(threading.Thread):
    def __init__(self, base, toks, boards, rate, duration, bcast=0.05, size=800, threads=1):
        super().__init__(daemon=True)
        self.base, self.toks, self.boards = base, toks, boards
        self.rate, self.duration, self.bcast, self.size = rate, duration, bcast, size
        self.lat, self.errs, self.sent = [], 0, []
        self.threads = threads

    def _one(self, rate, end_at, rnd):
        conns = {}
        nxt = time.time()
        while time.time() < end_at:
            frm = rnd.choice(self.boards)
            c = conns.get(frm) or conns.setdefault(frm, bm.Conn(self.base, self.toks["boards"][frm]))
            to = ["all"] if rnd.random() < self.bcast else [rnd.choice([b for b in self.boards
                                                                        if b != frm])]
            lid = bm.letter_id(frm, "-w")
            t0 = time.time()
            d = bm.letter(frm, to, lid, size=self.size, subject="lt t=%.6f" % t0)
            try:
                st, r = c.req("POST", "/v0/letters", d)
                self.lat.append((time.time() - t0) * 1000)
                if st in (200, 201):
                    self.sent.append((lid, to))
                else:
                    self.errs += 1
            except OSError:
                self.errs += 1
            nxt += 1.0 / rate
            time.sleep(max(0, nxt - time.time()))
        for c in conns.values():
            c.close()

    def run(self):
        if self.rate <= 0:
            return
        end_at = time.time() + self.duration
        ths = [threading.Thread(target=self._one, args=(self.rate / self.threads, end_at,
                                                        random.Random(i)))
               for i in range(self.threads)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()


class PhoneSweeper(threading.Thread):
    """폰 웹 첫 화면 흉내(5초마다): `GET /v0/boards?user=1&reader=user` 한 번에 수가 오면 그것으로 끝,
    없으면(v0) 게시판 80개의 안 읽은 편지를 차례로 묻는다(세션 C 지적, PR #3 댓글). 이어서 /v0/admin/stats."""

    def __init__(self, base, toks, boards, duration):
        super().__init__(daemon=True)
        self.base, self.tok, self.boards, self.duration = base, toks["admin"], boards, duration
        self.sweeps, self.reqs, self.boards_call, self.stats_call = [], [], [], []

    def run(self):
        c = bm.Conn(self.base, self.tok)
        end = time.time() + self.duration - 2
        while time.time() < end:
            t0 = time.time()
            # v1: 게시판 목록 한 번에 unread·letters·open 수(세션 A b3d16e7) — 폰 첫 화면
            st, d = c.req("GET", "/v0/boards?user=1&reader=user")
            self.boards_call.append((time.time() - t0) * 1000)
            if not (st == 200 and d["boards"] and "unread" in d["boards"][0]):
                # v0: 수가 없으면 게시판마다 따로 묻는다
                for b in self.boards:
                    t1 = time.time()
                    c.req("GET", "/v0/boards/%s/letters?state=unread&reader=user&limit=100"
                          % bm.url_addr(b))
                    self.reqs.append((time.time() - t1) * 1000)
            self.sweeps.append((time.time() - t0) * 1000)
            t1 = time.time()
            st, _ = c.req("GET", "/v0/admin/stats")
            if st == 200:
                self.stats_call.append((time.time() - t1) * 1000)
            time.sleep(max(0, 5 - (time.time() - t0)))
        c.close()


# ── 시나리오 ────────────────────────────────────────────────────────────────
SCEN = {
    "steady5": {"interval": 5, "ack": True},
    "steady1": {"interval": 1, "ack": True},
    "flood": {"interval": 0, "ack": True},
    "long": {"interval": 0, "wait": 25, "ack": True},
    "cold": {"interval": 0, "drain": True, "ack": False, "sync": True},
    "writes": {"interval": 5, "ack": True},
    "phone": {"interval": 5, "ack": True, "phone": True},
}


def head_cursor(base, toks):
    st, d = bm.request(base, "GET", "/v0/health")
    return d["cursor"]


def scenario(name, srv, toks, boards, a):
    cfg = dict(SCEN[name])
    base = srv.base
    head = head_cursor(base, toks)
    if name == "cold":
        items = [(b, toks["boards"][b], "0") for b in boards]
        duration = a.cold_timeout
        rate = 0
    else:
        items = [(b, toks["boards"][b], head) for b in boards]
        duration = a.duration
        rate = a.write_rate if name in ("writes", "phone") else a.rate
    w = Writer(base, toks, boards, rate, duration - (6 if name != "cold" else 0),
               threads=4 if rate > 5 else 1)
    ph = PhoneSweeper(base, toks, boards, duration) if cfg.get("phone") else None
    with bm.CpuMeter(srv) as cm:
        w.start()
        if ph:
            ph.start()
        res = run_watchers(base, items, cfg, duration)
        w.join()
        if ph:
            ph.join()
    lat = [x for r in res for x in r["lat"]]
    ack = [x for r in res for x in r["ack"]]
    deliv = [x for r in res for x in r["deliv"]]
    expected = sum(len(boards) - 1 if to == ["all"] else 1 for _, to in w.sent)
    got = len(deliv)          # 감시들이 본 발신기 편지(lt t=…) 수
    out = {
        "scenario": name, "watchers": len(items), "duration_s": duration,
        "polls": sum(r["polls"] for r in res), "errors": sum(r["errs"] for r in res) + w.errs,
        "dups": sum(r["dups"] for r in res),
        "poll": bm.summ(lat), "ack": bm.summ(ack), "deliv": bm.summ(deliv),
        "post": bm.summ(w.lat), "sent": len(w.sent), "rate": rate, "deliveries_expected": expected,
        "deliveries_got": got, **cm.result(),
    }
    out["rps"] = out["polls"] / duration
    if ph:
        out["phone_sweep"] = bm.summ(ph.sweeps)
        out["phone_req"] = bm.summ(ph.reqs)
        out["phone_boards"] = bm.summ(ph.boards_call)
        out["phone_stats"] = bm.summ(ph.stats_call)
    if name == "cold":
        drains = [r["drain_s"] for r in res if r["drain_s"] is not None]
        out["drain"] = bm.summ([x * 1000 for x in drains])
        out["drained"] = len(drains)
        out["letters_seen"] = sum(r["seen"] for r in res)
        out["rps"] = out["polls"] / max(drains) if drains else 0
    return out


def md_table(rows, meta):
    L = []
    L.append("시드: 게시판 %(boards)d개 · 편지 %(letters)d통(게시판당 %(min)d~%(max)d) · "
             "본문 ~%(size)dB · CPU %(ncpu)d코어 · Python %(py)s" % meta)
    L.append("")
    L.append("| 시나리오 | 감시 | 폴링 수(초당) | 폴링 p50 / p95 / 최대 ms | ack p50 / p95 / 최대 ms | "
             "전달 p50 / p95 / 최대 ms | 전달 받음/기대 | 중복 | 오류 | 서버 CPU 평균 / 최고 % | "
             "RSS MB | 스레드 |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        f = bm.fmt_ms
        if r["scenario"] == "cold":
            deliv = "다 받기 %s / %s / %s" % (f(r["drain"]["p50"]), f(r["drain"]["p95"]),
                                           f(r["drain"]["max"]))
            got = "%d/80 완료 · %d통" % (r["drained"], r["letters_seen"])
        else:
            deliv = "%s / %s / %s" % (f(r["deliv"]["p50"]), f(r["deliv"]["p95"]), f(r["deliv"]["max"]))
            got = "%d/%d" % (r["deliveries_got"], r["deliveries_expected"])
        L.append("| %s | %d | %d (%.0f/s) | %s / %s / %s | %s / %s / %s | %s | %s | %d | %d | %.0f / %.0f | %s | %s |" % (
            r["scenario"], r["watchers"], r["polls"], r["rps"],
            f(r["poll"]["p50"]), f(r["poll"]["p95"]), f(r["poll"]["max"]),
            f(r["ack"]["p50"]), f(r["ack"]["p95"]), f(r["ack"]["max"]),
            deliv, got, r["dups"], r["errors"], r["cpu_avg"], r["cpu_peak"],
            "n/a" if r["rss_mb"] is None else "%.0f" % r["rss_mb"],
            "n/a" if r["threads_max"] is None else "%d" % r["threads_max"]))
    for r in rows:
        if r.get("phone_sweep"):
            L.append("")
            f = bm.fmt_ms
            L.append("폰 첫 화면(감시 80 × 5초 + 발신 %.0f/s 동안, %d회): 화면 하나 p50 %s / p95 %s / 최대 %s ms · "
                     "`/v0/boards?reader=user` p50 %s / p95 %s / 최대 %s ms · 게시판별 따로 묻기 %d건 p50 %s ms · "
                     "`/v0/admin/stats` p50 %s / p95 %s / 최대 %s ms"
                     % (r.get("rate", 0), r["phone_sweep"]["n"], f(r["phone_sweep"]["p50"]),
                        f(r["phone_sweep"]["p95"]), f(r["phone_sweep"]["max"]),
                        f(r["phone_boards"]["p50"]), f(r["phone_boards"]["p95"]), f(r["phone_boards"]["max"]),
                        r["phone_req"]["n"], f(r["phone_req"]["p50"]),
                        f(r["phone_stats"]["p50"]), f(r["phone_stats"]["p95"]), f(r["phone_stats"]["max"])))
    L.append("")
    L.append("쓰기(발신 POST) 지연: " + "; ".join(
        "%s %s / %s / %s ms (%d통)" % (r["scenario"], bm.fmt_ms(r["post"]["p50"]),
                                        bm.fmt_ms(r["post"]["p95"]), bm.fmt_ms(r["post"]["max"]),
                                        r["sent"])
        for r in rows if r["sent"]))
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--boards", type=int, default=80)
    ap.add_argument("--min", type=int, default=300)
    ap.add_argument("--max", type=int, default=2500)
    ap.add_argument("--size", type=int, default=800, help="본문 바이트(대략)")
    ap.add_argument("--duration", type=float, default=40)
    ap.add_argument("--cold-timeout", type=float, default=180)
    ap.add_argument("--rate", type=float, default=2.0, help="발신 편지/초")
    ap.add_argument("--write-rate", type=float, default=20.0, help="writes 시나리오의 편지/초")
    ap.add_argument("--scenarios", default="steady5,steady1,long,writes,phone,flood,cold")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--db", help="이미 시드된 DB 를 재사용(복사해 씀)")
    ap.add_argument("--out", default=None)
    ap.add_argument("--label", default="")
    a = ap.parse_args()
    if a.quick:
        a.min, a.max, a.duration = 50, 200, 15
    boards = bm.board_names(a.boards)
    stamp = time.strftime("%y%m%d-%H%M%S") + (("-" + a.label) if a.label else "")
    out_dir = pathlib.Path(a.out or HERE / "results" / stamp)
    out_dir.mkdir(parents=True, exist_ok=True)
    srv = bm.ServerProc(workdir=out_dir)
    toks = bm.make_tokens(boards, out_dir / "tokens.json")
    srv.tokens = out_dir / "tokens.json"
    rnd = random.Random(7)
    per = {b: rnd.randint(a.min, a.max) for b in boards}
    t0 = time.time()
    if a.db:
        import shutil
        shutil.copy(a.db, srv.db)
        n = sum(per.values())
    else:
        n = bm.direct_seed(srv.db, boards, per, size=a.size)
    print("시드 %d통 %.1fs" % (n, time.time() - t0), flush=True)
    try:
        srv.start()
        st, h = bm.request(srv.base, "GET", "/v0/health")
    except BaseException:
        srv.stop()
        raise
    meta = {"boards": len(boards), "letters": h["letters"], "min": a.min, "max": a.max,
            "size": a.size, "ncpu": os.cpu_count(), "py": sys.version.split()[0],
            "db_mb": os.path.getsize(srv.db) / 1e6}
    rows = []
    try:
        for name in a.scenarios.split(","):
            print("▶ %s …" % name, flush=True)
            r = scenario(name, srv, toks, boards, a)
            rows.append(r)
            print("  폴링 p50 %.1f p95 %.1f 최대 %.0f ms · 전달 p50 %s 최대 %s · CPU %.0f%% · 오류 %d · 중복 %d"
                  % (r["poll"]["p50"], r["poll"]["p95"], r["poll"]["max"],
                     bm.fmt_ms(r["deliv"]["p50"]), bm.fmt_ms(r["deliv"]["max"]),
                     r["cpu_avg"], r["errors"], r["dups"]), flush=True)
            time.sleep(1)
    finally:
        srv.stop()
    meta["label"] = a.label
    (out_dir / "load.json").write_text(json.dumps({"meta": meta, "rows": rows}, ensure_ascii=False,
                                                  indent=1), encoding="utf-8")
    md = md_table(rows, meta)
    (out_dir / "load.md").write_text(md + "\n", encoding="utf-8")
    print(md)
    print("결과:", out_dir)


if __name__ == "__main__":
    main()
