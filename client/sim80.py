#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""80명 동시 감시 시뮬레이션 — 실제 board_watch 프로세스 80개가 「깨움 → 처리 → 재장전」을 되풀이하는 동안
편지를 쏟아 붓고 **누락·중복·지연·서버 부하**를 잰다 (WP2, 세션 B). 시험 서버 전용.

    python3 client/sim80.py --wp1 ../wp1                          # 80명 · 60초 · 2통/초
    python3 client/sim80.py --wp1 ../wp1 --boards 80 --duration 120 --rate 3 --restart-at 40
    python3 client/sim80.py --base-url http://dev1:8787 --tokens tokens.json   # 떠 있는 서버(재시작 시나리오 없음)

세션 하나 = 스레드 하나:
    board_watch.py <주소> 를 자식 프로세스로 띄움(Claude Code run_in_background 와 같음) → 끝나면(깨움)
    그 감시가 latency.jsonl 에 남긴 id 를 읽어 그 편지만 ack(세션이 읽고 확인) → 처리 시간(--think) 쉬고 → 재장전.
    세션마다 BOARD_MAIL_HOME 이 따로라 상태·잠금·지연 기록이 실제 기기처럼 갈린다.
보내기: 관리자 토큰으로 무작위 보낸 이 → 한 명(65%) · to+cc(15%) · 여러 to(15%) · 방송(5%).
판정:
    누락 = 받아야 할 (주소, id) 중 끝내 어느 깨움에도 안 나온 것   (방송은 보낸 이 뺀 전원)
    중복 = 같은 (주소, id) 가 깨움 두 번 이상에 나온 것
    지연 = 깨움 시각 − 서버 created_at (같은 기기라 시계 차이 없음)
결과: 표(마크다운)를 찍고 --json 이면 저장. 종료 코드 0 = 누락 0 · 중복 0, 1 = 아니면.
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

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import board_common as bc  # noqa: E402
from load_probe import cpu_seconds  # noqa: E402


