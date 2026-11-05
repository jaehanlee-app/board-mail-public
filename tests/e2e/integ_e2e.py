#!/usr/bin/env python3
"""통합 e2e — **실제 클라이언트 프로세스**(client/board_watch·board_send·board_inbox)로 직원 80명을 흉내 낸다.

run_e2e.py 가 API 계약을 직접 두드린다면, 여기서는 세션이 실제로 하는 일을 그대로 한다:
  감시를 띄운다 → 깨면(프로세스 종료) 읽은 id 를 ack → 답장을 board_send 로 보낸다 → 감시를 다시 띄운다(재장전).

  C1 conv     80주소 대화 시뮬레이션: 1:1·여럿·cc·방송, 중간에 직원 일부 오프라인(감시 강제 종료·상태 파일 삭제) 후 복귀,
              중간에 서버 SIGKILL → 재기동(그동안 board_send 는 같은 id 로 재시도). 누락 0 · 중복 깨움 0 · 엉뚱한 깨움 0.
  C2 reload   한 주소 감시 재장전 N회(기본 1000): 감시 시작 직후·재장전 틈·묶음 발신을 섞는다. 누락 0 · 중복 0 · 빈 깨움 0.
  C3 latency  편지 생성(board_send 시작) → 감시 프로세스 종료 ms. 긴 폴링(wait=25)·짧은 폴링(5s) 각각.

직원마다 BOARD_MAIL_HOME 을 따로 둔다 = 서로 다른 기기(같은 기기 초인종 없이 서버 경로만 탄다).
깬 편지의 정본 목록은 감시가 쓰는 latency.jsonl(편지마다 한 줄) — 깨움 출력은 20통까지만 찍기 때문.

쓰는 법:
  python3 tests/e2e/integ_e2e.py --wp1 .                 # 저장소에 server/·client/ 가 있을 때(integration)
  python3 tests/e2e/integ_e2e.py --wp1 . --quick         # 축소판
  python3 tests/e2e/integ_e2e.py --wp1 . --only reload --reloads 1000
반환: 0=합격 · 1=불합격 · 2=실행 오류
"""
import argparse
import collections
import datetime
import json
import os
import random
import re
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
import run_e2e as rx  # noqa: E402  (provision · Result · write_report 재사용)

COUNT = re.compile(r"새 편지 (\d+)통")
BELL_ID = re.compile(r"확인하라 — (\S+)\.md")


class Env:
    def __init__(self, a, addrs):
        self.a = a
        self.dir = a.workdir or tempfile.mkdtemp(prefix="bm-integ-")
        self.client = os.path.join(os.path.abspath(a.client_dir), "")
        for f in ("board_watch.py", "board_send.py", "board_inbox.py"):
            if not os.path.isfile(os.path.join(self.client, f)):
                raise SystemExit(f"--client-dir 에 {f} 가 없다: {self.client}")
        sv = os.path.join(os.path.abspath(a.wp1), "server")
        a.server_cmd = f"{{python}} {sv}/app.py --port {{port}} --db {{db}} --quiet"
        a.provision_cmd = f"{{python}} {sv}/admin.py --db {{db}} issue {{addr}} --json"
        a.provision_admin_cmd = f"{{python}} {sv}/admin.py --db {{db}} issue --admin --json"
        t = rx.provision(a, self.dir, addrs)
        self.tok, self.admin_token = t["boards"], t["admin"]
        self.server = bm.Server(a.server_cmd, a.port or bm.free_port(), self.dir,
                                os.path.join(self.dir, "tokens.json"), os.path.join(self.dir, "server.log"))
        self.base = self.server.url
        self.logs = os.path.join(self.dir, "logs")
        os.makedirs(self.logs, exist_ok=True)

    def home(self, addr):
        h = os.path.join(self.dir, "homes", bm.board_path(addr))
        os.makedirs(h, exist_ok=True)
        return h

    def env(self, addr, home=None, token_file=False):
        """home 을 주면 그 기기(폴더)를 같이 쓴다. token_file=True 면 $BOARD_TOKEN 없이 <home>/tokens/<주소__> 파일로."""
        e = dict(os.environ)
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy",
                  "BOARD_TOKEN", "BOARD_MAIL_TOKEN", "PYTHONIOENCODING"):
            e.pop(k, None)          # 루프백 시험 — 사내 프록시를 타지 않게(한계: README)
        h = home or self.home(addr)
        e.update(BOARD_MAIL_HOME=h, BOARD_URL=self.base, NO_PROXY="127.0.0.1,localhost")
        if token_file:
            os.makedirs(os.path.join(h, "tokens"), exist_ok=True)
            tf = os.path.join(h, "tokens", bm.board_path(addr))
            with open(tf, "w") as fh:
                fh.write(self.tok[addr])
            os.chmod(tf, 0o600)
        else:
            e["BOARD_TOKEN"] = self.tok[addr]
        return e

    def api(self, addr):
        return bm.Client(self.base, self.tok[addr], 10)

    def admin(self):
        return bm.Client(self.base, self.admin_token, 10)


# ───────────────────────── 장부 ─────────────────────────

class Ledger:
    """보낸 편지·받아야 할 곳·실제 깨움을 모두 적는다."""

    def __init__(self):
        self.lock = threading.Lock()
        self.sent = {}                # id → {from, want:set, kind, t0 (monotonic), wall0}
        self.wakes = collections.defaultdict(list)   # (id, addr) → [monotonic exit times]
        self.wake_rows = {}           # (id, addr) → latency.jsonl 줄
        self.unexpected = []          # 받을 곳이 아닌데 깸
        self.watch_rc = collections.Counter()
        self.bad_runs = []            # 깼는데 0통·출력 수와 기록 수 불일치·비정상 종료 코드
        self.send_fail = []
        self.send_retry = 0
        self.ack_fail = []
        self.killed_rows = []         # 죽은(강제 종료된) 감시가 남긴 깨움 — 세션은 못 받았다 → 배달로 안 친다
        self.events = []

    def note(self, msg):
        with self.lock:
            self.events.append(f"{datetime.datetime.now(bm.KST):%H:%M:%S.%f}"[:-3] + " " + msg)


def read_new_rows(path, offset):
    """latency.jsonl 의 offset 이후 줄. (rows, new_offset)"""
    try:
        with open(path, "rb") as fh:
            fh.seek(offset)
            data = fh.read()
    except FileNotFoundError:
        return [], offset
    end = data.rfind(b"\n") + 1
    rows = [json.loads(x) for x in data[:end].decode("utf-8").splitlines() if x.strip()]
    return rows, offset + end


# ───────────────────────── 직원 ─────────────────────────

