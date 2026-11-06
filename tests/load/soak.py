#!/usr/bin/env python3
"""장시간 동시 부하(soak) — 여러 부하를 한꺼번에 오래 걸고 1분 단위로 지연·자원이 새는지 본다 (세션 G).

    python3 tests/load/soak.py --minutes 20                 # 기본: 부하 6종 동시
    python3 tests/load/soak.py --minutes 10 --kill-every 120  # + 2분마다 SIGKILL·재시작

동시에 거는 부하
  L1 긴 폴링 감시 80   wait=25 · state=unread · 받으면 ack           (board_watch 긴 폴링형)
  L2 간격 폴링 감시 80 5초 간격 · state=all · 자기 커서              (다른 기기의 두 번째 감시)
  L3 발신              초당 --rate 통: 1곳 75% · to+cc 3곳 팬아웃 20% · 방송 all 5%
  L4 온라인 백업        --backup-every 초마다 server.backup backup + 검증
  L5 폰·관리자          2초마다 /v0/boards?user=1&reader=user(첫 화면 수)·전체 목록 since=끝,
                       10초마다 /v0/admin/stats·export 한 쪽 (--no-phone 이면 /v0/boards·stats 뺌)
  L6 새로 붙는 감시      20초마다 무작위 게시판 하나가 since=0 unread 로 밀린 편지 전부를 받는다
  (선택) --kill-every N 초마다 서버 SIGKILL → 재시작. 발신은 같은 id 로 재시도한다.

판정: L1·L2 모두 누락 0 · 중복 0, 분 단위 p95 가 처음 분보다 크게 나빠지지 않음, RSS·스레드가 계속 늘지 않음.
결과: tests/load/results/<시각>-soak/soak.json · soak.md
"""
import argparse
import json
import multiprocessing as mp
import os
import pathlib
import random
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import bmload as bm  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent


def _base(port):
    return ("127.0.0.1", port)


# ── 감시 (별도 프로세스) ─────────────────────────────────────────────────────
def _watch(port, board, token, cursor, mode, end_at, out):
    c = bm.Conn(_base(port), token, timeout=40)
    seqs, ev, errs, polls = {}, [], 0, 0      # ev: (t, kind, ms)
    dup = 0
    path = "/v0/boards/%s/letters" % bm.url_addr(board)
    rnd = random.Random(board + mode)
    if mode == "poll":
        time.sleep(rnd.uniform(0, 5))
    while time.time() < end_at:
        q = "?since=%s&limit=100" % cursor
        q += "&state=unread&wait=25" if mode == "long" else "&state=all"
        t0 = time.time()
        try:
            st, d = c.req("GET", path + q)
            if st != 200:
                raise OSError(st)
        except Exception:
            errs += 1
            c.close()
            time.sleep(0.5)
            continue
        polls += 1
        now = time.time()
        if mode == "poll":
            ev.append((now, "poll", (now - t0) * 1000))
        for l in d["letters"]:
            if l["id"] in seqs:
                if seqs[l["id"]] != l["seq"]:
                    dup += 1                       # 같은 id 가 다른 seq 로 — 서버 쪽 중복
                continue
            seqs[l["id"]] = l["seq"]
            s = l.get("subject", "")
            if s.startswith("lt t="):
                ev.append((now, "deliv_" + mode, (now - float(s[5:].split()[0])) * 1000))
            if mode == "long":
                try:
                    t1 = time.time()
                    c.req("POST", "/v0/letters/%s/ack" % l["id"], {})
                    ev.append((time.time(), "ack", (time.time() - t1) * 1000))
                except Exception:
                    errs += 1
                    c.close()
        cursor = d["next_cursor"]
        if d.get("has_more"):
            continue
        if mode == "poll":
            time.sleep(5)
    out.append({"board": board, "mode": mode, "ids": sorted(seqs), "ev": ev, "errs": errs,
                "dup": dup, "polls": polls})


