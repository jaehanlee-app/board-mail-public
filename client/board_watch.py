#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""게시판 감시 — 내 앞으로 **새** 편지가 오면 요약을 찍고 **끝난다** (WP2, 세션 B).

왜 끝나나: Claude Code 백그라운드 명령(run_in_background)이 끝나면 세션이 깬다.
    판정(폴링)은 셸 안에서 하므로 토큰이 들지 않는다. 깨운 뒤에는 **재장전**(다시 실행)해야 한다.

폴링: 기본은 긴 폴링(`wait=25`, API.md v0 상세 ⊕) — 서버가 새 편지가 생길 때까지 붙잡고 있다가
    바로 답한다. 지연은 짧고 요청은 80명 × 1회/25초 ≈ 3.2회/초. `--wait 0` 이면 `--interval` 초 간격
    짧은 폴링(80명 × 5초 = 16회/초). 서버가 wait 를 무시하고 바로 빈 답을 주면 interval 만큼 쉰다.

중복 깨움 방지: 알린 편지 id 와 next_cursor 를 상태 파일에 **깨우기 전에** 저장한다
    (<설정폴더>/state/<주소__>.json). 재장전해도 이미 알린 편지로는 다시 깨지 않는다.
    같은 주소 감시를 두 개 띄우면 둘째는 잠금(<상태>.lock)을 못 잡고 바로 끝난다(코드 3).
    처음 실행(상태 없음)이면 서버에 남은 안 읽은 편지로 바로 깬다 — 세션이 꺼져 있던 동안 온 편지 회수.
    --baseline 을 주면 지금 있는 편지는 기준으로 삼고 새로 오는 것만 본다.

같은 기기 초인종: 감시 중에는 <설정폴더>/bell/<주소__>/ 가 있다. board_send.py 가 같은 기기 수신자에게
    `확인하라 — <id>.md` 를 거기 넣으면 감시는 서버를 바로 확인하고, 서버에 없으면(폴백) 그 문구로 깬다.
    깨움 출력에도 편지마다 `확인하라 — <id>.md` 줄을 넣는다(현행 초인종을 아는 세션이 그대로 알아듣게).

지연 계측: 깨울 때 편지마다 (감시 종료 시각 − 서버 created_at) ms 를 <설정폴더>/latency.jsonl 에 한 줄씩
    남기고 요약에도 찍는다. 기기 간에는 두 기기 시계 차이가 섞인다(서버 시계 기준 정밀 측정은 ack).

폴백: 서버에 --fail-limit 번 연속 못 닿으면 현행 `inbox_watch.py` 방식으로 바꾼다 —
    `inbox.py <주소> --direct` 결과를 기준으로 잡고, 거기 없던 볼트 편지가 생기면 깬다.
    폴백 중에도 서버를 계속 두드리고, 살아나면 게시판 감시로 돌아간다(이때는 깨지 않는다).
    inbox.py 위치: --inbox-py  >  $BOARD_INBOX_PY  >  (없으면 폴백 불가 — 서버 재시도만)

쓰는 법 (run_in_background):
    python3 client/board_watch.py role:coordinator                    # 긴 폴링
    python3 client/board_watch.py role:coordinator --wait 0 --interval 5
    python3 client/board_watch.py role:coordinator --once             # 시험: 한 번만 보고 끝
    python3 client/board_watch.py role:coordinator --inbox-py ~/vault/_meta/tools/inbox.py
    python3 client/board_watch.py role:coordinator --wake all         # cc·방송·low 도 깨움
    python3 client/board_watch.py role:coordinator --stream           # 상시 (Monitor 용)

깨우기 필터 (--wake): 기본 `direct` — to 가 내 주소(직접)이거나 impact high 인 편지만 깨운다.
    cc·방송·low 는 깨우지 않고 상태 파일 `held` 에 쌓아 두었다가 다음에 깰 때 목록으로 함께 보여 준다
    (서버에서는 안 읽음 그대로). `--wake all` 이면 예전처럼 전부 깨운다. 묶어 기다리기(디바운스)는 없다.

상시 감시 (--stream): 깨워도 끝나지 않는다. 프로세스는 계속 살아 있고 깨울 편지마다 stdout 에 한 블록(한 줄 이상)
    찍는다 — Claude Code **Monitor 도구**가 stdout 줄마다 세션을 깨운다. 재장전이 없다. 프로세스가 죽으면
    Monitor 가 종료 알림을 주므로 조용히 끊기지 않는다. 단 Monitor 는 timeout_ms(최대 30분)에 끝나므로 만료 알림 때 다시 건다.
    run_in_background 로 건 `--stream` 은 깨우지 못한다(끝나야 깨운다) — 그 경우는 --stream 없이.
        Monitor(command="python3 client/board_watch.py role:coordinator --stream", timeout_ms=1800000)