class Employee(threading.Thread):
    def __init__(self, env, led, addr, others, cfg):
        super().__init__(daemon=True)
        self.env, self.led, self.addr, self.others, self.cfg = env, led, addr, others, cfg
        self.home = cfg.get("home") or env.home(addr)
        self.lat = os.path.join(self.home, "latency-" + bm.board_path(addr) + ".jsonl")
        self.log = open(os.path.join(env.logs, bm.board_path(addr) + ".log"), "ab")
        self.off = 0
        self.stop_evt = threading.Event()
        self.offline_until = 0.0
        self.reset_state = False
        self.proc = None
        self.plock = threading.Lock()
        self.killed = False
        self.runs = 0
        self.on_wake = None           # 콜백(직원, [rows]) — 답장 정책

    def penv(self):
        return self.env.env(self.addr, home=self.cfg.get("home"), token_file=self.cfg.get("token_file", False))

    def watch_argv(self):
        return [sys.executable, os.path.join(self.env.client, "board_watch.py"), self.addr,
                "--latency-log", self.lat] + self.cfg.get("watch_args", [])

    def go_offline(self, secs, lose_state):
        """세션 종료 흉내: 감시를 죽이고 secs 동안 다시 안 띄운다."""
        self.offline_until = time.monotonic() + secs
        self.reset_state = lose_state
        with self.plock:
            if self.proc and self.proc.poll() is None:
                self.killed = True
                self.proc.terminate()

    def run(self):
        while not self.stop_evt.is_set():
            if time.monotonic() < self.offline_until:
                self.stop_evt.wait(0.1)
                continue
            if self.reset_state:
                shutil.rmtree(os.path.join(self.home, "state"), ignore_errors=True)
                self.reset_state = False
                self.led.note(f"{self.addr} 상태 파일 삭제 후 복귀(새 기기 흉내)")
            with self.plock:
                if self.stop_evt.is_set():
                    break
                self.killed = False
                self.log.write(f"\n--- run {self.runs + 1} {datetime.datetime.now(bm.KST).isoformat()}\n".encode())
                self.log.flush()
                self.proc = subprocess.Popen(self.watch_argv(), env=self.penv(),
                                             stdout=subprocess.PIPE, stderr=self.log)
            out, _ = self.proc.communicate()
            t_exit = time.monotonic()
            rc = self.proc.returncode
            self.runs += 1
            out = out.decode("utf-8", "replace")
            self.log.write(b"[stdout]\n" + out.encode() + f"[rc={rc}]\n".encode())
            rows, self.off = read_new_rows(self.lat, self.off)
            with self.led.lock:
                self.led.watch_rc[rc] += 1
            if (self.killed or self.stop_evt.is_set()) and rc == 0 and not rows:
                continue
            # 죽이려 했어도 그 전에 스스로 끝났으면(rc=0, 출력 있음) 세션은 받은 것이다 — 종료 코드로 가른다
            if (self.killed or self.stop_evt.is_set()) and rc != 0:
                if rows:          # 죽는 순간 깨운 것 — 세션은 못 읽었다. 배달로 치지 않는다(다시 깨야 합격)
                    with self.led.lock:
                        self.led.killed_rows.extend((r["id"], self.addr) for r in rows)
                continue
            if rc != 0:
                with self.led.lock:
                    self.led.bad_runs.append((self.addr, f"rc={rc}", out[-300:]))
                self.stop_evt.wait(1)
                continue
            self._record(rows, t_exit, out)
            ids = [r["id"] for r in rows]
            if ids:
                self.ack(ids)
            if self.on_wake and rows:
                self.on_wake(self, rows)

    def _record(self, rows, t_exit, out):
        m = COUNT.search(out)
        n_out = int(m.group(1)) if m else None
        out_ids = set(BELL_ID.findall(out))
        row_ids = {r["id"] for r in rows}
        with self.led.lock:
            if not rows or (n_out is not None and n_out != len(rows)):
                self.led.bad_runs.append((self.addr, f"출력 {n_out}통·기록 {len(rows)}줄", out[-300:]))
            # 세션이 실제로 보는 것은 stdout — 20통 이하면 「확인하라 — <id>.md」 id 집합이 기록과 같아야 한다
            elif len(rows) <= 20 and out_ids != row_ids:
                self.led.bad_runs.append((self.addr, f"출력 id ≠ 기록 id (출력에만 {sorted(out_ids - row_ids)[:2]} · 기록에만 {sorted(row_ids - out_ids)[:2]})", out[-300:]))
            elif len(rows) > 20 and not (out_ids <= row_ids and len(out_ids) == 20 and f"외 {len(rows) - 20}통" in out):
                self.led.bad_runs.append((self.addr, f"20통 넘는 깨움 출력 이상 (id {len(out_ids)}개)", out[-300:]))
            for r in rows:
                k = (r["id"], self.addr)
                self.led.wakes[k].append(t_exit)
                self.led.wake_rows.setdefault(k, r)
                s = self.led.sent.get(r["id"])
                if s is not None and self.addr not in s["want"]:
                    self.led.unexpected.append(k)

    def ack(self, ids):
        argv = [sys.executable, os.path.join(self.env.client, "board_inbox.py"), self.addr, "--ack"] + ids
        for _ in range(30):
            p = subprocess.run(argv, env=self.penv(), capture_output=True, text=True)
            if p.returncode == 0:
                return
            if self.stop_evt.wait(1):
                break
        with self.led.lock:
            self.led.ack_fail.append((self.addr, ids[:3], p.stderr[-200:]))

    def baseline(self):
        """앞 시나리오가 남긴 편지(방송 등)는 기준으로 삼는다 — 이 시나리오의 편지만 세게."""
        subprocess.run(self.watch_argv() + ["--baseline", "--once"], env=self.penv(), capture_output=True, timeout=60)
        self.off = os.path.getsize(self.lat) if os.path.exists(self.lat) else 0

    def stop(self):
        self.stop_evt.set()
        with self.plock:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()


def send_letter(env, led, frm, to, cc, subject, body, kind, deadline_s=120, impact="low",
                home=None, ring=False, token_file=False, retry=True, path_cb=None):
    """board_send.py 로 보낸다. 서버 불통(코드 1)이면 같은 파일(=같은 id)로 다시. id 를 돌려준다.
    retry=False 면 불통일 때 (None, 파일 경로)를 path_cb 로 넘기고 끝(폴백 시험용)."""
    out_dir = os.path.join(home or env.home(frm), "outbox")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"{time.time_ns()}_{random.randint(0, 999999):06d}.md")
    lst = lambda v: "[" + ", ".join(v) + "]"
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("---\ntype: handoff\ndomain: meta\n"
                 f"from: {frm}\nto: {'all' if to == ['all'] else lst(to)}\n"
                 + (f"cc: {lst(cc)}\n" if cc else "")
                 + f"for_program: teams\nstatus: open\nimpact: {impact}\n---\n\n# {subject}\n\n{body}\n")
    t0, wall0 = time.monotonic(), time.time()
    argv = [sys.executable, os.path.join(env.client, "board_send.py"), path] + ([] if ring else ["--no-ring"])
    penv = env.env(frm, home=home, token_file=token_file)
    dl = t0 + deadline_s
    tries = 0
    while True:
        tries += 1
        p = subprocess.run(argv, env=penv, capture_output=True, text=True)
        if p.returncode == 0:
            break
        if p.returncode == 1 and not retry:
            if path_cb:
                path_cb(path)
            return None
        if p.returncode != 1 or time.monotonic() > dl:
            with led.lock:
                led.send_fail.append((frm, p.returncode, (p.stderr or p.stdout)[-300:]))
            return None
        with led.lock:
            led.send_retry += 1
        time.sleep(0.3)
    m = re.search(r"^id:\s*(\S+)\s*$", open(path, encoding="utf-8").read(), re.M)
    lid = m.group(1) if m else None
    want = set(cc) | (set(env.everyone) - {frm} if to == ["all"] else set(to))
    want.discard(frm)
    with led.lock:
        led.sent[lid] = {"from": frm, "want": want, "kind": kind, "t0": t0, "wall0": wall0, "tries": tries}
    return lid