def _watch_proc(port, items, end_at, q):
    out = []
    ths = [threading.Thread(target=_watch, args=(port,) + it + (end_at, out)) for it in items]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    q.put(out)


# ── 발신 (별도 프로세스) ─────────────────────────────────────────────────────
def _send_proc(port, toks, boards, rate, end_at, q):
    rnd = random.Random(11)
    conns = {}
    sent, ev, retries = [], [], 0
    nxt = time.time()
    i = 0
    while time.time() < end_at:
        frm = rnd.choice(boards)
        r = rnd.random()
        others = [b for b in boards if b != frm]
        if r < 0.05:
            to, cc = ["all"], []
        elif r < 0.25:
            to, cc = [rnd.choice(others)], rnd.sample(others, 2)
            cc = [x for x in cc if x not in to]
        else:
            to, cc = [rnd.choice(others)], []
        lid = "soak_%s_%07d" % (frm.replace(":", "__"), i)
        i += 1
        t0 = time.time()
        d = bm.letter(frm, to, lid, cc=cc, subject="lt t=%.6f" % t0)
        c = conns.get(frm) or conns.setdefault(frm, bm.Conn(_base(port), toks["boards"][frm],
                                                            timeout=10))
        while time.time() < end_at + 60:
            try:
                st, _ = c.req("POST", "/v0/letters", d, retry=False)
                if st in (200, 201):
                    break
                raise OSError(st)
            except Exception:
                retries += 1
                c.close()
                time.sleep(0.2)
        ev.append((time.time(), "post", (time.time() - t0) * 1000))
        sent.append((lid, frm, to, cc))
        nxt += 1.0 / rate
        time.sleep(max(0, nxt - time.time()))
    q.put({"sent": sent, "ev": ev, "retries": retries})


# ── 폰·관리자 + 새로 붙는 감시 (별도 프로세스) ──────────────────────────────────
def _admin_proc(port, toks, boards, end_at, q, phone=True):
    c = bm.Conn(_base(port), toks["admin"], timeout=30)
    ev, errs = [], 0
    rnd = random.Random(5)
    last_export = last_join = 0
    cur = None
    while time.time() < end_at:
        t0 = time.time()
        try:
            if cur is None:
                _, h = c.req("GET", "/v0/health")
                cur = h["cursor"]
            st, d = c.req("GET", "/v0/letters?since=%s&limit=200" % cur)
            ev.append((time.time(), "admin_list", (time.time() - t0) * 1000))
            if st == 200:
                cur = d["next_cursor"]
            if phone:
                t1 = time.time()
                st, _ = c.req("GET", "/v0/boards?user=1&reader=user")     # 폰 첫 화면(v1 은 수 포함)
                ev.append((time.time(), "boards", (time.time() - t1) * 1000))
            if time.time() - last_export > 10:
                if phone:
                    t1 = time.time()
                    c.req("GET", "/v0/admin/stats")
                    ev.append((time.time(), "stats", (time.time() - t1) * 1000))
                t1 = time.time()
                c.req("GET", "/v0/export?since=%d&limit=100" % rnd.randint(0, 100000))
                ev.append((time.time(), "export", (time.time() - t1) * 1000))
                last_export = time.time()
            if time.time() - last_join > 20:
                b = rnd.choice(boards)
                jc = bm.Conn(_base(port), toks["boards"][b], timeout=60)
                t1, since, n = time.time(), "0", 0
                while True:
                    st, d = jc.req("GET", "/v0/boards/%s/letters?since=%s&state=unread&limit=100"
                                   % (bm.url_addr(b), since))
                    n += len(d["letters"])
                    since = d["next_cursor"]
                    if not d.get("has_more"):
                        break
                jc.close()
                ev.append((time.time(), "join_drain", (time.time() - t1) * 1000))
                last_join = time.time()
        except Exception:
            errs += 1
            c.close()
            cur = None
            time.sleep(0.5)
        time.sleep(max(0, 2 - (time.time() - t0)))
    q.put({"ev": ev, "errs": errs})