종료 코드: 0=새 편지(깨움) 또는 --once 끝  2=설정 오류(토큰 없음·인증 거절)  3=이미 감시 중  130=중단
"""
import argparse
import datetime
import os
import re
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import board_common as bc  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SEEN_MAX = 1000                      # 상태 파일에 남길 알린 id 수
HELD_MAX = 200                       # 깨우지 않고 쌓아 둘 알림 수(넘으면 오래된 것부터 버린다 — 서버에는 그대로 있다)
PRINT_LOCK = threading.Lock()        # 여러 주소 감시에서 깨움 블록이 섞이지 않게
SHOW_MAX = 20                        # 깨움 요약에 찍을 최대 통수
NAME = re.compile(r"(\S+\.md)\s*$")  # inbox.py 출력 끝의 파일명 (inbox_watch.py 와 같은 규칙)
TICK = 0.1                           # 초인종 확인 간격(초)
WAIT_DEFAULT = 25                    # 긴 폴링 기본(서버 최대 30)


def log(msg):
    """진행 기록은 stderr — stdout 은 깨움 요약 전용."""
    print(msg, file=sys.stderr, flush=True)


def q(path):
    """명령줄에 붙여 넣을 수 있게 따옴표 — iCloud 볼트 경로(`Mobile Documents`)에 빈칸이 있다."""
    path = str(path)
    if os.name == "nt":
        return f'"{path}"' if (" " in path or not path) else path
    import shlex
    return shlex.quote(path)


def rearm_hint(a):
    extra = ""
    if a.wait_cli != a.wait_default:
        extra += f" --wait {a.wait_cli:g}"
    if a.interval != 5:
        extra += f" --interval {a.interval:g}"
    if a.inbox_py:
        extra += f" --inbox-py {q(a.inbox_py)}"
    if a.state:
        extra += f" --state {q(a.state)}"
    if getattr(a, "wake", "direct") != "direct":
        extra += f" --wake {a.wake}"
    py = "python" if os.name == "nt" else "python3"
    return (f"↻ 처리 뒤 재장전하라 (run_in_background):\n"
            f"    {py} {q(os.path.abspath(__file__))} {' '.join(q(x) for x in getattr(a, 'addrs', [a.addr]))}{extra}")


def stem(name):
    return name[:-3] if name.endswith(".md") else name


def key(x):
    """편지 id·초인종 파일명을 같은 꼴로 — 파일명은 `:` 가 `__` 다."""
    return stem(str(x)).replace(":", "__")


# ── 잠금 (같은 주소 감시 하나만) ──────────────────────────────────────────────
class Lock:
    """OS 파일 잠금 — 프로세스가 죽으면 OS 가 푼다(낡은 pid 파일 문제 없음)."""

    def __init__(self, path):
        self.path = path
        self.fh = None

    def acquire(self):
        """잡으면 None, 남이 잡고 있으면 그 pid 문자열."""
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        self.fh = open(self.path, "a+")
        try:
            if os.name == "nt":
                import msvcrt
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            try:
                self.fh.seek(0)
                other = self.fh.read().strip()      # Windows 는 잠긴 바이트를 못 읽는다
            except OSError:
                other = ""
            self.fh.close()
            self.fh = None
            return other or "?"
        self.fh.seek(0)
        self.fh.truncate()
        self.fh.write(str(os.getpid()))
        self.fh.flush()
        return None

    def release(self):
        if self.fh:
            self.fh.close()
            self.fh = None


# ── 게시판 ──────────────────────────────────────────────────────────────────
class Watch:
    def __init__(self, a, client):
        self.a = a
        self.c = client
        self.path = a.state or bc.state_path(a.addr)
        st = bc.load_json(self.path, None)
        if st is None and os.path.exists(self.path):
            log(f"⚠️ 상태 파일을 읽을 수 없다(깨짐) — 첫 실행처럼 남은 안 읽은 편지로 깬다: {self.path}")
        elif st is not None and not isinstance(st, dict):
            log(f"⚠️ 상태 파일 꼴이 틀렸다 — 버리고 첫 실행처럼: {self.path}")
            st = None
        self.fresh = st is None
        st = st or {}
        cur = st.get("cursor")
        # 꼴이 틀린 값은 버린다(통합 F 2라운드 — "abc" 커서로 400 을 끝없이 받거나 null 로 죽던 것)
        self.cursor = str(cur) if isinstance(cur, (str, int)) and str(cur).isdigit() else None
        seen = st.get("seen")
        self.seen = [str(x) for x in seen] if isinstance(seen, list) else []
        pend = st.get("pending")
        self.pending = [str(x) for x in pend] if isinstance(pend, list) else []   # 저장했지만 깨움 출력을 못 끝낸 것
        held = st.get("held")
        self.held = [h for h in held if isinstance(h, dict) and h.get("id")] if isinstance(held, list) else []

    def save(self):
        bc.save_json(self.path, {
            "addr": self.a.addr,
            "cursor": self.cursor,
            "seen": self.seen[-SEEN_MAX:],
            "pending": self.pending,
            "held": self.held[-HELD_MAX:],
            "updated": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        })
        self.fresh = False

    def check_cursor(self):
        """서버 커서가 내 커서보다 뒤면(백업 복원·DB 교체) 커서를 버린다 — 안 그러면 새 편지를 영영 못 본다.
        중복은 알린 id 목록이 막는다. 서버에 못 닿으면 조용히 넘어간다."""
        if self.cursor in (None, "", "0"):
            return
        try:
            h = self.c.health()
            srv = int(h.get("cursor"))
            mine = int(self.cursor)
        except (bc.Unreachable, bc.ApiError, TypeError, ValueError, AttributeError):
            return
        if srv < mine:
            log(f"⚠️ 서버 커서 {srv} < 내 커서 {mine} — 서버가 복원된 듯. 커서를 버리고 처음부터 본다(중복은 id 로 막음)")
            self.cursor = None
            self.save()

    def is_mine(self, l):
        """내가 보낸 편지는 나를 to·cc 로 넣었을 때만 (inbox.py 규칙과 같다)."""
        if l.get("from") != self.a.addr or self.a.include_own:
            return True
        return self.a.addr in bc.as_list(l.get("to")) + bc.as_list(l.get("cc"))

    def poll(self, wait=None):
        """서버 한 번 → (새 편지 목록, next_cursor). Unreachable/ApiError 는 위로."""
        letters, nxt = self.c.all_letters(self.a.addr, since=self.cursor, state="unread", wait=wait)
        seen = set(self.seen)
        new, ids = [], set()
        for l in letters:
            lid = l.get("id")
            if not lid or lid in seen or lid in ids or not self.is_mine(l):
                continue
            ids.add(lid)
            new.append(l)
        return new, nxt

    def mark(self, ids, nxt=None, pending=False):
        self.seen.extend(i for i in ids if i not in self.seen)
        if nxt:
            self.cursor = nxt
        if pending:
            self.pending = list(ids)
        self.save()

    def delivered(self):
        """깨움 출력을 다 했다 — pending 과 함께 보여 준 쌓인 알림(held)을 비운다."""
        if self.pending or self.held:
            self.pending = []
            self.held = []
            self.save()

    def qualifies(self, l):
        """깨울 편지인가 — to 가 내 주소(직접)이거나 impact high. `--wake all` 이면 전부."""
        if getattr(self.a, "wake", "direct") == "all":
            return True
        return self.a.addr in bc.as_list(l.get("to")) or l.get("impact") == "high"

    def hold(self, letters):
        """깨우지 않고 쌓아 둔다 — 다음에 깰 때 목록으로 보여 준다(요약만 저장)."""
        have = {h["id"] for h in self.held}
        for l in letters:
            if l["id"] in have:
                continue
            subj = (l.get("subject") or "").strip() or bc.first_heading(l.get("body_md", "")) or ""
            self.held.append({"id": l["id"], "from": l.get("from", "?"), "impact": l.get("impact") or "",
                              "subject": subj})
        self.held = self.held[-HELD_MAX:]


def wake(a, letters, source, bells=(), held=()):
    """요약 출력 + 지연 기록. 호출 전에 상태를 저장해 둘 것. held = 깨우지 않고 쌓아 둔 알림(함께 보여 준다)."""
    now = datetime.datetime.now(bc.KST)
    rows = []
    for l in letters:
        rows.append({"id": l.get("id"), "addr": a.addr, "from": l.get("from"), "source": source,
                     "created_at": l.get("created_at"), "woke_at": now.isoformat(timespec="milliseconds"),
                     "latency_ms": bc.latency_ms(l.get("created_at"), now),
                     "mode": f"wait={a.wait:g}" if a.wait else f"interval={a.interval:g}"})
        if getattr(a, "backlog", False):
            # 첫 실행(상태 파일 없음)의 회수분 — 가져온 묵은 편지라 「지연」이 아니다. 지연 통계에서 뺀다(통합 F 2라운드)
            rows[-1]["age_ms"], rows[-1]["latency_ms"], rows[-1]["backlog"] = rows[-1]["latency_ms"], None, True
    for b in bells:
        rows.append({"id": stem(b), "addr": a.addr, "from": None, "source": source, "created_at": None,
                     "woke_at": now.isoformat(timespec="milliseconds"), "latency_ms": None,
                     "mode": f"wait={a.wait:g}" if a.wait else f"interval={a.interval:g}"})
    if rows and a.latency_log != "-":
        try:
            bc.append_jsonl(a.latency_log or bc.latency_log_path(), rows)
        except OSError as e:
            log(f"⚠️ 지연 기록 실패: {e}")

    with PRINT_LOCK:
        print(f"📬 {a.addr} 앞 새 편지 {len(letters) + len(bells)}통 ({source})")
        for l, r in list(zip(letters, rows[:len(letters)]))[:SHOW_MAX]:
            lat = f"  ⏱{r['latency_ms']}ms" if r["latency_ms"] is not None else ""
            print("   " + bc.summary_line(l) + lat)
        if len(letters) > SHOW_MAX:
            print(f"   … 외 {len(letters) - SHOW_MAX}통 — 목록은 board_inbox.py")
        for l in letters[:SHOW_MAX]:
            print(bc.BELL_TEXT.format(name=bc.vault_name(l.get("id"))))
        for b in bells:
            print(bc.BELL_TEXT.format(name=b))
        if held:
            print(f"   📥 함께 쌓인 알림 {len(held)}통 (cc·방송·low — 깨우지 않았음, 서버에는 안 읽음 그대로)")
            for h in list(held)[-SHOW_MAX:]:
                print("      " + bc.summary_line(h))
            if len(held) > SHOW_MAX:
                print(f"      … 앞의 {len(held) - SHOW_MAX}통은 board_inbox.py 로")
        if letters:
            print(f"   → 읽기·확인: python3 {os.path.join(HERE, 'board_inbox.py')} {a.addr} --show <id> → --ack <id>")
        if not getattr(a, "stream", False):
            print(rearm_hint(a))
        sys.stdout.flush()


# ── 폴백 (inbox_watch.py 방식) ───────────────────────────────────────────────
def inbox_py_path(a):
    p = a.inbox_py or os.environ.get("BOARD_INBOX_PY", "")
    return os.path.expanduser(p) if p else ""


def vault_letters(inbox_py, addr):
    try:
        out = subprocess.run([sys.executable, inbox_py, addr, "--direct"],
                             capture_output=True, text=True, timeout=120).stdout
    except (OSError, subprocess.SubprocessError) as e:
        log(f"⚠️ inbox.py 실행 실패: {e}")
        return None
    return {m.group(1) for line in out.splitlines() if (m := NAME.search(line))}


def vault_ids(inbox_py, names, box=None):
    """볼트 편지 파일들의 frontmatter `id:` — 볼트 handoffs 폴더(inbox.py 와 같은 규칙: <볼트>/_meta/handoffs)에서 읽는다."""
    box = box or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(inbox_py))), "handoffs")
    out = []
    for n in names:
        try:
            with open(os.path.join(box, n), encoding="utf-8") as fh:
                head = fh.read(8192)
        except OSError:
            continue
        fm, _ = bc.parse_frontmatter(head)
        if fm.get("id"):
            out.append(str(fm["id"]))
    return out


# ── 기다리기 (초인종을 보며) ─────────────────────────────────────────────────
class Bells:
    """초인종 — 읽기만 하고, 깨움을 저장한 뒤(done) 지운다."""

    def __init__(self, a, w):
        self.a, self.w = a, w
        self.pending = []        # 파일명
        self.paths = []          # 지울 .ring 경로
        self.keys = {}           # 파일명 → 열쇠(편지 id) — 서버 불통 때 볼트 이름으로 울린 것도 id 로 알린 셈

    def check(self):
        seen = {key(i) for i in self.w.seen}
        stale = []
        for path, n in bc.peek_bells(self.a.addr):
            k = bc.bell_key(path)
            if key(n) in seen or key(k) in seen:
                stale.append(path)                      # 이미 알린 편지의 초인종
                continue
            if path not in self.paths:
                self.paths.append(path)
            if n not in self.pending:
                self.pending.append(n)
                self.keys[n] = k
        bc.drop_bells(stale)
        return bool(self.pending)

    def done(self):
        bc.drop_bells(self.paths)
        self.pending, self.paths, self.keys = [], [], {}


def sleep_or_bell(sec, bells):
    end = time.monotonic() + sec
    while not bells.check():
        left = end - time.monotonic()
        if left <= 0:
            return
        time.sleep(min(TICK, left))


def poll_or_bell(w, wait, bells, grace):
    """폴링을 스레드로 돌리며 초인종을 본다.
    → ("done", (new, nxt)) | ("error", exc) | ("bell", None: 초인종 뒤 grace 초 안에 서버가 안 줌)"""
    box = {}

    def go():
        try:
            box["r"] = w.poll(wait)
        except Exception as e:  # noqa: BLE001 — 메인 스레드에서 판정
            box["e"] = e
    t = threading.Thread(target=go, daemon=True)
    t.start()
    bell_at = time.monotonic() if bells.pending else None
    while t.is_alive():
        t.join(TICK)
        if bell_at is None and bells.check():
            bell_at = time.monotonic()
        if bell_at is not None and t.is_alive() and time.monotonic() - bell_at > grace:
            return "bell", None
    if "e" in box:
        return "error", box["e"]
    return "done", box["r"]


def rewake(a, c, w):
    """지난 감시가 상태를 저장한 뒤 깨움 출력을 못 끝내고 죽었다 — 그 편지로 다시 깨운다(잃지 않게)."""
    letters, names = [], []
    for lid in w.pending:
        try:
            l = c.letter(lid)
            letters.append(l.get("letter", l) if isinstance(l, dict) else {"id": lid})
        except (bc.Unreachable, bc.ApiError):
            names.append(bc.vault_name(lid))
    log(f"↩️ 지난 감시가 못 끝낸 깨움 {len(w.pending)}통을 다시 알린다")
    wake(a, letters, "지난 깨움 다시", names, held=w.held)
    w.delivered()
    return 0


def run_multi(a):
    """여러 주소를 한 프로세스로 감시 — 주소마다 스레드, 먼저 깨운 주소 하나로 끝난다."""
    import copy
    if a.state:
        log("❌ 여러 주소 감시에는 --state 를 못 쓴다(주소마다 기본 상태 파일)")
        return 2
    if a.token or os.environ.get("BOARD_TOKEN") or os.environ.get("BOARD_MAIL_TOKEN"):
        log("⚠️ --token/$BOARD_TOKEN 은 모든 주소에 같은 토큰을 쓴다 — 주소마다 tokens/<주소__> 파일을 권한다")
    gate = Gate(solo=False, stream=a.stream)
    locks, threads = [], []
    for addr in a.addrs:
        b = copy.copy(a)
        b.addr = addr
        token = bc.token_for(addr, a.token)
        if not token:
            print(f"❌ {addr} 토큰 없음 — {os.path.join(bc.config_dir(), 'tokens', bc.url_addr(addr))}")
            return 2
        c = bc.Client(a.server, token, timeout=a.timeout)
        w = Watch(b, c)
        lock = Lock(bc.state_path(addr) + ".lock")
        other = lock.acquire()
        if other:
            log(f"⚠️ {addr} 는 다른 감시(pid {other})가 돌고 있다 — 이 주소는 빼고 본다")
            continue
        locks.append(lock)
        os.makedirs(bc.bell_dir(addr), exist_ok=True)

        def go(b=b, c=c, w=w):
            try:
                code = loop(b, c, w, gate)
            except Exception as e:  # noqa: BLE001
                log(f"❌ {b.addr} 감시 오류: {e!r}")
                code = 1
            if code == STOP:
                return
            if code == 0 and b.once and not gate.won:
                return                                   # 한 번 보기: 새 편지 없음 — 다른 주소도 끝까지 보게 둔다
            if code == 2:
                if not gate.claim():
                    return
                print(f"❌ {b.addr} 인증 거절 — 그 주소 토큰을 확인하라(다른 주소 감시도 멈춘다)")
            gate.finish(code)
        threads.append(threading.Thread(target=go, daemon=True))
    if not threads:
        print(f"⚠️ {', '.join(a.addrs)} 모두 다른 감시가 돌고 있다 — 재장전하지 마라.")
        return 3
    try:
        for t in threads:
            t.start()
        if a.once:                                       # 한 번 보기는 모든 주소를 다 본다
            for t in threads:
                t.join()
            return gate.code if gate.code is not None else 0
        while not gate.done.wait(0.5):
            if not any(t.is_alive() for t in threads):
                break
        return gate.code if gate.code is not None else 1
    finally:
        sys.stdout.flush()
        for lk in locks:
            lk.release()


def run(a):
    if len(a.addrs) > 1:
        return run_multi(a)
    token = bc.token_for(a.addr, a.token)
    if not token:
        log(f"❌ 토큰 없음 — $BOARD_TOKEN 또는 {os.path.join(bc.config_dir(), 'token')} 에 두라")
        return 2
    c = bc.Client(a.server, token, timeout=a.timeout)
    w = Watch(a, c)
    a.backlog = w.fresh
    lock = Lock(bc.state_path(a.addr) + ".lock")    # --state 를 달리해도 주소당 감시 하나
    other = lock.acquire()
    if other:
        print(f"⚠️ {a.addr} 감시가 이미 돌고 있다(pid {other}) — 재장전하지 마라. 그 감시가 깨울 것이다.")
        return 3
    try:
        os.makedirs(bc.bell_dir(a.addr), exist_ok=True)
        return loop(a, c, w)
    finally:
        lock.release()


class Gate:
    """여러 주소 감시에서 깨움은 한 번만 — 먼저 claim 한 주소만 상태를 저장하고 출력한다.
    (늦은 주소는 아무것도 저장하지 않으므로 그 편지는 재장전 뒤 바로 깨운다 — 잃지 않는다.)"""

    def __init__(self, solo=True, stream=False):
        self.solo = solo or stream       # 상시 감시는 깨움이 여러 번 — 주소마다 늘 깨운다
        self.lock = threading.Lock()
        self.won = False
        self.done = threading.Event()
        self.code = None

    def claim(self):
        if self.solo:
            return True
        with self.lock:
            if self.won:
                return False
            self.won = True
            return True

    def finish(self, code):
        with self.lock:
            if self.code is None:
                self.code = code
        self.done.set()


STOP = -1


def loop(a, c, w, gate=None):
    gate = gate or Gate(stream=a.stream)
    inbox_py = inbox_py_path(a)
    bells = Bells(a, w)
    fails = 0
    fallback = None          # 폴백 중이면 볼트 기준 파일 집합
    last_fb = None           # 방금 복구한 폴백의 기준(마지막으로 한 번 더 비교)
    first = True
    need_base = w.fresh and a.baseline   # 첫 성공 폴링을 기준으로 삼는다
    mode = f"긴 폴링 wait={a.wait:g}초" if a.wait else f"{a.interval:g}초 간격"
    log(f"👀 {a.addr} 감시 시작 — {c.server} · {mode} · 상태 {w.path}")
    if w.pending:
        if not gate.claim():
            return STOP
        code = rewake(a, c, w)
        if not a.stream:
            return code
    w.check_cursor()
    bells.check()            # 꺼져 있던 동안 눌린 초인종

    bc.touch_alive(a.addr)
    while True:
        if gate.done.is_set():
            return STOP                                  # 여러 주소 감시: 다른 주소가 끝냈다
        bc.touch_alive(a.addr, every=600)               # 이 기기에서 감시 중 표시(오래된 초인종 폴더는 안 누름)
        if not first and not bells.pending:
            if fallback is not None:
                sleep_or_bell(a.fallback_interval, bells)
            elif fails or not a.wait:
                sleep_or_bell(a.interval, bells)
        use_wait = a.wait if (a.wait and not first and not bells.pending and fallback is None
                              and not need_base and not a.once) else None
        started = time.monotonic()
        kind, val = poll_or_bell(w, use_wait, bells, a.bell_grace)
        if gate.done.is_set():
            return STOP
        new = nxt = None
        quick = False        # 서버가 wait 를 무시하고 바로 빈 답을 줬나
        if kind == "error" and isinstance(val, bc.ApiError):
            if val.status in (401, 403):
                log(f"❌ 인증 거절({val.status}) — {a.addr} 게시판 토큰을 확인하라")
                return 2
            if val.status == 409 and "cursor_ahead" in val.body:
                # 서버 DB 가 바뀌었다(새 DB·복원) — 커서를 버리고 처음부터. 이미 알린 편지는 seen 으로 거른다(통합 F)
                log(f"↺ 커서가 서버보다 앞({w.cursor}) — 서버가 복원된 듯. 처음부터 다시 받는다")
                w.cursor = None
                w.save()
                first = True
                continue
            if val.status == 400 and use_wait:
                log(f"⚠️ 서버가 wait 를 거절 — 짧은 폴링({a.interval:g}초)으로 바꾼다: {val}")
                a.wait = 0
                continue
            log(f"⚠️ 서버 거절: {val}")
            fails = max(fails, 1)                        # 서버는 살아 있다 — 쉬었다 다시
        elif kind == "error" and isinstance(val, bc.Unreachable):
            fails += 1
            log(f"⚠️ 서버 불통 {fails}/{a.fail_limit}: {val}")
            if fallback is None and fails >= a.fail_limit:
                if inbox_py and os.path.exists(inbox_py):
                    base = vault_letters(inbox_py, a.addr)
                    fallback = base if base is not None else set()
                    log(f"🔁 폴백 — 볼트 감시(inbox.py --direct, 기준 {len(fallback)}통, "
                        f"{a.fallback_interval:g}초 간격). 서버도 계속 확인한다")
                elif fails == a.fail_limit:
                    log("⚠️ 폴백할 inbox.py 없음(--inbox-py / $BOARD_INBOX_PY) — 서버 재시도만 한다")
        elif kind == "error":
            raise val
        elif kind == "done":
            new, nxt = val
            if fallback is not None:
                log("✅ 서버 복구 — 게시판 감시로 돌아간다")
                last_fb = fallback                       # 복구 직전 볼트를 한 번 더 본다(사이에 생긴 편지 누락 방지, 통합 F)
            if fails:
                w.check_cursor()                          # 불통 뒤 — 서버가 복원됐을 수 있다
            fails, fallback = 0, None
            quick = bool(use_wait) and not new and time.monotonic() - started < min(1.0, use_wait / 2)

        if need_base and new is not None:
            need_base = False
            w.mark([l["id"] for l in new], nxt)          # 기준 잡기: 지금 있는 것은 알린 셈
            log(f"기준 {len(new)}통 — 새로 오는 편지만 본다")
            new = []
        first = False

        # 깨우기 필터: 직접(to)·high 만 깨운다 — 나머지는 쌓아 둔다(--wake all 이면 전부)
        held_now = []
        if new and a.wake != "all":
            held_now = [l for l in new if not w.qualifies(l)]
            wake_new = [l for l in new if w.qualifies(l)]
        else:
            wake_new = new

        # 초인종 중 서버가 준 편지와 겹치는 것은 뺀다 (쌓아 둔 편지의 초인종도 겹치는 것이다)
        got = [l["id"] for l in (new or [])]
        gotk = {key(i) for i in got}
        ring = [b for b in bells.pending if key(b) not in gotk and key(bells.keys.get(b, b)) not in gotk]
        bkeys = [bells.keys[b] for b in ring if bells.keys.get(b) and key(bells.keys[b]) != key(b)]
        rang = bool(bells.pending)

        if held_now and not wake_new and not ring and not a.check:
            # 깨울 편지가 없고 쌓을 것만 있다 — 알린 셈으로 적고(중복 방지) 조용히 넘어간다
            w.hold(held_now)
            w.mark(got, nxt)
            bells.done()
            held_now = []
            new = []
        if (wake_new or ring) and a.check:
            # --check 는 설치 확인용 — 알린 것으로 적지 않는다(--once 로 확인하면 첫 실행 회수분을 먹던 것, 통합 F 2라운드)
            print(f"📬 {a.addr} 앞 안 읽은 편지 {len(got) + len(ring)}통 있음 — --check 라 알린 것으로 적지 않는다"
                  f"(감시를 걸면 이 편지로 깬다)")
            for l in wake_new or []:
                print("   " + bc.summary_line(l))
            return 0
        if (wake_new or ring) and not gate.claim():
            return STOP                                  # 여러 주소 감시: 다른 주소가 먼저 깨웠다 — 이건 표시 안 함(다음에)
        if wake_new or ring:
            ids = got + [stem(b) for b in ring] + bkeys
            w.hold(held_now)                             # 쌓아 둔 것은 상태에 넣고 → 함께 보여 준다
            w.mark(ids, nxt, pending=True)               # 먼저 저장 → 깨움 출력 (중복 깨움 방지)
            bells.done()
            src = "게시판" if not ring else ("초인종" if not wake_new else "게시판+초인종")
            if ring and new is None:
                src += " — 서버 불통" if kind == "error" else " — 서버에 아직 없음"
            wake(a, wake_new or [], src, ring, held=w.held)
            w.delivered()                                # 출력까지 끝 — 다음 감시가 다시 안 깨운다
            if not a.stream:
                return 0
            a.backlog = False                            # 상시 감시: 계속 본다(첫 실행 회수분 표시는 한 번뿐)
            continue
        if rang:
            bells.done()
        if new is not None and ((nxt and nxt != w.cursor) or w.fresh):
            if nxt:
                w.cursor = nxt
            w.save()

        fb_base = fallback if fallback is not None else last_fb
        last_fb = None
        if fb_base is not None and inbox_py:
            now = vault_letters(inbox_py, a.addr)
            added = sorted((now or set()) - fb_base)
            if added and not gate.claim():
                return STOP
            if added:
                # KD-1(E2E 세션 D): 파일 이름만 적으면 서버 복구 뒤 같은 편지(같은 id)로 또 깬다 → frontmatter id 도
                w.mark([stem(n) for n in added] + vault_ids(inbox_py, added, a.vault_box))
                print(f"📬 {a.addr} 앞 새 편지 {len(added)}통 (볼트 폴백 — 서버 불통)")
                for n in added:
                    print("    ", n)
                for n in added:
                    print(bc.BELL_TEXT.format(name=n))
                print(f"   → python3 {q(inbox_py)} {q(a.addr)} 로 처리하라")
                if not a.stream:
                    print(rearm_hint(a))
                sys.stdout.flush()
                if not a.stream:
                    return 0
                if fallback is not None:
                    fallback = now or fallback            # 상시 감시: 알린 볼트 편지를 기준에 넣어 다시 안 깨운다
                continue

        if a.once:
            if new is None:
                print(f"서버 불통 — 새 편지 확인 못 함 ({c.server})")
            else:
                print(f"새 편지 없음 ({a.addr})" + (f" — 쌓아 둔 알림 {len(w.held)}통" if w.held else ""))
            return 0
        if quick:
            sleep_or_bell(a.interval, bells)             # 서버가 wait 를 모른다 → 짧은 폴링처럼 쉰다


def main(argv=None):
    ap = argparse.ArgumentParser(description="board-mail 감시 — 새 편지 오면 요약 출력 후 종료")
    ap.add_argument("addr", nargs="+", help="내 주소, 예: role:coordinator (여럿이면 한 프로세스로 함께 감시)")
    ap.add_argument("--multi", help="쉼표로 더할 주소들(예: role:coordinator,proj:x) — 위치 인자와 합친다")
    ap.add_argument("--wait", type=float, default=WAIT_DEFAULT, help="긴 폴링 대기(초, 서버 최대 30), 0 이면 짧은 폴링. 기본 25")
    ap.add_argument("--interval", type=float, default=5, help="짧은 폴링 간격·오류 뒤 쉬는 시간(초), 기본 5")
    ap.add_argument("--server", help="서버 주소 (기본 $BOARD_URL)")
    ap.add_argument("--token", help="토큰 (기본 $BOARD_TOKEN 또는 설정 파일 — 명령줄은 비권장)")
    ap.add_argument("--state", help="상태 파일 경로 (기본 <설정폴더>/state/<주소>.json)")
    ap.add_argument("--once", action="store_true", help="한 번만 보고 끝(시험)")
    ap.add_argument("--check", action="store_true",
                    help="설치 확인: 한 번 보고 끝. 알린 것으로 적지 않는다(진짜 감시가 그 편지로 깬다)")
    ap.add_argument("--wake", choices=("direct", "all"), default="direct",
                    help="깨울 편지: direct=to 가 내 주소이거나 impact high 만(기본, 나머지는 쌓아 두고 다음에 함께 표시), all=전부")
    ap.add_argument("--stream", action="store_true",
                    help="상시 감시: 깨워도 끝나지 않고 편지마다 한 블록 찍는다(Monitor 도구용). --once·--check 와 못 쓴다")
    ap.add_argument("--baseline", action="store_true", help="첫 실행 때 이미 있는 편지는 기준으로 삼는다")
    ap.add_argument("--include-own", action="store_true", help="내가 보낸 편지로도 깬다")
    ap.add_argument("--fail-limit", type=int, default=3, help="연속 불통 몇 번에 폴백할지, 기본 3")
    ap.add_argument("--fallback-interval", type=float, default=60, help="폴백 중 간격(초), 기본 60")
    ap.add_argument("--inbox-py", help="폴백용 현행 inbox.py 경로 (기본 $BOARD_INBOX_PY)")
    ap.add_argument("--vault-box", help="볼트 편지 폴더(기본: inbox.py 기준 <볼트>/_meta/handoffs) — 폴백 때 id 읽기")
    ap.add_argument("--bell-grace", type=float, default=2, help="초인종 뒤 서버를 기다릴 시간(초), 기본 2")
    ap.add_argument("--latency-log", help="지연 기록 파일 (기본 <설정폴더>/latency.jsonl, - 면 끔)")
    ap.add_argument("--timeout", type=float, default=bc.TIMEOUT, help="요청 시간 제한(초, 긴 폴링은 wait 를 더함)")
    a = ap.parse_args(argv)
    if a.stream and (a.once or a.check):
        print("❌ --stream 은 --once·--check 와 함께 못 쓴다", file=sys.stderr)
        return 2
    if a.check:
        a.once = True                # --check 는 --once 처럼 한 번만, 다만 아무것도 적지 않는다
    addrs = []
    for x in a.addr + (a.multi.split(",") if a.multi else []):
        for y in x.split(","):
            if y.strip() and y.strip() not in addrs:
                addrs.append(y.strip())
    a.addrs, a.addr = addrs, addrs[0]
    a.wait_default = WAIT_DEFAULT
    a.wait_cli = a.wait              # 재장전 안내용(서버가 wait 를 거절해 끈 것은 안내에 안 넣는다)
    bc.utf8_stdio()
    try:
        return run(a)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