def final_checks(env, led, emps):
    """멈춘 뒤: 직원 전원 board_watch --once 가 아무것도 다시 깨지 않는가 + 서버 unread 잔여."""
    rewake, lock = [], threading.Lock()

    def one(e):
        try:
            p = subprocess.run(e.watch_argv() + ["--once"], env=e.penv(), capture_output=True, text=True, timeout=60)
            rc = p.returncode
        except Exception as ex:       # 시간 초과 등도 「확인 못 함」 = 불합격
            rc = f"예외 {type(ex).__name__}"
        rows, e.off = read_new_rows(e.lat, e.off)
        if rows or rc != 0:
            with lock:
                rewake.append(f"{e.addr}({len(rows)}통 rc={rc})")
    ts = [threading.Thread(target=one, args=(e,)) for e in emps]
    for t in ts:
        t.start()
    for t in ts:
        t.join(90)
    residual = {}
    for e in emps:
        ls, _, _ = env.api(e.addr).list_all(e.addr, state="unread")
        residual[e.addr] = len([x for x in ls if bm.lid_of(x) in led.sent])
    return rewake, residual


def lat_stats(led, ids=None, exclude_addrs=()):
    """(생성→감시 종료 ms [board_send 시작 기준], 서버 created_at → 감시 woke_at ms [latency.jsonl])"""
    a, b = [], []
    for (lid, addr), ts in led.wakes.items():
        s = led.sent.get(lid)
        if not s or (ids is not None and lid not in ids) or addr in exclude_addrs:
            continue
        a.append((ts[0] - s["t0"]) * 1000)
        r = led.wake_rows.get((lid, addr))
        if r and r.get("latency_ms") is not None:
            b.append(r["latency_ms"])
    return bm.summarize(a), bm.summarize(b)


def ms(s, k):
    v = s.get(k)
    return "—" if v is None else f"{v:,.0f}ms"


def verify(R, led, env, label=""):
    """누락·중복·엉뚱한 깨움·서버 저장 확인. (missing 목록)"""
    want = {(lid, a) for lid, s in led.sent.items() for a in s["want"]}
    got = set(led.wakes)
    missing = sorted(want - got)
    dup = sorted(k for k, v in led.wakes.items() if len(v) > 1)
    # 끝에서 다시 계산한다 — 감시가 board_send 끝나기 전에 깨면 그때는 장부에 아직 없다
    unexpected = sorted(k for k in got if k[0] in led.sent and k not in want)
    unknown = sorted(k for k in got if k[0] not in led.sent)
    R.check(f"{label}누락 (받아야 할 깨움 {len(want)}건)", len(missing), "0", not missing and len(want) > 0)
    R.check(f"{label}중복 깨움 (같은 편지로 같은 직원이 두 번)", len(dup), "0", not dup)
    R.check(f"{label}엉뚱한 깨움 (수신자가 아닌데 깸 · 장부에 없는 편지로 깸)", f"{len(unexpected)} · {len(unknown)}", "0 · 0",
            not unexpected and not unknown)
    if led.killed_rows:
        R.check(f"{label}강제 종료 순간 깬 것 → 다음 감시가 다시 깨움", f"{sum(k in got for k in led.killed_rows)}/{len(led.killed_rows)}",
                "전부", all(k in got for k in led.killed_rows))
    R.check(f"{label}이상한 감시 실행 (0통 깨움·출력/기록 불일치·비정상 종료)", len(led.bad_runs), "0", not led.bad_runs)
    R.check(f"{label}보내기 최종 실패", len(led.send_fail), "0", not led.send_fail)
    R.check(f"{label}ack 실패", len(led.ack_fail), "0", not led.ack_fail)
    if unexpected or unknown:
        R.notes.append("엉뚱한 깨움 예: " + ", ".join(f"{l}→{a}" for l, a in (unexpected + unknown)[:5]))
    if missing:
        R.notes.append("누락 예: " + ", ".join(f"{l}→{a}" for l, a in missing[:5]))
    if dup:
        R.notes.append("중복 예: " + ", ".join(f"{l}→{a}×{len(led.wakes[(l, a)])}" for l, a in dup[:5]))
    for x in (led.bad_runs[:3] + led.send_fail[:3] + led.ack_fail[:3]):
        R.notes.append("오류 예: " + str(x)[:300])
    return missing


def server_side(R, env, led):
    ex, _ = env.admin().export_all()
    ids = collections.Counter(bm.lid_of(x) for x in ex)
    mine = [lid for lid in led.sent if lid]
    lost = [x for x in mine if ids.get(x, 0) == 0]
    dup = [x for x in mine if ids.get(x, 0) > 1]
    R.check(f"서버 export: 보낸 {len(mine)}통 전부 한 번씩", f"없음 {len(lost)} · 두 번 {len(dup)}", "0 · 0",
            not lost and not dup)


# ───────────────────────── C1 대화 ─────────────────────────

