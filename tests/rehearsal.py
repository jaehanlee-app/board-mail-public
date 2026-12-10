#!/usr/bin/env python3
"""합성 볼트 전환 리허설 — 편지 500통·주소 80개로 P1→P3 을 처음부터 끝까지 (세션 H).

    python3 tests/rehearsal.py --report docs/REHEARSAL_REPORT.md --json rehearsal.json
    python3 tests/rehearsal.py --letters 120 --traffic 0.3        # 짧게

흐름 (docs/MIGRATION.md 그대로):
  P0  명단 80명(tools/provision.py sample)·볼트 500통 생성, 가져오기 계획(--dry-run)
  P1  2세션 토큰 → 열린 편지 가져오기 → 감시(첫 실행 회수) → 두 세션 사이 보내기(볼트 파일 + board_send)
      → 서버 재시작 → 내보내기(handoffs-board) → 대조
  P2  시범 10명 → 다리(볼트↔게시판: 가져오기 --state --ack closed / 내보내기) → 비시범자가 볼트에 쓴 편지로
      시범자가 깸 → 시범자·폰 편지가 볼트에 나타나 비시범자 inbox.py 에 보임 → 장애 훈련(서버 중지 중 보내기 실패
      → 볼트 파일 → 복구 뒤 가져오기 --ack all → 다시 깨우지 않음)
  P3  80명 전원 → 전체 가져오기 --ack closed → 전원 감시(첫 실행은 열린 편지만) → 트래픽 → 중간 재시작 → 내보내기
      → 최종 대조(원본 500통 바이트 그대로, 게시판 편지는 볼트에 정확히 한 번, --check 다름·없음 0)

감시·보내기: client/ (PR #1) 가 있으면 실제 board_watch.py --once · board_send.py 를 프로세스로 돌린다.
없으면 같은 규칙의 내장 감시(unread·알린 id 기억·내 편지 무시)로 대신하고 보고서에 적는다.
판정: 단계마다 「깨움 누락 0 · 중복 깨움 0 · 잘못 깨움 0」 + 단계별 점검.
종료 코드: 0 = 모든 점검 통과, 1 = 실패 있음.
"""
import argparse
import concurrent.futures as cf
import contextlib
import hashlib
import io
import json
import os
import pathlib
import random
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT))

from server import app  # noqa: E402
from server.store import Store, addr_to_url  # noqa: E402
from tests.roundtrip import gen_letters  # noqa: E402
import boardhttp  # noqa: E402
import measure  # noqa: E402
import provision  # noqa: E402
import vault_export  # noqa: E402
import vault_import  # noqa: E402
import vaultfmt  # noqa: E402

CLIENT = ROOT / "client"
P1 = ["proj:server-tools", "proj:client-tools"]
P2_MORE = ["role:coordinator", "role:lead", "role:resource-dev1", "role:r09", "proj:p29",
           "role:r46", "role:r44", "role:r11"]


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Server:
    """고정 포트 실서버 — 같은 포트로 재시작한다."""

    def __init__(self, db):
        self.db, self.port = db, free_port()
        self.base = "http://127.0.0.1:%d" % self.port
        self.srv = None
        self.restarts = 0

    def start(self):
        for _ in range(50):
            try:
                self.srv = app.make_server("127.0.0.1", self.port, self.db, quiet=True)
                break
            except OSError:
                time.sleep(0.1)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.srv.store.close()
        self.srv = None

    def restart(self):
        self.stop()
        self.start()
        self.restarts += 1


def quiet(fn, *a, **kw):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return fn(*a, **kw)