class Server:
    def __init__(self, wp1, tmp, tokens_file, port):
        self.wp1, self.tmp, self.tokens_file, self.port = wp1, tmp, tokens_file, port
        self.url = f"http://127.0.0.1:{port}"
        self.db = os.path.join(tmp, "sim.sqlite3")
        self.p = None
        self.cpu = 0.0

    def start(self):
        self.p = subprocess.Popen([sys.executable, "-m", "server.app", "--port", str(self.port), "--db", self.db,
                                   "--tokens", self.tokens_file, "--quiet"], cwd=self.wp1,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(200):
            try:
                urllib.request.urlopen(self.url + "/v0/health", timeout=1).read()
                self.cpu0 = cpu_seconds(self.p.pid)
                return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("서버가 안 떴다")

    def kill(self):
        if self.p and self.p.poll() is None:
            self.cpu += cpu_seconds(self.p.pid) - self.cpu0
            self.p.kill()
            self.p.wait(10)


def metrics_requests(url):
    """/metrics 의 board_mail_requests_total 합 (없으면 None)."""
    try:
        text = urllib.request.urlopen(url + "/metrics", timeout=5).read().decode("utf-8")
    except OSError:
        return None
    tot = 0
    for line in text.splitlines():
        if line.startswith("board_mail_requests_total"):
            tot += float(line.rsplit(" ", 1)[1])
    return tot


class Session(threading.Thread):
    def __init__(self, addr, token, url, home, a, stop):
        super().__init__(daemon=True)
        self.addr, self.token, self.url, self.home, self.a, self.stop = addr, token, url, home, a, stop
        self.seen = {}                # id → 깨움 횟수
        self.wakes = 0
        self.codes = {}
        self.proc = None
        self.lat_pos = 0
        self.rows = []
        self.rnd = random.Random(hash(addr) & 0xffff)

    def new_rows(self):
        path = os.path.join(self.home, "latency.jsonl")
        try:
            with open(path, encoding="utf-8") as fh:
                fh.seek(self.lat_pos)
                data = fh.read()
                self.lat_pos = fh.tell()
        except OSError:
            return []
        out = []
        for line in data.splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
        return out

    def run(self):
        env = dict(os.environ, BOARD_MAIL_HOME=self.home, BOARD_URL=self.url, BOARD_TOKEN=self.token)
        c = bc.Client(self.url, self.token, timeout=10)
        while not self.stop.is_set():
            self.proc = subprocess.Popen([sys.executable, os.path.join(HERE, "board_watch.py"), self.addr,
                                          "--wait", str(self.a.wait), "--interval", str(self.a.interval),
                                          "--fail-limit", "100000"],
                                         env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            rc = self.proc.wait()
            self.codes[rc] = self.codes.get(rc, 0) + 1
            if self.stop.is_set() and rc != 0:
                break
            if rc != 0:
                time.sleep(1)
                continue
            self.wakes += 1
            rows = self.new_rows()
            ids = [r["id"] for r in rows if r.get("id")]
            for r in rows:
                self.rows.append(r)
                self.seen[r["id"]] = self.seen.get(r["id"], 0) + 1
            if ids:                                                       # 세션이 읽고 확인
                for _ in range(5):
                    try:
                        c.ack_many(self.addr, ids)
                        break
                    except (bc.Unreachable, bc.ApiError):
                        time.sleep(1)
            time.sleep(self.rnd.uniform(*self.a.think))                   # 처리 시간 → 재장전

    def kill(self):
        if self.proc and self.proc.poll() is None:
            self.proc.kill()


def main():
    ap = argparse.ArgumentParser(description="80명 동시 감시 시뮬레이션 — 누락·중복·지연·부하")
    ap.add_argument("--wp1", help="wp1-server 체크아웃(서버를 임시 DB 로 띄운다)")
    ap.add_argument("--base-url", help="이미 떠 있는 서버(토큰 파일 필요)")
    ap.add_argument("--tokens", help='--base-url 용 {"admin":…, "boards":{주소:토큰}}')
    ap.add_argument("--boards", type=int, default=80)
    ap.add_argument("--duration", type=float, default=60, help="보내는 시간(초)")
    ap.add_argument("--rate", type=float, default=2, help="초당 편지")
    ap.add_argument("--wait", type=int, default=25)
    ap.add_argument("--interval", type=float, default=5, help="짧은 폴링 간격·불통 뒤 쉬는 시간(board_watch 기본 5)")
    ap.add_argument("--think", type=float, nargs=2, default=[0.2, 2.0], metavar=("최소", "최대"),
                    help="깨움 뒤 재장전까지 처리 시간(초), 기본 0.2~2")
    ap.add_argument("--settle", type=float, default=40, help="보내기를 멈춘 뒤 다 받기를 기다리는 한도(초)")
    ap.add_argument("--restart-at", type=float, help="보내기 시작 몇 초 뒤 서버를 SIGKILL·재시작(--wp1 일 때)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--json", help="결과 JSON 경로")
    a = ap.parse_args()
    if not a.wp1 and not a.base_url:
        ap.error("--wp1 또는 --base-url")
    bc.utf8_stdio()
    rnd = random.Random(a.seed)
    tmp = tempfile.mkdtemp(prefix="board-sim-")
    srv = None
    try:
        if a.base_url:
            with open(a.tokens, encoding="utf-8") as fh:
                tk = json.load(fh)
            boards = sorted(tk["boards"])[: a.boards]
            tokens, admin, url = tk["boards"], tk["admin"], a.base_url.rstrip("/")
        else:
            boards = [f"role:s{i:02d}" for i in range(a.boards)]
            tokens = {b: f"bmt_sim_{i:02d}" for i, b in enumerate(boards)}
            admin = "bmt_sim_admin"
            tf = os.path.join(tmp, "tokens.json")
            with open(tf, "w") as fh:
                json.dump({"admin": admin, "boards": tokens}, fh)
            srv = Server(os.path.abspath(a.wp1), tmp, tf, 19000 + rnd.randrange(900))
            srv.start()
            url = srv.url
        req = {"n": 0.0, "last": metrics_requests(url) or 0.0}

        def req_sample():
            """/metrics 는 서버 재시작 때 0 으로 돌아간다 — 줄어들면 새로 센다."""
            v = metrics_requests(url)
            if v is None:
                return
            req["n"] += v - req["last"] if v >= req["last"] else v
            req["last"] = v

        def restarter():
            time.sleep(a.restart_at)
            req_sample()
            srv.kill()                                                   # SIGKILL — 보내기·긴 폴링 도중
            time.sleep(3)
            srv.start()
            req["last"] = 0.0
            restarted.append(time.monotonic() - t0)
        stop = threading.Event()
        sess = [Session(b, tokens[b], url, os.path.join(tmp, "homes", bc.url_addr(b)), a, stop) for b in boards]
        for s in sess:
            os.makedirs(s.home, exist_ok=True)
            s.start()
        time.sleep(3)                                                    # 감시들이 붙을 때까지

        # 보내기
        admin_c = bc.Client(url, admin, timeout=10)
        expected = {}                                                    # (주소, id) → created_at
        sent, send_err = 0, 0
        t0 = time.monotonic()
        restarted = []
        if a.restart_at and srv:
            threading.Thread(target=restarter, daemon=True).start()
        n = 0
        while time.monotonic() - t0 < a.duration:
            frm = rnd.choice(boards)
            others = [b for b in boards if b != frm]
            r = rnd.random()
            if r < 0.65:
                to, cc = [rnd.choice(others)], []
            elif r < 0.80:
                pick = rnd.sample(others, 3)
                to, cc = pick[:1], pick[1:]
            elif r < 0.95:
                to, cc = rnd.sample(others, rnd.randint(2, 4)), []
            else:
                to, cc = ["all"], []
            lid = bc.new_letter_id(frm)
            body = {"id": lid, "from": frm, "to": to, "cc": cc, "subject": f"sim {n}", "body_md": f"# sim {n}\n",
                    "impact": rnd.choice(["low", "medium", "high"])}
            for attempt in range(30):                                    # 서버 재시작 중이면 같은 id 로 재시도
                try:
                    admin_c.post(body)
                    break
                except (bc.Unreachable, bc.ApiError):
                    send_err += 1
                    time.sleep(0.5)
            else:
                n += 1
                continue
            rcpts = others if to == ["all"] else to + cc
            for b in rcpts:
                expected[(b, lid)] = True
            sent += 1
            n += 1
            time.sleep(max(0.0, (n / a.rate) - (time.monotonic() - t0)))
        send_time = time.monotonic() - t0

        # 다 받을 때까지
        t1 = time.monotonic()
        while time.monotonic() - t1 < a.settle:
            got = {(s.addr, i) for s in sess for i in s.seen}
            if not (set(expected) - got):
                break
            time.sleep(0.5)
        settle_time = time.monotonic() - t1
        req_sample()
        stop.set()
        for s in sess:
            s.kill()
        for s in sess:
            s.join(5)
        if srv:
            srv.kill()

        got = {}
        rows = []
        for s in sess:
            for i, k in s.seen.items():
                got[(s.addr, i)] = k
            rows += s.rows
        missing = sorted(set(expected) - set(got))
        dup = sorted(k for k, v in got.items() if v > 1)
        extra = sorted(set(got) - set(expected))
        lat = sorted(r["latency_ms"] for r in rows if isinstance(r.get("latency_ms"), (int, float)))
        wakes = sum(s.wakes for s in sess)
        codes = {}
        for s in sess:
            for k, v in s.codes.items():
                codes[k] = codes.get(k, 0) + v
        el = send_time + settle_time
        res = {
            "boards": a.boards, "duration_s": round(send_time, 1), "settle_s": round(settle_time, 1),
            "rate": a.rate, "wait_s": a.wait, "think_s": a.think, "restart_at": a.restart_at,
            "letters_sent": sent, "send_retries": send_err, "deliveries_expected": len(expected),
            "delivered": len(set(got) & set(expected)), "missing": len(missing), "duplicate": len(dup),
            "unexpected": len(extra), "wakes": wakes, "letters_per_wake": round(len(got) / wakes, 2) if wakes else None,
            "watch_exit_codes": codes,
            "latency_ms_median": round(statistics.median(lat)) if lat else None,
            "latency_ms_p95": lat[max(0, int(len(lat) * 0.95) - 1)] if lat else None,
            "latency_ms_max": lat[-1] if lat else None,
            "server_cpu_pct": round(100 * srv.cpu / el, 1) if srv else None,
            "server_req_per_s": round(req["n"] / el, 1),
            "restarted_at_s": [round(x, 1) for x in restarted],
            "missing_sample": [list(m) for m in missing[:10]], "duplicate_sample": [list(d) for d in dup[:10]],
        }
        ok = not missing and not dup
        print(f"## sim80 — 감시 {a.boards}개 · {res['duration_s']}초 · {a.rate}통/초 · wait={a.wait}"
              + (f" · {a.restart_at:g}초에 서버 SIGKILL 재시작" if a.restart_at else ""))
        print()
        print("| 항목 | 값 |")
        print("|---|---|")
        for k, label in [("letters_sent", "보낸 편지"), ("deliveries_expected", "받아야 할 (주소, 편지)"),
                         ("delivered", "받음"), ("missing", "**누락**"), ("duplicate", "**중복**"),
                         ("unexpected", "엉뚱한 수신"), ("wakes", "깨움(재장전) 횟수"),
                         ("letters_per_wake", "깨움당 편지"), ("latency_ms_median", "지연 중앙값 ms"),
                         ("latency_ms_p95", "지연 p95 ms"), ("latency_ms_max", "지연 최대 ms"),
                         ("server_cpu_pct", "서버 CPU %"), ("server_req_per_s", "서버 요청/초"),
                         ("send_retries", "보내기 재시도(서버 다운 중)"), ("restarted_at_s", "서버 재시작 시각(초)"), ("settle_s", "보내기 뒤 다 받기까지 초"),
                         ("watch_exit_codes", "감시 종료 코드")]:
            print(f"| {label} | {res[k]} |")
        print()
        print("판정:", "🟢 누락 0 · 중복 0" if ok else f"🔴 누락 {len(missing)} · 중복 {len(dup)}")
        if a.json:
            with open(a.json, "w", encoding="utf-8") as fh:
                json.dump(res, fh, ensure_ascii=False, indent=1)
        return 0 if ok else 1
    finally:
        if srv:
            srv.kill()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