def c1_conv(env, R, a):
    led = Ledger()
    people = env.people
    emps = {}
    budget = {"left": a.letters, "lock": threading.Lock()}

    def take():
        with budget["lock"]:
            if budget["left"] <= 0:
                return False
            budget["left"] -= 1
            return True

    def pick(frm, k):
        return random.sample([p for p in people if p != frm], k)

    def reply(emp, rows):
        for r in rows:
            s = led.sent.get(r["id"]) or {}
            p = 0.05 if s.get("kind") == "all" else a.reply_p
            if random.random() >= p or not take():
                continue
            frm, to = emp.addr, [r.get("from")]
            cc = pick(frm, 1) if random.random() < 0.25 else []
            cc = [x for x in cc if x not in to]
            send_letter(env, led, frm, to, cc, "re: " + r["id"][-6:], f"답장 {r['id']}", "cc" if cc else "1:1")

    for p in people:
        e = Employee(env, led, p, people, {"watch_args": a.watch_args})
        e.on_wake = reply
        emps[p] = e
        e.start()
    time.sleep(1.5)        # 감시가 전부 긴 폴링에 들어갈 시간
    led.note(f"직원 {len(emps)}명 감시 시작")

    total = a.letters
    marks = {"offline": int(total * 0.3), "restart": int(total * 0.6)}
    done = {"offline": False, "restart": False}
    offline_set = random.sample(people, a.offline_n)
    t_start = time.monotonic()

    def seeder():
        while take():
            frm = random.choice(people)
            r = random.random()
            if r < a.bcast_p:
                to, cc, kind = ["all"], [], "all"
            elif r < a.bcast_p + 0.25:
                to, cc, kind = pick(frm, 1), pick(frm, 2), "cc"
                cc = [x for x in cc if x not in to]
            elif r < a.bcast_p + 0.45:
                to, cc, kind = pick(frm, random.randint(2, 4)), [], "many"
            else:
                to, cc, kind = pick(frm, 1), [], "1:1"
            send_letter(env, led, frm, to, cc, f"conv {kind}", f"대화 {kind} — {frm}", kind,
                        impact=random.choice(["low", "medium", "high"]))
            time.sleep(a.seed_gap)
    seeders = [threading.Thread(target=seeder, daemon=True) for _ in range(a.seeders)]
    for s in seeders:
        s.start()

    down = None
    restart_win = [float("inf"), float("-inf")]
    while any(s.is_alive() for s in seeders) or budget["left"] > 0:
        sent_n = total - budget["left"]
        if not done["offline"] and sent_n >= marks["offline"]:
            done["offline"] = True
            for i, p in enumerate(offline_set):
                emps[p].go_offline(a.offline_secs, lose_state=(i % 2 == 0))
            led.note(f"오프라인 {len(offline_set)}명 {a.offline_secs}s (절반 상태 삭제)")
        if not done["restart"] and sent_n >= marks["restart"]:
            done["restart"] = True
            led.note("서버 SIGKILL")
            t = time.monotonic()
            restart_win[0] = t
            env.server.kill()
            time.sleep(a.down_secs)
            env.server.start()
            down = time.monotonic() - t
            restart_win[1] = time.monotonic()
            led.note(f"서버 재기동 (다운 {down:.2f}s)")
        time.sleep(0.05)
        if time.monotonic() - t_start > a.conv_timeout:
            led.note("대화 시간 초과")
            break
    for s in seeders:
        s.join(130)
    # 오프라인 직원 복귀 + 배달 마무리 기다림
    def drained():
        with led.lock:
            want = {(lid, x) for lid, s in led.sent.items() for x in s["want"]}
            return want <= set(led.wakes)
    wait_s = max(0, max(e.offline_until for e in emps.values()) - time.monotonic()) + a.drain_secs
    rx.wait_until(drained, wait_s, 0.2)
    time.sleep(1.0)        # 늦게 오는 중복 깨움도 잡게
    for e in emps.values():
        e.stop()
    for e in emps.values():
        e.join(10)
    wall = time.monotonic() - t_start
    rewake, residual = final_checks(env, led, list(emps.values()))

    kinds = collections.Counter(s["kind"] for s in led.sent.values())
    deliveries = sum(len(s["want"]) for s in led.sent.values())
    runs = sum(e.runs for e in emps.values())
    R.metrics.update({"people": len(people), "letters": len(led.sent), "kinds": dict(kinds),
                      "deliveries": deliveries, "watch_runs": runs, "watch_rc": dict(led.watch_rc),
                      "send_retries": led.send_retry, "server_down_s": rx.f3(down), "wall_s": rx.f3(wall),
                      "events": led.events})
    R.check(f"대화: {len(people)}명 · 편지 {len(led.sent)}통 "
            f"(1:1 {kinds['1:1']} · 여럿 {kinds['many']} · cc {kinds['cc']} · 방송 {kinds['all']}) · 배달 {deliveries}건 · 감시 실행 {runs}회",
            f"{wall:.0f}s", "기록", True, hard=False)
    verify(R, led, env)
    off_ids = [(lid, x) for lid, s in led.sent.items() for x in s["want"] if x in offline_set]
    off_miss = [k for k in off_ids if k not in led.wakes]
    R.check(f"오프라인→복귀 {len(offline_set)}명(절반 상태 파일 삭제) 앞 편지 회수", f"{len(off_ids) - len(off_miss)}/{len(off_ids)}",
            "전부", not off_miss)
    R.check("서버 SIGKILL 동안 board_send 재시도(같은 id) 횟수", led.send_retry, "> 0 (정말 다운 중에 보냈나)", led.send_retry > 0)
    R.check("끝난 뒤 직원 전원 --once: 다시 깨지 않음", f"{len(rewake)}명", "0", not rewake)
    R.check("끝난 뒤 서버 unread 잔여 (깬 편지는 전부 ack 됨)", sum(residual.values()), "0", not any(residual.values()))
    if rewake:
        R.notes.append("다시 깸 예: " + ", ".join(rewake[:5]))
    server_side(R, env, led)
    s1, s2 = lat_stats(led)
    R.metrics["latency_send_to_exit_ms"] = {k: rx.f3(v) for k, v in s1.items()}
    R.metrics["latency_created_to_woke_ms"] = {k: rx.f3(v) for k, v in s2.items()}
    R.check("대화 중 지연 생성→감시 종료 p50 / p95 / 최대 (전부 — 재장전·오프라인·서버 다운 포함)",
            f"{ms(s1, 'median')} / {ms(s1, 'p95')} / {ms(s1, 'max')}", "기록", True, hard=False)
    calm = {lid for lid, s in led.sent.items()
            if not (restart_win[0] - 1 <= s["t0"] <= restart_win[1] + 10)}
    c1, _ = lat_stats(led, calm, exclude_addrs=set(offline_set))
    R.metrics["latency_calm_send_to_exit_ms"] = {k: rx.f3(v) for k, v in c1.items()}
    # 꼬리 분석용: 평온 구간에서 가장 느린 5건 — 받는 이가 그때 무엇을 하고 있었나(감시 실행 수·그 직원이 보낸 편지 수)
    slow = []
    for (lid, addr), ts in led.wakes.items():
        sv = led.sent.get(lid)
        if sv and lid in calm and addr not in offline_set:
            slow.append(((ts[0] - sv["t0"]) * 1000, lid, addr, sv["kind"]))
    slow.sort(reverse=True)
    sent_by = collections.Counter(sv["from"] for sv in led.sent.values())
    R.metrics["slowest_calm"] = [{"ms": round(x[0]), "id": x[1], "to": x[2], "kind": x[3],
                                  "recipient_runs": emps[x[2]].runs, "recipient_sent": sent_by[x[2]]} for x in slow[:5]]
    if slow:
        R.notes.append("평온 구간 느린 배달: " + ", ".join(f"{round(x[0])}ms→{x[2]}(직원이 보낸 편지 {sent_by[x[2]]}통)" for x in slow[:3]))
    R.check("대화 중 지연 — 오프라인 직원 앞·서버 다운 전후 편지 뺌",
            f"{ms(c1, 'median')} / {ms(c1, 'p95')} / {ms(c1, 'max')} (n={c1['n']})", "기록", True, hard=False)
    R.led = led