class Rehearsal:
    def __init__(self, work, n_letters=500, traffic=1.0, seed=261105, log=print):
        self.w = pathlib.Path(work)
        self.n_letters, self.traffic, self.seed = n_letters, traffic, seed
        self.log = log
        self.rnd = random.Random(seed)
        self.vault = self.w / "vault"
        self.box = self.vault / "_meta" / "handoffs"
        self.dist = self.w / "dist"
        self.db = str(self.w / "board.sqlite3")
        self.real = (CLIENT / "board_watch.py").is_file() and (CLIENT / "board_send.py").is_file()
        self.checks = []          # (단계, 이름, 통과, 자세히)
        self.missed = []          # (단계, 게시판, id) — 파도 직전 안 읽었는데 깨우지 않은 것
        self.phases = []          # 단계 요약 dict
        self.wakes = {}           # (board, id) → 횟수
        self.mini_state = {}      # 내장 감시 상태
        self.watching = []        # 감시 중인 주소
        self.tok = {}             # 주소 → 토큰
        self.sent = []            # 이번 리허설에서 게시판으로 보낸 편지 id
        self.import_state = str(self.w / "import-state.json")
        self.export_state = str(self.w / "export-state.json")

    # --- 준비 -----------------------------------------------------------------
    def check(self, phase, name, ok, detail=""):
        self.checks.append((phase, name, bool(ok), detail))
        self.log("   %s %s %s" % ("✅" if ok else "❌", name, detail))

    def p0(self):
        t0 = time.time()
        self.log("P0 명단·볼트 준비")
        roster = self.w / "roster.csv"
        roster.write_text(provision.sample_roster(80, self.seed), encoding="utf-8")
        self.rows = provision.read_roster(roster)
        self.addrs = [r["address"] for r in self.rows]
        self.dev = {r["address"]: r["device"] for r in self.rows}
        # 생성기의 주소 풀을 명단으로 바꿔 끼운다
        gen_letters.ADDRS = list(self.addrs)
        gen_letters.ROLES = [a.split(":", 1)[1] for a in self.addrs if a.startswith("role:")]
        gen_letters.PROJS = [a.split(":", 1)[1] for a in self.addrs if a.startswith("proj:")]
        made = gen_letters.generate(self.box, self.n_letters, self.seed)
        # 생성기가 안 만드는 꼴: archive/ 하위 폴더의 닫힌 방송, 접두어 없는 주소로 P3 직원에게 간 닫힌 편지
        later = [a for a in self.addrs if a not in P1 + P2_MORE]
        self.archived_closed = []
        arc = self.box / "archive" / "2610"
        arc.mkdir(parents=True, exist_ok=True)
        for i in range(10):
            to = "all" if i % 2 == 0 else later[i % len(later)].split(":", 1)[1]
            name = "261001_arch-%02d.md" % i
            (arc / name).write_text("---\ntype: notice\nfrom: %s\nto: %s\ncreated: 261001\nupdated: 261002\n"
                                    "status: done\nimpact: low\n---\n\n# 묵은 %s 편지 %d\n\n닫힌 편지.\n"
                                    % (self.rnd.choice(P1), to, to, i), encoding="utf-8")
            self.archived_closed.append(name[:-3])
        tools = self.vault / "_meta" / "tools"
        tools.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / "reference" / "inbox.py", tools / "inbox.py")
        self.inbox_py = tools / "inbox.py"
        self.originals = {p.relative_to(self.box).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                          for p in self.box.rglob("*.md")}
        items, skipped = vault_import.plan(self.box, recursive=True)
        opens = sum(1 for it in items if str(it["post"]["meta"].get("status")) == "open")
        self.check("P0", "명단 80명·주소 80개", len(set(self.addrs)) == 80, "%d명" % len(self.addrs))
        self.check("P0", "볼트 편지 생성", len(made) == self.n_letters, "%d통 (꼴 %d가지, 열린 편지 %d)"
                   % (len(made), len({k for _, k in made}), opens))
        self.check("P0", "가져오기 계획 — 자기검증 실패 0", all(it["selfcheck"] is not False for it in items),
                   "원문 보존 %d통" % sum(not it["info"]["canonical"] for it in items))
        self.srv = Server(self.db)
        self.srv.start()
        self.store = Store(self.db)
        self.store.init()
        self.phases.append({"phase": "P0", "seconds": round(time.time() - t0, 1), "letters_vault": len(made)})

    def provision(self, addrs, admin=False):
        rows = [r for r in self.rows if r["address"] in addrs]
        res, adm = provision.provision(self.store, rows, self.dist, self.srv.base, admin_label="phone" if admin else None)
        if adm:
            self.admin = adm
            self.api = boardhttp.Client(self.srv.base, adm, retries=1)
        for r in rows:
            u = addr_to_url(r["address"])
            f = self.dist / "staff" / u / ".config" / "board-mail" / "tokens" / u
            self.tok[r["address"]] = f.read_text().strip()
        return res

    def home(self, addr):
        return self.dist / "devices" / self.dev[addr] / ".config" / "board-mail"

    # --- 보내기 ---------------------------------------------------------------
    def write_letter(self, frm, to, subject, status="open", cc=()):
        stamp = time.strftime("%y%m%d")
        name = "%s_%s-to-%s_r%04d.md" % (stamp, frm.split(":")[1], to[0].split(":")[-1], self.rnd.randrange(10000))
        while (self.box / name).exists():
            name = name[:-3] + "x.md"
        fm = ["type: handoff", "domain: infra", "from: " + frm,
              "to: " + (to[0] if len(to) == 1 else "[" + ", ".join(to) + "]")]
        if cc:
            fm.append("cc: [" + ", ".join(cc) + "]")
        fm += ["created: " + stamp, "updated: " + stamp, "status: " + status, "needs_review: false",
               "impact: " + self.rnd.choice(["low", "medium", "high"])]
        text = "---\n%s\n---\n\n# %s\n\n%s\n" % ("\n".join(fm), subject, gen_letters.sentence(self.rnd))
        p = self.box / name
        p.write_text(text, encoding="utf-8")
        return p

    def board_send(self, path, frm):
        """볼트 파일 → 게시판 (실제 board_send.py 또는 같은 규칙). → (rc, id)."""
        if self.real:
            env = dict(os.environ, BOARD_MAIL_HOME=str(self.home(frm)), PYTHONIOENCODING="utf-8")
            for k in ("BOARD_URL", "BOARD_TOKEN", "BOARD_MAIL_TOKEN"):
                env.pop(k, None)
            r = subprocess.run([sys.executable, str(CLIENT / "board_send.py"), str(path), "--no-ring"],
                               env=env, capture_output=True, text=True, timeout=60)
            rc = r.returncode
        else:
            text = path.read_text(encoding="utf-8")
            if "\nid: " not in text.split("\n---", 2)[1]:
                lid = "%s_%s_%06d" % (time.strftime("%y%m%d-%H%M%S"), frm.replace(":", "__"), self.rnd.randrange(10 ** 6))
                text = text.replace("\n---\n", "\nid: %s\n---\n" % lid, 1)
                path.write_text(text, encoding="utf-8")
            post, _ = vaultfmt.build_post(text, path.name)
            post["meta"].pop(vaultfmt.HINT_KEY, None)
            try:
                boardhttp.Client(self.srv.base, self.tok[frm], retries=0).req("POST", "/v0/letters", post)
                rc = 0
            except (OSError, boardhttp.HttpError):
                rc = 1
        _, fm_body, _ = vaultfmt.split_letter(path.read_text(encoding="utf-8"))
        lid = vaultfmt.parse_fm(fm_body).get("id")
        if rc == 0:
            self.sent.append(lid)
        return rc, lid

    def phone_send(self, to, subject):
        st, r = self.api.req("POST", "/v0/letters", {"from": "user", "to": to, "subject": subject,
                                                     "body_md": "폰에서: " + gen_letters.sentence(self.rnd)})
        self.sent.append(r["id"])
        return r["id"]

    # --- 감시 -----------------------------------------------------------------
    def watch_once(self, addr):
        """감시 한 번(첫 실행이면 안 읽은 편지 회수). → 깨운 id 목록."""
        if self.real:
            log = self.w / "latency" / (addr_to_url(addr) + ".jsonl")
            log.parent.mkdir(exist_ok=True)
            before = log.read_text(encoding="utf-8").count("\n") if log.exists() else 0
            env = dict(os.environ, BOARD_MAIL_HOME=str(self.home(addr)), PYTHONIOENCODING="utf-8")
            for k in ("BOARD_URL", "BOARD_TOKEN", "BOARD_MAIL_TOKEN"):
                env.pop(k, None)
            r = subprocess.run([sys.executable, str(CLIENT / "board_watch.py"), addr, "--once", "--wake", "all",
                                "--latency-log", str(log), "--inbox-py", str(self.inbox_py)],
                               env=env, capture_output=True, text=True, timeout=120)
            if r.returncode not in (0,):
                raise RuntimeError("board_watch %s rc=%s %s" % (addr, r.returncode, r.stderr[-500:]))
            lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
            return [json.loads(x)["id"] for x in lines[before:]], [json.loads(x).get("latency_ms") for x in lines[before:]]
        st = self.mini_state.setdefault(addr, {"cursor": "0", "seen": set()})
        cli = boardhttp.Client(self.srv.base, self.tok[addr], retries=1)
        new = []
        cur = "0"
        while True:
            _, page = cli.req("GET", "/v0/boards/%s/letters?state=unread&since=%s&limit=500" % (addr_to_url(addr), cur))
            for lt in page["letters"]:
                if lt["id"] not in st["seen"] and lt["from"] != addr:
                    new.append(lt["id"])
            if not page["has_more"]:
                break
            cur = page["next_cursor"]
        st["seen"] |= set(new)
        return new, []

    def long_watch_start(self, addr):
        """상시 감시 하나(실제: board_watch.py 긴 폴링 / 내장: wait=25 긴 폴링 한 번)."""
        if self.real:
            log = self.w / "latency" / (addr_to_url(addr) + ".long.jsonl")
            log.parent.mkdir(exist_ok=True)
            env = dict(os.environ, BOARD_MAIL_HOME=str(self.home(addr)), PYTHONIOENCODING="utf-8")
            for k in ("BOARD_URL", "BOARD_TOKEN", "BOARD_MAIL_TOKEN"):
                env.pop(k, None)
            pr = subprocess.Popen([sys.executable, str(CLIENT / "board_watch.py"), addr, "--wait", "25",
                                   "--latency-log", str(log)], env=env, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True)
            return {"proc": pr, "log": log}
        cur = self.api.req("GET", "/v0/health")[1]["cursor"]
        box = {}
        cli = boardhttp.Client(self.srv.base, self.tok[addr], retries=0, timeout=40)

        def run():
            while "ids" not in box:
                _, page = cli.req("GET", "/v0/boards/%s/letters?state=unread&since=%s&wait=25" % (addr_to_url(addr), cur))
                got = [lt["id"] for lt in page["letters"] if lt["from"] != addr]
                if got:
                    box["ids"] = got
        th = threading.Thread(target=run, daemon=True)
        th.start()
        return {"thread": th, "box": box}

    def long_watch_poll(self, h):
        """아직 기다리는 중이면 None, 이미 깼으면 깨운 id 목록."""
        if "proc" in h:
            return None if h["proc"].poll() is None else self._long_ids(h)
        return h["box"].get("ids")

    def long_watch_finish(self, h, timeout):
        if "proc" in h:
            try:
                h["proc"].communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                h["proc"].kill()
                h["proc"].communicate()
                return []
            return self._long_ids(h)
        h["thread"].join(timeout)
        return h["box"].get("ids", [])

    @staticmethod
    def _long_ids(h):
        if not h["log"].exists():
            return []
        return [json.loads(x)["id"] for x in h["log"].read_text(encoding="utf-8").splitlines()]

    def wave(self, phase, probe=False, restart_between=False):
        """감시 중인 전원 한 번씩 → 깨운 편지 ack. 새 깨움이 없을 때까지(최대 4번). → (깨움 수, 지연 ms 목록)

        - 누락: 파도 직전 서버가 말하는 안 읽은 편지(게시판마다, 자기가 보낸 것 빼고)를 기준으로 잡아,
          파도가 끝났을 때 그중 깨우지 않은 것을 self.missed 에 넣는다(가져오기 ack 는 파도 전에 끝난다).
        - probe: 첫 판은 ack 하지 **않고** 한 번 더 돌려(restart_between 이면 그 사이 서버 재시작) 같은 편지로
          또 깨는지 본다 — 클라이언트의 「알린 id·커서 기억」 시험. 그 뒤 ack."""
        before = self.unread_snapshot(self.watching)
        woke = {a: set() for a in self.watching}
        total, lat = 0, []
        pending = []
        for k in range(5 if probe else 4):
            with cf.ThreadPoolExecutor(max_workers=16) as ex:
                res = dict(zip(self.watching, ex.map(self.watch_once, self.watching)))
            n = 0
            for addr, (ids, ms) in res.items():
                lat += [m for m in ms if m is not None]
                for lid in ids:
                    self.wakes[(addr, lid)] = self.wakes.get((addr, lid), 0) + 1
                    woke[addr].add(lid)
                    pending.append((addr, lid))
                    n += 1
            total += n
            if probe and k == 0:
                if restart_between:
                    self.srv.restart()
                continue                      # ack 하지 않고 한 번 더 — 다시 깨면 중복
            for addr, lid in pending:
                boardhttp.Client(self.srv.base, self.tok[addr], retries=1).req(
                    "POST", "/v0/letters/%s/ack" % lid.replace(":", "%3A"), {})
            pending = []
            if not n and not (probe and k == 1):
                break
        for addr, ids in before.items():
            for lid in ids - woke[addr]:
                self.missed.append((phase, addr, lid))
        self.last_before, self.last_woke = before, woke
        return total, lat

    def unread_snapshot(self, addrs):
        out = {}
        for a in addrs:
            out[a] = {lt["id"] for lt, _ in self.api.paged("/v0/boards/%s/letters?state=unread" % addr_to_url(a), "0")
                      if lt["from"] != a}
        return out

    def unread_left(self, addrs):
        """감시 중인 게시판에 남은 안 읽은 편지(내가 보낸 것 제외)."""
        return {a: sorted(ids) for a, ids in self.unread_snapshot(addrs).items() if ids}

    def wrong_wakes(self):
        """받는 게시판이 아닌데 깨운 것."""
        bad = []
        boards = [b["address"] for b in self.api.req("GET", "/v0/boards")[1]["boards"]]
        cache = {}
        for (addr, lid) in self.wakes:
            if lid not in cache:
                cache[lid] = self.api.req("GET", "/v0/letters/" + lid.replace(":", "%3A"))[1]
            if addr not in measure.recipients_of(cache[lid], boards):
                bad.append((addr, lid))
        return bad

    def judge(self, phase, t_start, extra=None):
        dups = sorted(k for k, v in self.wakes.items() if v > 1)
        left = self.unread_left(self.watching)
        missed = [m for m in self.missed if m[0] == phase]
        wrong = self.wrong_wakes()
        letters = [lt for lt, _ in self.api.paged("/v0/letters", "0")]
        boards = [b["address"] for b in self.api.req("GET", "/v0/boards")[1]["boards"]]
        sent = set(self.sent)
        m = measure.measure([lt for lt in letters if lt["id"] in sent], boards, since=measure.parse_time(t_start),
                            only=set(self.watching), late=3600)
        self.check(phase, "깨움 누락 0 (파도 직전 안 읽은 편지를 모두 깨움 + 끝나고 남은 것 0)", not left and not missed,
                   "" if not (left or missed) else "못 깨움 %d · 남음 %d" % (len(missed), sum(map(len, left.values()))))
        self.check(phase, "중복 깨움 0", not dups, "" if not dups else str(dups[:3]))
        self.check(phase, "잘못 깨움 0 (받는 게시판만)", not wrong, "" if not wrong else str(wrong[:3]))
        self.check(phase, "의심 중복(내용 같고 id 다름) 0", not m["suspected_duplicates"], "")
        row = {"phase": phase, "boards": len(boards), "watching": len(self.watching), "letters_board": len(letters),
               "wakes_total": sum(self.wakes.values()), "dup_wakes": len(dups),
               "missed": len(missed) + sum(map(len, left.values())),
               "wrong_wakes": len(wrong), "ack_latency": m["latency"]}
        row.update(extra or {})
        return row

    # --- 단계 -----------------------------------------------------------------
    def p1(self):
        t0, ts = time.time(), self.now()
        self.log("P1 2세션 + 폰")
        self.provision(P1, admin=True)
        rep = self.w / "p1-import.json"
        rc = quiet(vault_import.main, [str(self.box), "--recursive", "--status", "open", "--server", self.srv.base,
                                       "--token", self.admin, "--report", str(rep)])
        c = json.loads(rep.read_text())["counts"]
        self.check("P1", "열린 편지 가져오기 오류 0", rc == 0 and c["error"] == 0, "새로 %d" % c["new"])
        self.watching = list(P1)
        first, lat = self.wave("P1")
        exp = sum(len(v) for v in self.last_before.values())
        self.check("P1", "첫 감시가 두 세션 앞 안 읽은(열린) 편지를 정확히 회수",
                   exp > 0 and all(self.last_woke[a] == self.last_before[a] for a in P1), "기대 %d · 깨움 %d" % (exp, first))
        n = max(4, int(20 * self.traffic))
        fails = 0
        for i in range(n):
            a, b = (P1[0], P1[1]) if i % 2 == 0 else (P1[1], P1[0])
            p = self.write_letter(a, [b], "P1 %d번 편지" % i)
            fails += self.board_send(p, a)[0] != 0
            if i == n // 2:
                self.srv.restart()                       # 재시작 훈련 — 보내기 사이에
        for i in range(max(2, int(5 * self.traffic))):
            self.phone_send([P1[i % 2]], "폰 → %s" % P1[i % 2])
        self.check("P1", "보내기 실패 0 (재시작 끼움)", fails == 0, "%d통 · 재시작 1회" % n)
        w2, lat2 = self.wave("P1", probe=True)          # ack 전에 한 번 더 돌려 다시 깨는지
        out = self.w / "handoffs-board"
        rc = quiet(vault_export.main, [str(out), "--server", self.srv.base, "--token", self.admin,
                                       "--state", self.export_state + ".p1"])
        files = {q.relative_to(out).as_posix(): q for q in out.rglob("*.md")}
        n_board = len([1 for _ in self.api.paged("/v0/letters", "0")])
        same = [rel for rel in files if rel in self.originals]
        diff = [rel for rel in same if hashlib.sha256(files[rel].read_bytes()).hexdigest() != self.originals[rel]]
        self.check("P1", "사본 = 게시판 편지 수, 가져온 편지는 볼트 원본과 바이트 같음", rc == 0 and len(files) == n_board and not diff,
                   "파일 %d · 게시판 %d · 원본과 비교 %d · 다름 %d" % (len(files), n_board, len(same), len(diff)))
        row = self.judge("P1", ts, {"seconds": round(time.time() - t0, 1), "restarts": 1, "sent": n,
                                    "wake_latency_ms": self.lat(lat + lat2)})
        self.phases.append(row)

    def bridge(self):
        r1 = quiet(vault_import.main, [str(self.box), "--recursive", "--state", self.import_state, "--ack", "closed",
                                       "--server", self.srv.base, "--token", self.admin])
        r2 = quiet(vault_export.main, [str(self.box), "--state", self.export_state, "--server", self.srv.base,
                                       "--token", self.admin])
        return r1, r2

    def p2(self):
        t0, ts = time.time(), self.now()
        self.log("P2 시범 10명 + 다리")
        pilots = P1 + P2_MORE
        self.provision(P2_MORE)
        r1, r2 = self.bridge()                       # 다리 첫 실행: 볼트 전체가 게시판으로(닫힌 것은 읽음)
        self.check("P2", "다리 첫 실행(가져오기 --ack closed·내보내기)", r1 == 0 and r2 == 0, "")
        self.watching = list(pilots)
        self.wave("P2")
        non = [a for a in self.addrs if a not in pilots]
        n = max(4, int(30 * self.traffic))
        # 비시범자가 볼트에 쓴 편지 → 다리 → 시범자가 깸
        vault_ids = []
        for i in range(n):
            p = self.write_letter(self.rnd.choice(non), [self.rnd.choice(pilots)], "비시범 → 시범 %d" % i)
            vault_ids.append(p.stem)
        self.bridge()
        w, lat = self.wave("P2", probe=True)
        woke = {lid for (_, lid) in self.wakes}
        self.check("P2", "비시범자 볼트 편지로 시범자가 깸", all(v in woke for v in vault_ids), "%d통 중 %d"
                   % (len(vault_ids), sum(v in woke for v in vault_ids)))
        # 시범자 → 비시범자(볼트 파일 + board_send), 폰 → 비시범자
        sent_files, phone_ids = [], []
        for i in range(n):
            a = self.rnd.choice(pilots)
            p = self.write_letter(a, [self.rnd.choice(non)], "시범 → 비시범 %d" % i)
            rc, lid = self.board_send(p, a)
            sent_files.append((p, lid))
        target = non[0]
        for i in range(max(2, int(5 * self.traffic))):
            phone_ids.append(self.phone_send([target], "폰 → 비시범 %d" % i))
        self.bridge()
        idx = vault_export.index_ids(self.box)
        ok_once = all(idx.get(lid) == p.relative_to(self.box).as_posix() for p, lid in sent_files)
        self.check("P2", "시범자 편지는 볼트에 원본 하나만(사본 안 생김)", ok_once, "%d통" % len(sent_files))
        out = subprocess.run([sys.executable, str(self.inbox_py), target], capture_output=True, text=True).stdout
        seen = [pid for pid in phone_ids if pid.replace(":", "__") + ".md" in out]
        self.check("P2", "폰 편지가 볼트에 나타나 비시범자 inbox.py 에 보임", len(seen) == len(phone_ids),
                   "%s: %d/%d" % (target, len(seen), len(phone_ids)))
        # 장애 훈련
        self.srv.stop()
        a, b = pilots[2], pilots[3]
        p = self.write_letter(a, [b], "장애 중 볼트로 보낸 편지")
        rc, lid = self.board_send(p, a)
        self.check("P2", "장애 중 보내기는 실패를 알리고 볼트 파일이 남음", rc != 0 and p.exists() and lid, "rc=%s" % rc)
        self.srv.start()
        self.srv.restarts += 1
        # 받는 쪽은 상시 감시(긴 폴링)로 기다리는 중 — 복구 가져오기가 그 감시를 깨우면 안 된다(⊕ ack_for)
        lw = self.long_watch_start(b)
        time.sleep(1.5)
        rep = self.w / "p2-recover.json"
        quiet(vault_import.main, [str(self.box), "--recursive", "--state", self.import_state, "--ack", "all",
                                  "--server", self.srv.base, "--token", self.admin, "--report", str(rep)])
        res = {r["id"]: r for r in json.loads(rep.read_text())["results"]}
        got = res.get(lid, {})
        time.sleep(2.0)
        early = self.long_watch_poll(lw)
        trigger = self.phone_send([b], "복구 뒤 첫 새 편지")
        ids = self.long_watch_finish(lw, 20)
        for x in ids:
            self.wakes[(b, x)] = self.wakes.get((b, x), 0) + 1
            boardhttp.Client(self.srv.base, self.tok[b], retries=1).req("POST", "/v0/letters/%s/ack" % x.replace(":", "%3A"), {})
        self.check("P2", "복구 가져오기가 장애 편지를 읽음으로 싣고, 긴 폴링 중인 감시를 깨우지 않음",
                   got.get("result") == "new" and b in got.get("acked", []) and early is None and ids == [trigger],
                   "결과 %s · 읽음 %s · 가져오기 중 깸 %s · 다음 새 편지로 깸 %s" % (got.get("result"), got.get("acked"),
                                                                   early, ids == [trigger]))
        row = self.judge("P2", ts, {"seconds": round(time.time() - t0, 1), "restarts": 1, "sent": 2 * n,
                                    "wake_latency_ms": self.lat(lat)})
        self.phases.append(row)

    def p3(self):
        t0, ts = time.time(), self.now()
        self.log("P3 80명 전환")
        rest = [a for a in self.addrs if a not in self.tok]
        self.provision(rest)
        rep = self.w / "p3-import.json"
        rc = quiet(vault_import.main, [str(self.box), "--recursive", "--ack", "closed", "--server", self.srv.base,
                                       "--token", self.admin, "--report", str(rep)])
        c = json.loads(rep.read_text())["counts"]
        self.check("P3", "전체 가져오기 오류 0 (이미 든 것은 중복)", rc == 0 and c["error"] == 0,
                   "새로 %d · 중복 %d" % (c["new"], c["duplicate"]))
        self.watching = list(self.addrs)
        before = set(self.wakes)
        first, lat0 = self.wave("P3")
        closed = []
        for (addr, lid) in set(self.wakes) - before:
            lt = self.api.req("GET", "/v0/letters/" + lid.replace(":", "%3A"))[1]
            if vaultfmt.HINT_KEY in (lt.get("meta") or {}) and str(lt["meta"].get("status", "open")) != "open":
                closed.append((addr, lid))
        self.check("P3", "전원 첫 감시 — 닫힌 볼트 편지로는 안 깸(열린 편지·안 읽은 것만 회수)", not closed,
                   "깨움 %d · 닫힌 편지로 깸 %d" % (first, len(closed)))
        n = max(10, int(150 * self.traffic))
        fails = 0
        for i in range(n):
            a = self.rnd.choice(self.addrs)
            kind = self.rnd.random()
            if kind < 0.05:
                to, cc = ["all"], []
            elif kind < 0.25:
                to, cc = self.rnd.sample([x for x in self.addrs if x != a], 2), []
            else:
                to = [self.rnd.choice([x for x in self.addrs if x != a])]
                cc = [x for x in self.rnd.sample(self.addrs, self.rnd.randint(0, 2)) if x not in to and x != a]
            p = self.write_letter(a, to, "P3 %d번" % i, cc=cc)
            fails += self.board_send(p, a)[0] != 0
            if i == n // 2:
                self.srv.restart()
            if i % 50 == 49:
                self.wave("P3")
        for i in range(max(2, int(10 * self.traffic))):
            self.phone_send([self.rnd.choice(self.addrs)], "폰 → 직원 %d" % i)
        self.check("P3", "보내기 실패 0 (중간 재시작)", fails == 0, "%d통" % n)
        w, lat = self.wave("P3", probe=True, restart_between=True)   # ack 전 재시작을 끼워 다시 깨는지
        bad = [k for k in self.wakes if k[1] in self.archived_closed]
        self.check("P3", "archive/ 의 닫힌 방송·접두어 없는 주소 편지로 안 깸", not bad,
                   "%d통 중 깸 %d" % (len(self.archived_closed), len(bad)))
        r1, r2 = self.bridge()
        rc = quiet(vault_export.main, [str(self.box), "--check", "--server", self.srv.base, "--token", self.admin,
                                       "--report", str(self.w / "p3-check.json")])
        cc_ = json.loads((self.w / "p3-check.json").read_text())["counts"]
        self.check("P3", "최종 대조 --check (다름·없음·오류 0)", rc == 0,
                   "같음 %(same)d · 다른 이름으로 있음 %(in_vault)d · 다름 %(different)d · 없음 %(missing)d" % cc_)
        changed = [k for k, h in self.originals.items()
                   if hashlib.sha256((self.box / k).read_bytes()).hexdigest() != h]
        self.check("P3", "원본 볼트 편지 %d통 바이트 그대로" % len(self.originals), not changed, str(changed[:3]))
        idx = {}
        for pth in self.box.rglob("*.md"):
            try:
                _, fb, _ = vaultfmt.split_letter(pth.read_text(encoding="utf-8"))
            except vaultfmt.NotALetter:
                continue
            lid = vaultfmt.parse_fm(fb).get("id") or vaultfmt.derive_id(pth.relative_to(self.box).as_posix())
            idx.setdefault(lid, []).append(pth.name)
        twice = {k: v for k, v in idx.items() if len(v) > 1}
        missing = [x for x in self.sent if x not in idx]
        self.check("P3", "게시판 편지는 볼트에 정확히 한 번", not twice and not missing,
                   "보낸 %d통 · 두 번 %d · 없음 %d" % (len(self.sent), len(twice), len(missing)))
        row = self.judge("P3", ts, {"seconds": round(time.time() - t0, 1), "restarts": 1, "sent": n,
                                    "wake_latency_ms": self.lat(lat0 + lat)})
        self.phases.append(row)

    # --- 도우미·보고서 ---------------------------------------------------------
    @staticmethod
    def now():
        return time.strftime("%Y-%m-%dT%H:%M:%S")

    @staticmethod
    def lat(xs):
        return {"n": len(xs), "median": statistics.median(xs), "max": max(xs)} if xs else {"n": 0}

    def run(self):
        try:
            self.p0()
            self.p1()
            self.p2()
            self.p3()
        finally:
            if getattr(self, "srv", None) and self.srv.srv:
                self.srv.stop()
        return all(ok for _, _, ok, _ in self.checks)

    def report_md(self, elapsed):
        ok_all = all(ok for _, _, ok, _ in self.checks)
        L = []
        L.append("# 전환 리허설 보고서 (합성)\n")
        L.append("`python3 tests/rehearsal.py --letters %d --traffic %g --seed %d` · 실행 %s · 걸린 시간 %.0f초\n"
                 % (self.n_letters, self.traffic, self.seed, time.strftime("%Y-%m-%d %H:%M"), elapsed))
        L.append("**판정: %s** — 점검 %d개 중 통과 %d.\n" % ("통과 ✅" if ok_all else "실패 ❌", len(self.checks),
                                                       sum(ok for _, _, ok, _ in self.checks)))
        L.append("- 감시·보내기: %s" % ("**실제 클라이언트** `client/board_watch.py --once`·`client/board_send.py` (PR #1) 를 프로세스로"
                                     if self.real else "**내장 감시**(client/ 없음 — unread·알린 id 기억·내 편지 무시, 같은 규칙)"))
        L.append("- 서버: `server/app.py` 실서버(고정 포트, 단계마다 재시작), 명단 `provision.py sample` 80명, 볼트 `gen_letters` %d통" % self.n_letters)
        L.append("- 기기 흉내: 직원마다 `provision.py` 가 만든 `devices/<기기>/.config/board-mail` 를 `BOARD_MAIL_HOME` 으로\n")
        L.append("## 단계 요약\n")
        L.append("| 단계 | 게시판 | 감시 | 게시판 편지(누적) | 보낸 편지 | 깨움(누적) | 중복 깨움 | 누락 | 잘못 깨움 | ack 지연 중앙/최대(초) | 깨움 지연 중앙/최대(ms) | 재시작 | 걸린 초 |")
        L.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
        for r in self.phases:
            if r["phase"] == "P0":
                L.append("| P0 | – | – | – | – | – | – | – | – | – | – | – | %s |" % r["seconds"])
                continue
            al, wl = r["ack_latency"], r.get("wake_latency_ms", {})
            L.append("| %s | %d | %d | %d | %d | %d | %d | %d | %d | %s / %s | %s / %s | %d | %s |" % (
                r["phase"], r["boards"], r["watching"], r["letters_board"], r["sent"], r["wakes_total"], r["dup_wakes"],
                r["missed"], r["wrong_wakes"], al.get("median_s", "–"), al.get("max_s", "–"),
                wl.get("median", "–"), wl.get("max", "–"), r["restarts"], r["seconds"]))
        L.append("\n- ack 지연 = 편지 `created_at` → 수신 게시판 `acked_at`(서버 시계). 리허설은 감시를 「파도」로 돌리고 깨운 즉시 ack 하므로 "
                 "실제 운영의 「처리 뒤 ack」보다 짧고, 파도 사이 보내기 시간만큼 길다 — **절대값이 아니라 0 누락·0 중복 판정용**.")
        L.append("- 깨움 지연 = 클라이언트 지연 기록(`created_at` → 깨움). 실제 클라이언트일 때만.\n")
        L.append("## 점검\n")
        L.append("| 단계 | 점검 | 결과 | 자세히 |")
        L.append("|---|---|---|---|")
        for ph, name, ok, det in self.checks:
            L.append("| %s | %s | %s | %s |" % (ph, name, "✅" if ok else "❌", det.replace("|", "/")))
        L.append("\n## 읽는 법·한계\n")
        L.append("- 「깨움 누락 0」= 파도(감시 전원 한 번씩) **직전에 서버가 말하는 안 읽은 편지**(게시판마다, 자기가 보낸 것 빼고)를 모두 깨웠고, 파도가 끝난 뒤 남은 안 읽은 편지가 0. 가져오기가 대신 찍은 읽음(`--ack`)은 파도 전에 끝나므로 기준에서 빠진다.")
        L.append("- 「중복 깨움 0」= 단계마다 한 번, 깨운 편지를 **ack 하지 않은 채** 감시를 한 번 더 돌려도(P3 은 그 사이 서버 재시작) 같은 (게시판, 편지)로 다시 깨지 않음 — 클라이언트의 「알린 id·커서 기억」 시험. (상태 파일을 지우면 이 점검이 실패하는 것을 확인했다.)")
        L.append("- P2 복구 점검은 받는 쪽 감시를 **긴 폴링 상시 감시**로 걸어 둔 채 복구 가져오기(`--ack all`)를 돌린다 — 저장과 읽음이 한 트랜잭션(⊕ `ack_for`)이 아니면 실패한다(빼고 돌려 실패를 확인했다).")
        L.append("- ack 지연은 리허설이 보낸 편지만으로 잰다(가져온 편지의 대리 ack 는 뺀다). 감시를 파도로 돌리므로 절대값이 아니라 0 누락·0 중복 판정용.")
        L.append("- 한 볼트 폴더를 모두가 같이 쓴다(iCloud 지연 없음). 기기 간 지연·iCloud 동기화·실제 launchd·Tailscale 은 이 리허설 밖이다(MIGRATION P1·P2 점검표). 볼트에서 파일을 옮기는 경우는 `tests/roundtrip` 이 본다.")
        L.append("- 상시 감시의 긴 폴링 깨움 지연은 PR #1·#3 의 부하 시험(`client/load_probe.py`, `server/LOADTEST.md`)이 잰다.")
        return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="합성 볼트 P1→P3 전환 리허설")
    ap.add_argument("--letters", type=int, default=500)
    ap.add_argument("--traffic", type=float, default=1.0, help="단계별 보내기 양 배수 (기본 1 = P1 20·P2 60·P3 150통)")
    ap.add_argument("--seed", type=int, default=261105)
    ap.add_argument("--work", help="작업 폴더(기본 임시, 끝나면 지움)")
    ap.add_argument("--report", help="보고서 마크다운 경로")
    ap.add_argument("--json", help="결과 JSON 경로")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)
    t0 = time.time()
    tmp = None
    work = a.work
    if work:
        pathlib.Path(work).mkdir(parents=True, exist_ok=True)
    if not work:
        tmp = tempfile.TemporaryDirectory(prefix="bm-rehearsal-")
        work = tmp.name
    rh = Rehearsal(work, a.letters, a.traffic, a.seed, log=(lambda *x: None) if a.quiet else print)
    try:
        ok = rh.run()
    finally:
        md = rh.report_md(time.time() - t0)
        if a.report:
            pathlib.Path(a.report).write_text(md, encoding="utf-8")
        if a.json:
            pathlib.Path(a.json).write_text(json.dumps({"phases": rh.phases, "checks": rh.checks, "real_client": rh.real},
                                                       ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        if tmp:
            tmp.cleanup()
    if not a.quiet:
        print("\n%s — %.0f초" % ("✅ 리허설 통과" if ok else "❌ 리허설 실패", time.time() - t0))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