# ── 본체 ────────────────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=20)
    ap.add_argument("--boards", type=int, default=80)
    ap.add_argument("--seed-min", type=int, default=300)
    ap.add_argument("--seed-max", type=int, default=2500)
    ap.add_argument("--rate", type=float, default=10)
    ap.add_argument("--backup-every", type=float, default=60)
    ap.add_argument("--kill-every", type=float, default=0)
    ap.add_argument("--no-phone", action="store_true",
                    help="폰 첫 화면(/v0/boards?reader=user 2초마다)·admin/stats(10초마다)를 빼고")
    ap.add_argument("--label", default="soak")
    a = ap.parse_args()
    boards = bm.board_names(a.boards)
    out_dir = HERE / "results" / (time.strftime("%y%m%d-%H%M%S") + "-" + a.label)
    out_dir.mkdir(parents=True, exist_ok=True)
    toks = bm.make_tokens(boards, out_dir / "tokens.json")
    srv = bm.ServerProc(workdir=out_dir, tokens=out_dir / "tokens.json")
    rnd = random.Random(7)
    t0 = time.time()
    n = bm.direct_seed(srv.db, boards, {b: rnd.randint(a.seed_min, a.seed_max) for b in boards})
    print("시드 %d통 %.0fs" % (n, time.time() - t0), flush=True)
    srv.start()                 # 예외로 빠져도 bm의 atexit stop_all()이 서버를 멈춘다
    _, h = bm.request(srv.base, "GET", "/v0/health")
    head = h["cursor"]
    dur = a.minutes * 60
    start = time.time()
    end_at = start + dur
    q = mp.Queue()
    items_l = [(b, toks["boards"][b], head, "long") for b in boards]
    items_p = [(b, toks["boards"][b], head, "poll") for b in boards]
    procs = [mp.Process(target=_watch_proc, args=(srv.port, ch, end_at + 40, q))
             for ch in (items_l[0::2], items_l[1::2], items_p[0::2], items_p[1::2])]
    procs.append(mp.Process(target=_send_proc, args=(srv.port, toks, boards, a.rate, end_at, q)))
    procs.append(mp.Process(target=_admin_proc, args=(srv.port, toks, boards, end_at, q,
                                                        not a.no_phone)))
    for p in procs:
        p.start()
    # 서버 자원·백업·강제 종료는 여기서
    samples, backups, kills = [], [], []
    last_c, last_t = srv.cpu_seconds(), time.time()
    last_backup = last_kill = time.time()
    bdir = out_dir / "backups"
    while time.time() < end_at:
        time.sleep(5)
        try:
            c, t = srv.cpu_seconds(), time.time()
            st = srv.status()
            wal = os.path.getsize(srv.db + "-wal") if os.path.exists(srv.db + "-wal") else 0
            samples.append({"t": t - start, "cpu": 100 * (c - last_c) / (t - last_t),
                            "rss_mb": st["VmRSS"] / 1024 if "VmRSS" in st else None,
                            "threads": st.get("Threads"),
                            "wal_mb": wal / 1e6, "db_mb": os.path.getsize(srv.db) / 1e6})
            last_c, last_t = c, t
        except (OSError, KeyError, ValueError):
            pass
        if a.backup_every and time.time() - last_backup > a.backup_every:
            b0 = time.time()
            r = subprocess.run([sys.executable, "-m", "server.backup", "backup", "--db", srv.db,
                                "--dir", str(bdir), "--keep", "3"], cwd=str(srv.root),
                               capture_output=True, text=True)
            backups.append({"t": b0 - start, "ms": (time.time() - b0) * 1000, "ok": r.returncode == 0})
            last_backup = time.time()
        if a.kill_every and time.time() - last_kill > a.kill_every:
            k0 = time.time()
            srv.kill()
            srv.start()
            kills.append({"t": k0 - start, "down_ms": (time.time() - k0) * 1000})
            last_c, last_t = srv.cpu_seconds(), time.time()
            last_kill = time.time()
    res = [q.get() for _ in procs]
    for p in procs:
        p.join()
    srv.stop()
    watch = [x for r in res if isinstance(r, list) for x in r]
    send = [r for r in res if isinstance(r, dict) and "sent" in r][0]
    adm = [r for r in res if isinstance(r, dict) and "sent" not in r][0]
    # 누락·중복
    got = {(w["mode"], w["board"]): set(w["ids"]) for w in watch}
    miss = {"long": 0, "poll": 0}
    expect = {"long": 0, "poll": 0}
    for lid, frm, to, cc in send["sent"]:
        rcpt = [b for b in boards if b != frm] if to == ["all"] else to + cc
        for b in rcpt:
            for m in ("long", "poll"):
                expect[m] += 1
                if lid not in got.get((m, b), ()):
                    miss[m] += 1
    dup = sum(w["dup"] for w in watch)
    # 분 단위 표
    ev = [e for w in watch for e in w["ev"]] + send["ev"] + adm["ev"]
    kinds = ["deliv_long", "deliv_poll", "poll", "ack", "post", "admin_list", "export", "join_drain",
             "boards", "stats"]
    mins = int(dur // 60) or 1
    rows = []
    for m in range(mins):
        lo, hi = start + m * 60, start + (m + 1) * 60
        row = {"min": m + 1}
        for k in kinds:
            xs = [v for t, kk, v in ev if kk == k and lo <= t < hi]
            row[k] = bm.summ(xs)
        ss = [s for s in samples if m * 60 <= s["t"] < (m + 1) * 60]
        row["cpu"] = sum(s["cpu"] for s in ss) / len(ss) if ss else float("nan")
        row["rss_mb"] = max((s["rss_mb"] for s in ss if s["rss_mb"] is not None), default=float("nan"))
        row["threads"] = max((s["threads"] for s in ss if s["threads"] is not None), default=0)
        row["wal_mb"] = max((s["wal_mb"] for s in ss), default=float("nan"))
        rows.append(row)
    total = {k: bm.summ([v for t, kk, v in ev if kk == k]) for k in kinds}
    summary = {"minutes": a.minutes, "rate": a.rate, "seed": n, "sent": len(send["sent"]),
               "post_retries": send["retries"], "expect": expect, "miss": miss, "dup": dup,
               "watch_errs": sum(w["errs"] for w in watch), "admin_errs": adm["errs"],
               "backups": backups, "kills": kills, "total": total,
               "cpu_avg": sum(s["cpu"] for s in samples) / max(1, len(samples)),
               "rss_first": samples[0]["rss_mb"] if samples and samples[0]["rss_mb"] is not None else float("nan"),
               "rss_last": samples[-1]["rss_mb"] if samples and samples[-1]["rss_mb"] is not None else float("nan"),
               "threads_max": max((s["threads"] for s in samples if s["threads"] is not None), default=0),
               "wal_max_mb": max((s["wal_mb"] for s in samples), default=0),
               "db_mb": samples[-1]["db_mb"] if samples else 0}
    (out_dir / "soak.json").write_text(json.dumps({"summary": summary, "rows": rows,
                                                   "samples": samples}, ensure_ascii=False,
                                                  indent=1), encoding="utf-8")
    f = bm.fmt_ms
    L = ["%.0f분 · 시드 %d통 · 발신 %d통(%.0f/s, 재시도 %d) · 백업 %d회(실패 %d, 최대 %.0f ms) · 강제 종료 %d회"
         % (a.minutes, n, len(send["sent"]), a.rate, send["retries"], len(backups),
            sum(1 for b in backups if not b["ok"]), max((b["ms"] for b in backups), default=0),
            len(kills)),
         "",
         "| 분 | 전달(긴 폴링) p50/p95/최대 ms | 전달(5초 폴링) p50/p95/최대 ms | 폴링 p95 ms | ack p95 | 발신 p95 | "
         "폰 목록 p95 | export 최대 | 새 감시 다 받기 최대 ms | CPU % | RSS MB | 스레드 | WAL MB |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        L.append("| %d | %s / %s / %s | %s / %s / %s | %s | %s | %s | %s | %s | %s | %.0f | %.0f | %d | %.1f |" % (
            r["min"], f(r["deliv_long"]["p50"]), f(r["deliv_long"]["p95"]), f(r["deliv_long"]["max"]),
            f(r["deliv_poll"]["p50"]), f(r["deliv_poll"]["p95"]), f(r["deliv_poll"]["max"]),
            f(r["poll"]["p95"]), f(r["ack"]["p95"]), f(r["post"]["p95"]), f(r["admin_list"]["p95"]),
            f(r["export"]["max"]), f(r["join_drain"]["max"]), r["cpu"], r["rss_mb"], r["threads"],
            r["wal_mb"]))
    t = total
    L += ["",
          "| 합계 | 값 |", "|---|---|",
          "| 전달 기대(긴 폴링 / 5초 폴링) | %d / %d |" % (expect["long"], expect["poll"]),
          "| 누락(긴 폴링 / 5초 폴링) | %d / %d |" % (miss["long"], miss["poll"]),
          "| 중복(같은 id 다른 seq) | %d |" % dup,
          "| 전달 긴 폴링 p50 / p95 / 최대 ms | %s / %s / %s |" % (f(t["deliv_long"]["p50"]), f(t["deliv_long"]["p95"]), f(t["deliv_long"]["max"])),
          "| 전달 5초 폴링 p50 / p95 / 최대 ms | %s / %s / %s |" % (f(t["deliv_poll"]["p50"]), f(t["deliv_poll"]["p95"]), f(t["deliv_poll"]["max"])),
          "| 발신 POST p50 / p95 / 최대 ms | %s / %s / %s |" % (f(t["post"]["p50"]), f(t["post"]["p95"]), f(t["post"]["max"])),
          "| 새 감시 since=0 다 받기 p50 / 최대 ms | %s / %s |" % (f(t["join_drain"]["p50"]), f(t["join_drain"]["max"])),
          "| ack p50 / p95 / 최대 ms | %s / %s / %s |" % (f(t["ack"]["p50"]), f(t["ack"]["p95"]), f(t["ack"]["max"])),
          "| 5초 폴링 응답 p50 / p95 / 최대 ms | %s / %s / %s |" % (f(t["poll"]["p50"]), f(t["poll"]["p95"]), f(t["poll"]["max"])),
          "| 폰 `/v0/boards?reader=user` p50 / p95 / 최대 ms | %s / %s / %s |" % (f(t["boards"]["p50"]), f(t["boards"]["p95"]), f(t["boards"]["max"])),
          "| `/v0/admin/stats` p50 / p95 / 최대 ms | %s / %s / %s |" % (f(t["stats"]["p50"]), f(t["stats"]["p95"]), f(t["stats"]["max"])),
          "| 서버 CPU 평균 | %.0f%% |" % summary["cpu_avg"],
          "| RSS 처음 → 끝 | %.0f → %.0f MB |" % (summary["rss_first"], summary["rss_last"]),
          "| 스레드 최대 · WAL 최대 · DB | %d · %.1f MB · %.0f MB |" % (summary["threads_max"], summary["wal_max_mb"], summary["db_mb"]),
          "| 감시 오류 · 관리자 오류 | %d · %d |" % (summary["watch_errs"], summary["admin_errs"])]
    md = "\n".join(L)
    (out_dir / "soak.md").write_text(md + "\n", encoding="utf-8")
    print(md)
    print("결과:", out_dir)
    return 0 if miss["long"] == 0 and miss["poll"] == 0 and dup == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