# ───────────────────────── C2 재장전 반복 ─────────────────────────

def c2_reload(env, R, a):
    led = Ledger()
    rcv, frm = "proj:rl-recv", "proj:rl-send"
    env.everyone_extra = None
    emp = Employee(env, led, rcv, [], {"watch_args": a.watch_args})
    emp.baseline()
    snd = env.api(frm)
    adm_ack = env.api(rcv)
    modes = collections.Counter()
    t0 = time.monotonic()
    pending_pre = []

    def post(n):
        ids = []
        for _ in range(n):
            lid = bm.new_id(frm)
            with led.lock:
                led.sent[lid] = {"from": frm, "want": {rcv}, "kind": "rl", "t0": time.monotonic(), "wall0": time.time()}
            snd.post(bm.letter(frm, [rcv], subject="reload", body=lid, lid=lid))
            ids.append(lid)
        return ids

    for i in range(a.reloads):
        m = random.random()
        argv = emp.watch_argv()
        if i == a.reloads // 2:
            mode = "쌓인 150통(쪽 넘김 has_more)"
            post(150)
            m = 0.0                 # 아래 '미리 도착' 갈래로 — 추가 발신 없이 바로 감시
            p = subprocess.Popen(argv, env=emp.penv(), stdout=subprocess.PIPE, stderr=emp.log)
        elif m < 0.15:
            mode = "재장전 틈에 미리 도착"
            post(random.randint(1, 3))
        if i != a.reloads // 2:
            p = subprocess.Popen(argv, env=emp.penv(), stdout=subprocess.PIPE, stderr=emp.log)
        if m >= 0.15:
            if m < 0.35:
                mode = "감시 시작 직후(첫 폴링 경합)"
                time.sleep(random.uniform(0, 0.08))
                post(1)
            elif m < 0.5:
                mode = "묶음 2~5통"
                time.sleep(random.uniform(0.05, 0.3))
                post(random.randint(2, 5))
            else:
                mode = "긴 폴링 중 도착"
                time.sleep(random.uniform(0.15, 0.4))
                post(1)
        modes[mode] += 1
        try:
            out, _ = p.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            p.kill()
            out, _ = p.communicate()
            led.bad_runs.append((rcv, f"run {i} 60s 안에 안 깸", ""))
        t_exit = time.monotonic()
        rows, emp.off = read_new_rows(emp.lat, emp.off)
        led.watch_rc[p.returncode] += 1
        if p.returncode != 0:
            led.bad_runs.append((rcv, f"run {i} rc={p.returncode}", out.decode()[-200:]))
        emp._record(rows, t_exit, out.decode("utf-8", "replace"))
        if random.random() < 0.5:       # 절반은 ack, 절반은 안 읽은 채로 재장전
            for r in rows:
                adm_ack.ack(r["id"])
        if (i + 1) % 100 == 0:
            print(f"   재장전 {i + 1}/{a.reloads} · 보낸 {len(led.sent)} · 깸 {len(led.wakes)}", flush=True)
    # 마지막 묶음 일부는 감시가 끝난 뒤 도착할 수 있다 → 다음 재장전이 받아야 정상. 남은 게 있으면 한 번 더 띄운다.
    if {lid for lid in led.sent} - {k[0] for k in led.wakes}:
        q = subprocess.Popen(emp.watch_argv(), env=emp.penv(), stdout=subprocess.PIPE, stderr=emp.log)
        try:
            o, _ = q.communicate(timeout=10)          # 남은 게 있으면 바로 깬다. 10초 안에 안 깨면 = 남은 게 없다고 본다
        except subprocess.TimeoutExpired:
            q.kill()
            o, _ = q.communicate()
        rows, emp.off = read_new_rows(emp.lat, emp.off)
        if rows:
            emp._record(rows, time.monotonic(), o.decode("utf-8", "replace"))
        modes["마지막 회수 재장전"] += 1
    # 그다음 아무것도 안 올 때 깨면 안 된다: --once 로 한 번 확인
    p = subprocess.run(emp.watch_argv() + ["--once"], env=emp.penv(), capture_output=True, text=True)
    rows, emp.off = read_new_rows(emp.lat, emp.off)
    R.check("끝난 뒤 --once: 새 편지 없음(남은 것으로 다시 깨지 않음)", "없음" if not rows else f"{len(rows)}통 다시 깸",
            "없음", not rows and p.returncode == 0)
    wall = time.monotonic() - t0
    R.metrics.update({"reloads": a.reloads, "letters": len(led.sent), "modes": dict(modes),
                      "watch_rc": dict(led.watch_rc), "wall_s": rx.f3(wall)})
    R.check(f"재장전 {a.reloads}회 · 편지 {len(led.sent)}통 (" + " · ".join(f"{k} {v}" for k, v in modes.items()) + ")",
            f"{wall:.0f}s", "기록", True, hard=False)
    verify(R, led, env)
    s1, s2 = lat_stats(led)
    R.metrics["latency_send_to_exit_ms"] = {k: rx.f3(v) for k, v in s1.items()}
    R.metrics["latency_created_to_woke_ms"] = {k: rx.f3(v) for k, v in s2.items()}
    emp.log.close()


# ───────────────────────── C3 지연 ─────────────────────────

