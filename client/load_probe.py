#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""폴링 부하 실측 — 감시 N개(짧은 폴링 vs 긴 폴링)가 서버에 주는 요청·CPU·전달 지연 (WP2, 세션 B).

실제 서버(server/, wp1)를 임시 DB 로 띄워 잰다. 운영 서버에는 쓰지 말 것.
    python3 client/load_probe.py --wp1 ../wp1 --boards 80 --duration 60
    python3 client/load_probe.py --wp1 ../wp1 --boards 80 --duration 60 --interval 5 --wait 25 --rate 0.5

감시 N개는 이 프로세스의 스레드다(board_watch 와 같은 요청: since·state=unread·limit, 긴 폴링이면 wait).
그동안 --rate 통/초로 무작위 게시판에 편지를 보내고, 받은 쪽에서 (수신 시각 − created_at) 을 잰다.
서버 CPU 는 /proc/<pid>/stat (Linux) 또는 ps (macOS) 로 읽는다.
"""
import argparse
import json
import os
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import board_common as bc  # noqa: E402


def cpu_seconds(pid):
    try:
        with open(f"/proc/{pid}/stat") as fh:
            f = fh.read().rsplit(")", 1)[1].split()
        return (int(f[11]) + int(f[12])) / os.sysconf("SC_CLK_TCK")
    except OSError:
        out = subprocess.run(["ps", "-o", "cputime=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        parts = [float(x) for x in out.replace("-", ":").split(":")] if out else [0]
        sec = 0.0
        for x in parts:
            sec = sec * 60 + x
        return sec


def run_mode(url, tokens, boards, duration, interval, wait, rate, seed):
    rnd = random.Random(seed)
    stop = threading.Event()
    counts = {"req": 0, "err": 0}
    lat = []
    lock = threading.Lock()

    def watcher(addr):
        c = bc.Client(url, tokens[addr], timeout=10)
        cur = None
        while not stop.is_set():
            try:
                batch, nxt, _ = c.letters_page(addr, since=cur, state="unread", limit=bc.PAGE,
                                               wait=wait or None)
                now = time.time()
                with lock:
                    counts["req"] += 1
                    for l in batch:
                        t = bc.parse_time(l.get("created_at"))
                        if t:
                            lat.append((now - t.timestamp()) * 1000)
                cur = nxt or cur
            except (bc.Unreachable, bc.ApiError) as e:
                with lock:
                    counts["err"] += 1
                    counts.setdefault("why", {}).setdefault(str(e)[:80], 0)
                    counts["why"][str(e)[:80]] += 1
            if not wait:
                stop.wait(interval)

    def sender():
        c = bc.Client(url, tokens["__admin__"])
        n = 0
        while not stop.is_set():
            to = rnd.choice(boards)
            c.post({"from": "role:probe", "to": [to], "subject": f"probe {n}", "body_md": "x"})
            n += 1
            stop.wait(1.0 / rate)
        return n

    ts = [threading.Thread(target=watcher, args=(b,), daemon=True) for b in boards]
    for i, t in enumerate(ts):
        t.start()
        time.sleep(min(interval, 5) / len(ts))          # 출발 시각을 흩는다(실제 감시도 제각각 뜬다)
    s = threading.Thread(target=sender, daemon=True)
    time.sleep(1)
    with lock:
        counts["req"] = 0
        del lat[:]
    t0 = time.monotonic()
    s.start()
    time.sleep(duration)
    stop.set()
    elapsed = time.monotonic() - t0
    with lock:                                   # 서버를 내리기 전 값(내릴 때 끊기는 긴 폴링은 오류가 아니다)
        snap = json.loads(json.dumps(counts))
        lat = list(lat)
    return snap, lat, elapsed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--wp1", required=True, help="wp1-server 체크아웃 폴더")
    ap.add_argument("--boards", type=int, default=80)
    ap.add_argument("--duration", type=float, default=30)
    ap.add_argument("--interval", type=float, default=5)
    ap.add_argument("--wait", type=int, default=25)
    ap.add_argument("--rate", type=float, default=0.5, help="보내는 편지 통/초")
    ap.add_argument("--json", help="결과 JSON 저장 경로")
    a = ap.parse_args()

    tmp = tempfile.mkdtemp(prefix="board-load-")
    boards = [f"role:w{i:02d}" for i in range(a.boards)]
    tokens = {b: f"bmt_load_{i:02d}" for i, b in enumerate(boards)}
    with open(os.path.join(tmp, "tokens.json"), "w") as fh:
        json.dump({"admin": "bmt_load_admin", "boards": tokens}, fh)
    tokens["__admin__"] = "bmt_load_admin"
    port = 18000 + random.randrange(1000)
    url = f"http://127.0.0.1:{port}"
    results = []
    try:
        for mode, interval, wait in (("짧은 폴링", a.interval, 0), ("긴 폴링", a.interval, a.wait)):
            db = os.path.join(tmp, f"{wait}.sqlite3")
            p = subprocess.Popen([sys.executable, "-m", "server.app", "--port", str(port), "--db", db,
                                  "--tokens", os.path.join(tmp, "tokens.json"), "--quiet"], cwd=a.wp1,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(100):
                try:
                    urllib.request.urlopen(url + "/v0/health", timeout=1).read()
                    break
                except OSError:
                    time.sleep(0.05)
            c0 = cpu_seconds(p.pid)
            counts, lat, el = run_mode(url, tokens, boards, a.duration, interval, wait, a.rate, 1)
            cpu = cpu_seconds(p.pid) - c0
            p.terminate()
            p.wait(10)
            lat.sort()
            r = {"mode": mode, "boards": a.boards, "interval_s": interval if not wait else None,
                 "wait_s": wait or None, "duration_s": round(el, 1), "req_per_s": round(counts["req"] / el, 2),
                 "errors": counts["err"], "error_kinds": counts.get("why", {}), "server_cpu_pct": round(100 * cpu / el, 1),
                 "delivered": len(lat),
                 "latency_ms_median": round(statistics.median(lat)) if lat else None,
                 "latency_ms_p95": round(lat[int(len(lat) * 0.95) - 1]) if lat else None,
                 "latency_ms_max": round(lat[-1]) if lat else None}
            results.append(r)
            print(json.dumps(r, ensure_ascii=False))
            time.sleep(0.5)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump(results, fh, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