def c3_latency(env, R, a):
    out = {}
    for label, args, n, settle in (("긴 폴링 wait=25 (기본)", [], a.lat_n, (0.3, 3.0)),
                                   ("짧은 폴링 --wait 0 --interval 5", ["--wait", "0", "--interval", "5"], a.lat_n_short, (0.3, 5.0)),
                                   ("짧은 폴링 --wait 0 --interval 1", ["--wait", "0", "--interval", "1"], a.lat_n_short, (0.3, 1.0))):
        led = Ledger()
        rcv, frm = "proj:lat-recv", "proj:lat-send"
        emp = Employee(env, led, rcv, [], {"watch_args": args})
        shutil.rmtree(os.path.join(emp.home, "state"), ignore_errors=True)
        emp.baseline()
        for i in range(n):
            p = subprocess.Popen(emp.watch_argv(), env=emp.penv(), stdout=subprocess.PIPE, stderr=emp.log)
            time.sleep(random.uniform(*settle))   # 감시가 기다리는 중 아무 때나 도착
            lid = send_letter(env, led, frm, [rcv], [], "lat", f"지연 {i}", "1:1")
            try:
                o, _ = p.communicate(timeout=60)
            except subprocess.TimeoutExpired:
                p.kill()
                o, _ = p.communicate()
            t_exit = time.monotonic()
            rows, emp.off = read_new_rows(emp.lat, emp.off)
            emp._record(rows, t_exit, o.decode("utf-8", "replace"))
            for r in rows:
                env.api(rcv).ack(r["id"])
        s1, s2 = lat_stats(led)
        miss = [lid for lid in led.sent if (lid, rcv) not in led.wakes]
        out[label] = {"send_to_exit_ms": {k: rx.f3(v) for k, v in s1.items()},
                      "created_to_woke_ms": {k: rx.f3(v) for k, v in s2.items()}, "missing": len(miss)}
        R.check(f"[{label}] 생성→감시 종료 p50 / p95 / 최대 (n={s1['n']})",
                f"{ms(s1, 'median')} / {ms(s1, 'p95')} / {ms(s1, 'max')}", "기록", True, hard=False)
        R.check(f"[{label}] 서버 created_at→woke_at p50 / p95 / 최대",
                f"{ms(s2, 'median')} / {ms(s2, 'p95')} / {ms(s2, 'max')}", "기록", True, hard=False)
        R.check(f"[{label}] 보낸 {len(led.sent)}/{n} · 누락 · 보내기 실패", f"{len(miss)} · {len(led.send_fail)}", "n 전부 · 0 · 0",
                not miss and not led.send_fail and len(led.sent) == n and s1["n"] == n)
        if label.startswith("긴"):
            R.check("[긴 폴링] 생성→감시 종료 p50 / 최대", f"{ms(s1, 'median')} / {ms(s1, 'max')}",
                    f"≤ {a.long_p50_ms:.0f}ms / ≤ {a.long_max_ms:.0f}ms (잠정)",
                    s1["n"] and s1["median"] <= a.long_p50_ms and s1["max"] <= a.long_max_ms)
            R.check("[긴 폴링] 생성→감시 종료 p95", ms(s1, "p95"), f"≤ {a.long_p95_ms:.0f}ms (잠정)",
                    s1["n"] and s1["p95"] <= a.long_p95_ms)
        else:
            iv = float(args[args.index("--interval") + 1])
            R.check(f"[{label}] 생성→감시 종료 최대", ms(s1, "max"), f"≤ 간격 {iv:g}s + 1s",
                    s1["n"] and s1["max"] <= (iv + 1) * 1000)
        emp.log.close()
    R.metrics["latency"] = out


# ───────────────────────── C4 제품 폴백 경로 ─────────────────────────

def _wait_log(path, pat, timeout):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        try:
            if re.search(pat, open(path, encoding="utf-8", errors="replace").read()):
                return True
        except FileNotFoundError:
            pass
        time.sleep(0.1)
    return False


def c4_fallback(env, R, a):
    """제품 코드만으로: 서버 다운 → board_watch 가 inbox.py 폴백 → board_send 실패분을 볼트에 → 감시가 볼트로 깸
    → 서버 복구 → server/vault.py import(같은 id) → 감시가 같은 편지로 다시 깨지 않음 → export·compare 바이트 일치."""
    vault = os.path.join(env.dir, "vault-c4")
    tools, box = os.path.join(vault, "_meta", "tools"), os.path.join(vault, "_meta", "handoffs")
    os.makedirs(tools, exist_ok=True)
    os.makedirs(box, exist_ok=True)
    shutil.copy(os.path.join(bm.REPO, "reference", "inbox.py"), os.path.join(tools, "inbox.py"))
    sv = os.path.join(os.path.abspath(a.wp1), "server", "vault.py")
    venv = dict(env.env("proj:fb-send"), BOARD_MAIL_TOKEN=env.admin_token)

    def vault_cmd(*args):
        p = subprocess.run([sys.executable, sv, "--url", env.base] + list(args), env=venv, capture_output=True, text=True)
        return p.returncode, (p.stdout + p.stderr).strip()

    for variant, named_by_id in (("볼트 파일 이름 = 아무 이름(현행 손편지처럼)", False), ("볼트 파일 이름 = <id>.md", True)):
        led = Ledger()
        rcv, frm = "proj:fb-recv", "proj:fb-send"
        emp = Employee(env, led, rcv, [], {"watch_args": ["--inbox-py", os.path.join(tools, "inbox.py"), "--fail-limit", "2",
                                                          "--interval", "0.5", "--fallback-interval", "1", "--wait", "5"]})
        shutil.rmtree(os.path.join(emp.home, "state"), ignore_errors=True)
        emp.off = os.path.getsize(emp.lat) if os.path.exists(emp.lat) else 0
        wlog = os.path.join(env.logs, f"c4-{int(named_by_id)}.log")
        p = subprocess.Popen(emp.watch_argv() + ["--baseline"], env=emp.penv(), stdout=subprocess.PIPE,
                             stderr=open(wlog, "w"), text=True)
        time.sleep(1.0)
        env.server.stop(signal.SIGTERM)
        fell = _wait_log(wlog, "🔁 폴백 — 볼트 감시", 20)
        R.check(f"[{variant}] 서버 내림 → 감시가 inbox.py 폴백으로 전환", "전환" if fell else "안 함", "전환", fell)
        holder = {}
        t0 = time.monotonic()
        send_letter(env, led, frm, [rcv], [], "폴백 편지", "서버가 없을 때 쓴 편지", "1:1", retry=False,
                    path_cb=lambda x: holder.update(path=x))
        src = holder.get("path")
        lid = None
        if src:
            text = open(src, encoding="utf-8").read()
            m = re.search(r"^id:\s*(\S+)\s*$", text, re.M)
            lid = m.group(1) if m else None
            name = (lid + ".md") if named_by_id else os.path.basename(src)
            shutil.copy(src, os.path.join(box, name))            # 보낸 이가 볼트 편지로 보냄
        R.check(f"[{variant}] board_send 불통 → 코드 1, 파일에 id 미리 적힘", lid or "없음", "id 있음", bool(lid))
        try:
            out, _ = p.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            p.kill()
            out, _ = p.communicate()
        dt = time.monotonic() - t0
        woke_vault = "볼트 폴백" in out and (lid or "?") and (name.rsplit(".md", 1)[0] in out)
        R.check(f"[{variant}] 감시가 볼트 편지로 깸 (현행 inbox_watch 방식)", f"{dt * 1000:.0f}ms" if woke_vault else "안 깸",
                "깸", bool(woke_vault))
        env.server.start()
        rc, msg = vault_cmd("import", os.path.join(box, name))
        R.check(f"[{variant}] 복구 뒤 server/vault.py import (같은 id)", msg.splitlines()[-1] if msg else rc, "새로 1",
                rc == 0 and "새로 1" in msg)
        srv = env.admin().get(lid) if lid else None
        R.check(f"[{variant}] 서버에 같은 id", (srv or {}).get("id") == lid, "True", (srv or {}).get("id") == lid)
        rc, msg = vault_cmd("import", os.path.join(box, name))
        R.check(f"[{variant}] import 다시 → 중복으로 건너뜀(멱등)", msg.splitlines()[-1] if msg else rc, "새로 0 · 중복 1",
                "새로 0" in msg and "중복 1" in msg)
        # 재장전: 서버에 올라온 같은 편지로 다시 깨면 이중 깨움
        q = subprocess.run(emp.watch_argv() + ["--once"], env=emp.penv(), capture_output=True, text=True, timeout=60)
        again = bool(lid) and lid in q.stdout
        R.check(f"[{variant}] 재장전 --once 실행 정상", q.returncode, "0", q.returncode == 0)
        # KD-1(볼트 폴백 이중 깨움)은 통합본에서 고쳐졌다 → 다시 엄격 판정(회귀 시험)
        R.check(f"[{variant}] 복구 뒤 재장전: 같은 편지로 다시 깨지 않음 (SPEC 이중 깨움 방지 · KD-1 회귀)",
                "다시 깸" if again else "안 깸", "안 깸", not again)
        if again:
            R.notes.append(f"[{variant}] 이중 깨움: 볼트 폴백 때 감시는 파일 이름 `{name}` 을 알린 것으로 적고, 서버에는 id `{lid}` 로 올라와 "
                           "다른 편지로 본다 — client/board_watch.py 폴백이 frontmatter id 를 읽어야 함")
        # 볼트 사본 ↔ 서버: 바이트 대조 (전체를 export 한 폴더에 원본을 더해 compare)
        exp = os.path.join(env.dir, f"vault-c4-export-{int(named_by_id)}")
        rc1, m1 = vault_cmd("export", exp)
        md = env.admin().req("GET", f"/v0/letters/{lid}/md")[1] if lid else ""
        same = isinstance(md, str) and md == open(os.path.join(box, name), encoding="utf-8").read()
        R.check(f"[{variant}] 서버 마크다운 = 볼트 원본(바이트)", same, "True", same)
        # export 폴더의 그 편지를 **볼트 원본으로 덮어쓰고** compare → 원본이 서버와 같아야 불일치 0
        exp_file = next((os.path.join(exp, f) for f in os.listdir(exp) if lid and lid.replace(":", "__") in f), None)
        if exp_file:
            shutil.copy(os.path.join(box, name), exp_file)
        rc2, m2 = vault_cmd("compare", exp)
        R.check(f"[{variant}] 볼트 원본을 넣은 폴더 ↔ 서버 compare 불일치 0", m2.splitlines()[0] if m2 else rc2,
                "서버에만 0 · 폴더에만 0 · 불일치 0", rc2 == 0 and bool(exp_file))
        if exp_file:                              # 양성 대조: 한 글자 고치면 불일치 1
            with open(exp_file, "a", encoding="utf-8") as fh:
                fh.write("고침\n")
            rc3, m3 = vault_cmd("compare", exp)
            R.check(f"[{variant}] 양성 대조: 고친 사본 → compare 가 불일치 1 로 잡음", m3.splitlines()[0] if m3 else rc3, "불일치 1",
                    rc3 == 1 and "불일치 1" in m3)
        env.api(rcv).ack(lid) if lid else None


# ───────────────────────── C5 같은 기기 · 초인종 · 토큰 파일 ─────────────────────────

def c5_device(env, R, a):
    """같은 기기(BOARD_MAIL_HOME 공유)의 두 세션: 토큰은 <home>/tokens/<주소__> 파일, board_send 가 초인종을 누른다."""
    led = Ledger()
    home = os.path.join(env.dir, "homes", "shared-device")
    snd, rcv = "proj:dev-a", "proj:dev-b"
    env.everyone = {snd, rcv}
    cfg = {"home": home, "token_file": True, "watch_args": []}
    emp = Employee(env, led, rcv, [], cfg)
    env.env(snd, home=home, token_file=True)       # 보낸 이 토큰 파일도 만든다
    emp.baseline()
    srcs = collections.Counter()
    n = a.device_n
    for i in range(n + 1):
        down = i == n                               # 마지막 한 번은 서버를 내리고(초인종만으로 깨야 함)
        p = subprocess.Popen(emp.watch_argv(), env=emp.penv(), stdout=subprocess.PIPE, stderr=emp.log, text=True)
        time.sleep(random.uniform(0.3, 1.0))
        holder = {}
        if down:
            env.server.stop(signal.SIGTERM)
            send_letter(env, led, snd, [rcv], [], "초인종 불통", "서버 없이", "bell", home=home, ring=True,
                        token_file=True, retry=False, path_cb=lambda x: holder.update(path=x))
        else:
            send_letter(env, led, snd, [rcv], [], f"같은 기기 {i}", "초인종", "bell", home=home, ring=True, token_file=True)
        try:
            out, _ = p.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            p.kill()
            out, _ = p.communicate()
        t_exit = time.monotonic()
        m = re.search(r"\((게시판[^)]*|초인종[^)]*)\)", out)
        srcs[m.group(1) if m else "?"] += 1
        rows, emp.off = read_new_rows(emp.lat, emp.off)
        if down:
            ok = "초인종" in out and os.path.basename(holder.get("path", "?")) in out
            R.check("서버 불통 중 같은 기기 초인종으로 깸", "깸" if ok else out[-120:], "깸 (초인종 — 서버 불통)", ok)
            env.server.start()
        else:
            emp._record(rows, t_exit, out)
            for r in rows:
                env.api(rcv).ack(r["id"])
    # 서버가 살아 있을 때 초인종 경로: 초인종을 먼저 누르고(서버에 아직 없음) 1초 뒤 올린다 → 한 통으로 깨야 한다
    p = subprocess.Popen(emp.watch_argv(), env=emp.penv(), stdout=subprocess.PIPE, stderr=emp.log, text=True)
    time.sleep(0.8)
    lid = bm.new_id(snd)
    bdir = os.path.join(home, "bell", bm.board_path(rcv))
    with open(os.path.join(bdir, ".t.tmp"), "w", encoding="utf-8") as fh:
        fh.write(f"확인하라 — {lid}.md\n")
    os.replace(os.path.join(bdir, ".t.tmp"), os.path.join(bdir, lid + ".md.ring"))
    with led.lock:
        led.sent[lid] = {"from": snd, "want": {rcv}, "kind": "bell", "t0": time.monotonic(), "wall0": time.time()}
    time.sleep(0.5)
    env.api(snd).post(bm.letter(snd, [rcv], subject="초인종 먼저", body="bell first", lid=lid))
    try:
        out, _ = p.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        p.kill()
        out, _ = p.communicate()
    rows, emp.off = read_new_rows(emp.lat, emp.off)
    emp._record(rows, time.monotonic(), out)
    for r in rows:
        env.api(rcv).ack(r["id"])
    m = re.search(r"\((게시판[^)]*|초인종[^)]*)\)", out)
    srcs[m.group(1) if m else "?"] += 1
    left = [f for f in os.listdir(bdir) if f.endswith(".ring")]
    R.check("서버 살아 있을 때 초인종 먼저 → 서버 편지와 같은 id 로 합쳐 한 통 · 초인종 소비",
            f"{len(rows)}통 ({m.group(1) if m else '?'}) · 남은 초인종 {len(left)}", "1통 · 0",
            len(rows) == 1 and rows[0]["id"] == lid and not left)
    R.metrics["sources"] = dict(srcs)
    R.check(f"같은 기기 {n}통 깨움 출처", " · ".join(f"{k} {v}" for k, v in srcs.items()), "기록", True, hard=False)
    p = subprocess.run(emp.watch_argv() + ["--once"], env=emp.penv(), capture_output=True, text=True)
    rows, emp.off = read_new_rows(emp.lat, emp.off)
    R.check("재장전 뒤 같은 편지로 다시 깨지 않음(초인종+서버 한 통)", f"{len(rows)}통", "0", not rows)
    verify(R, led, env, "[같은 기기] ")
    s1, _ = lat_stats(led)
    R.check("[같은 기기] 생성→감시 종료 p50 / p95 / 최대", f"{ms(s1, 'median')} / {ms(s1, 'p95')} / {ms(s1, 'max')}", "기록", True, hard=False)
    emp.log.close()


SCEN = [("latency", "C3 지연 (생성→감시 종료)", c3_latency), ("reload", "C2 감시 재장전 반복", c2_reload),
        ("conv", "C1 80주소 대화 시뮬레이션", c1_conv), ("fallback", "C4 제품 폴백 경로 (board_watch --inbox-py · server/vault.py)", c4_fallback),
        ("device", "C5 같은 기기 · 초인종 · 토큰 파일", c5_device)]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--wp1", default=".", help="server/ 가 있는 체크아웃 (기본 현재 저장소)")
    ap.add_argument("--client-dir", default=os.path.join(bm.REPO, "client"))
    ap.add_argument("--port", type=int)
    ap.add_argument("--workdir")
    ap.add_argument("--out")
    ap.add_argument("--only")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--seed", type=int)
    ap.add_argument("--people", type=int, default=80)
    ap.add_argument("--letters", type=int, default=600, help="C1 대화 편지 수")
    ap.add_argument("--seeders", type=int, default=2)
    ap.add_argument("--seed-gap", type=float, default=0.15)
    ap.add_argument("--reply-p", type=float, default=0.35)
    ap.add_argument("--bcast-p", type=float, default=0.02)
    ap.add_argument("--offline-n", type=int, default=8)
    ap.add_argument("--offline-secs", type=float, default=8)
    ap.add_argument("--down-secs", type=float, default=2.0)
    ap.add_argument("--drain-secs", type=float, default=40)
    ap.add_argument("--conv-timeout", type=float, default=900)
    ap.add_argument("--reloads", type=int, default=1000)
    ap.add_argument("--device-n", type=int, default=20)
    ap.add_argument("--strict-known", action="store_true", help="알려진 결함(KD-*)도 불합격으로 친다")
    ap.add_argument("--lat-n", type=int, default=40)
    ap.add_argument("--lat-n-short", type=int, default=25)
    ap.add_argument("--long-p95-ms", type=float, default=1000)
    ap.add_argument("--long-p50-ms", type=float, default=300)
    ap.add_argument("--long-max-ms", type=float, default=2000)
    ap.add_argument("--watch-arg", action="append", default=[], help="board_watch 에 더 줄 인자(대화·재장전)")
    a = ap.parse_args()
    if a.out:
        a.out = os.path.abspath(a.out)      # 하위 프로세스(node 등)는 다른 cwd 에서 돈다
    a.watch_args = a.watch_arg
    if a.quick:
        for k, v in dict(people=20, letters=120, reloads=100, lat_n=10, lat_n_short=5, offline_n=4, drain_secs=25,
                         device_n=8).items():
            if getattr(a, k) == ap.get_default(k):
                setattr(a, k, v)
    if a.seed is not None:
        random.seed(a.seed)
    people = [f"proj:emp-{i:02d}" for i in range(a.people)]
    extra = ["proj:rl-recv", "proj:rl-send", "proj:lat-recv", "proj:lat-send", "proj:fb-recv", "proj:fb-send",
             "proj:dev-a", "proj:dev-b"]
    env = Env(a, people + extra)
    env.people = people
    env.everyone_base = set(people)
    env.everyone = set(people)
    out = a.out or os.path.join(bm.HERE, "results", "integ-" + datetime.datetime.now(bm.KST).strftime("%y%m%d-%H%M%S"))
    os.makedirs(out, exist_ok=True)
    t_start = datetime.datetime.now(bm.KST).isoformat(timespec="seconds")
    only = set(a.only.split(",")) if a.only else None
    results = []
    try:
        env.server.start()
        for key, title, fn in SCEN:
            if only and key not in only:
                continue
            R = rx.Result(key, title)
            print(f"▶ {title} …", flush=True)
            t0 = time.monotonic()
            env.everyone = set(people)
            try:
                if env.server.proc is None or env.server.proc.poll() is not None:
                    env.server.start()
                fn(env, R, a)
            except Exception:
                R.error = traceback.format_exc()
                print(R.error, file=sys.stderr)
            R.metrics["scenario_seconds"] = rx.f3(time.monotonic() - t0)
            print(f"  {'✅' if R.passed else '🔴'} {title} ({R.metrics['scenario_seconds']}s)"
                  + "".join(f"\n     {'✅' if c['pass'] else ('🔴' if c['hard'] else '⚠️')} {c['item']}: {c['value']}"
                            for c in R.checks) + "".join(f"\n     ↳ {n}" for n in R.notes), flush=True)
            results.append(R)
    finally:
        env.server.stop()
    # 보고: run_e2e 의 표 형식 재사용
    a.base_url = None
    hdr = [f"- 실제 클라이언트: `{os.path.relpath(env.client, bm.REPO)}` board_watch·board_send·board_inbox (직원마다 BOARD_MAIL_HOME 따로 = 다른 기기)",
           f"- 직원 {a.people}명 · 대화 {a.letters}통 · 재장전 {a.reloads}회 · 감시 추가 인자 `{' '.join(a.watch_args) or '(없음 — 기본 wait=25)'}`"]
    ctx = type("C", (), {"a": a, "base": env.base, "header": hdr})()
    ok, _ = rx.write_report(ctx, results, out, t_start)
    for f in ("server.log",):
        shutil.copy(os.path.join(env.dir, f), os.path.join(out, f))
    shutil.copytree(env.logs, os.path.join(out, "watch-logs"), dirs_exist_ok=True)
    print(f"\n결과: {os.path.relpath(out, bm.REPO)}/summary.md — {'🟢 합격' if ok else '🔴 불합격 있음'}"
          f"  (감시 로그 {os.path.relpath(out, bm.REPO)}/watch-logs/)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
