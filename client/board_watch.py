#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""게시판 감시 — 내 앞으로 **새** 편지가 오면 요약을 찍고 **끝난다** (WP2, 세션 B).

왜 끝나나: Claude Code 백그라운드 명령(run_in_background)이 끝나면 세션이 깬다.
    판정(폴링)은 셸 안에서 하므로 토큰이 들지 않는다. 깨운 뒤에는 **재장전**(다시 실행)해야 한다.

중복 깨움 방지: 알린 편지 id 와 next_cursor 를 상태 파일에 저장한다
    (<설정폴더>/state/<주소__>.json). 재장전해도 이미 알린 편지로는 다시 깨지 않는다.
    처음 실행(상태 없음)이면 서버에 남은 안 읽은 편지로 바로 깬다 — 세션이 꺼져 있던 동안 온 편지 회수.
    --baseline 을 주면 지금 있는 편지는 기준으로 삼고 새로 오는 것만 본다.

폴백: 서버에 --fail-limit 번 연속 못 닿으면 현행 `inbox_watch.py` 방식으로 바꾼다 —
    `inbox.py <주소> --direct` 결과를 기준으로 잡고, 거기 없던 볼트 편지가 생기면 깬다.
    폴백 중에도 서버를 계속 두드리고, 살아나면 게시판 감시로 돌아간다(이때는 깨지 않는다).
    inbox.py 위치: --inbox-py  >  $BOARD_INBOX_PY  >  (없으면 폴백 불가 — 서버 재시도만)

쓰는 법 (run_in_background):
    python3 client/board_watch.py role:coordinator                    # 장기 폴링 25초 + 5초 간격
    python3 client/board_watch.py role:coordinator --wait 0           # 장기 폴링 끔(순수 5초 폴링)
    python3 client/board_watch.py role:coordinator --interval 3
    python3 client/board_watch.py role:coordinator --once             # 시험: 한 번만 보고 끝
    python3 client/board_watch.py role:coordinator --inbox-py ~/vault/_meta/tools/inbox.py

종료 코드: 0=새 편지(깨움) 또는 --once 끝  2=설정 오류(토큰 없음·인증 거절)  130=중단
"""
import argparse
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import board_common as bc  # noqa: E402

DEFAULT_WAIT = 25                    # 서버 장기 폴링 초(서버 상한 30)
SEEN_MAX = 1000                      # 상태 파일에 남길 알린 id 수
NAME = re.compile(r"(\S+\.md)\s*$")  # inbox.py 출력 끝의 파일명 (inbox_watch.py 와 같은 규칙)


def log(msg):
    """진행 기록은 stderr — stdout 은 깨움 요약 전용."""
    print(msg, file=sys.stderr, flush=True)


def rearm_hint(a):
    me = os.path.abspath(__file__)
    extra = ""
    if a.interval != 5:
        extra += f" --interval {a.interval:g}"
    if a.wait != DEFAULT_WAIT:
        extra += f" --wait {a.wait:g}"
    if a.inbox_py:
        extra += f" --inbox-py {a.inbox_py}"
    return (f"↻ 처리 뒤 재장전하라 (run_in_background):\n"
            f"    python3 {me} {a.addr}{extra}")


# ── 게시판 ──────────────────────────────────────────────────────────────────
class Watch:
    def __init__(self, a, client):
        self.a = a
        self.c = client
        self.path = a.state or bc.state_path(a.addr)
        st = bc.load_json(self.path, None)
        self.fresh = st is None
        st = st or {}
        self.cursor = st.get("cursor")
        self.seen = list(st.get("seen", []))

    def save(self):
        bc.save_json(self.path, {
            "addr": self.a.addr,
            "cursor": self.cursor,
            "seen": self.seen[-SEEN_MAX:],
            "updated": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        })

    def poll(self, wait=None):
        """서버 한 번 → 새 편지 목록. Unreachable/ApiError 는 위로."""
        letters, nxt = self.c.all_letters(self.a.addr, since=self.cursor, state="unread",
                                          wait=self.a.wait if wait is None else wait)
        seen = set(self.seen)
        new, ids = [], set()
        for l in letters:
            lid = l.get("id")
            if not lid or lid in seen or lid in ids:
                continue
            if l.get("from") == self.a.addr and not self.a.include_own:
                continue                                  # 내가 보낸 방송으로는 안 깬다
            ids.add(lid)
            new.append(l)
        return new, nxt

    def mark(self, letters, nxt):
        self.seen.extend(l["id"] for l in letters)
        if nxt:
            self.cursor = nxt
        self.save()


def wake(a, letters, source="게시판"):
    print(f"📬 {a.addr} 앞 새 편지 {len(letters)}통 ({source})")
    for l in letters:
        print("   " + bc.summary_line(l))
    if source == "게시판":
        print(f"   → 읽기·확인: python3 {os.path.join(os.path.dirname(os.path.abspath(__file__)), 'board_inbox.py')} {a.addr}")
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


def run(a):
    token = bc.token_for(a.addr, a.token)
    if not token:
        log(f"❌ 토큰 없음 — $BOARD_TOKEN 또는 {os.path.join(bc.config_dir(), 'token')} 에 두라")
        return 2
    c = bc.Client(a.server, token, timeout=a.timeout)
    w = Watch(a, c)
    inbox_py = inbox_py_path(a)
    fails = 0
    fallback = None          # 폴백 중이면 볼트 기준 파일 집합
    first = True
    need_base = w.fresh and a.baseline   # 첫 성공 폴링을 기준으로 삼는다
    log(f"👀 {a.addr} 감시 시작 — {c.server} · {a.interval:g}초 간격 · 상태 {w.path}")

    held = False             # 바로 앞 폴링을 서버가 장기 폴링으로 붙들고 있었나
    while True:
        if not first:
            if fallback is not None:
                time.sleep(a.fallback_interval)
            elif not held:
                # 장기 폴링을 안 쓰거나(--wait 0) 서버가 wait 를 무시한 경우에만 간격만큼 쉰다.
                # 장기 폴링이 실제로 서버에서 기다렸다면 곧바로 다음 장기 폴링에 들어간다.
                time.sleep(a.interval)
            else:
                time.sleep(0.2)
        # 기준 잡기 폴링은 장기 폴링하지 않는다 — 기다리는 동안 온 편지가 기준에 묻혀 안 깨는 것을 막는다
        wait = 0 if need_base else a.wait
        t0 = time.monotonic()
        held = False
        try:
            new, nxt = w.poll(wait=wait)
            # 빈 답이 wait 의 절반도 안 돼 왔으면 서버가 장기 폴링을 안 한 것(옛 서버) → 다음엔 간격만큼 쉰다
            held = wait > 0 and (bool(new) or time.monotonic() - t0 >= wait * 0.5)
            if need_base and wait == 0 and a.wait > 0:
                held = True                               # 기준 잡은 직후엔 쉬지 않고 장기 폴링으로
        except bc.ApiError as e:
            if e.status in (401, 403):
                why = "토큰이 틀렸거나 폐기됐다" if e.status == 401 else f"이 토큰은 {a.addr} 게시판 것이 아니다"
                log(f"❌ 인증 거절({e.status}) — {why}. {a.addr} 게시판 토큰을 확인하라")
                return 2
            log(f"⚠️ 서버 거절: {e}")
            new, nxt = None, None
            fails = 0                                    # 서버는 살아 있다
        except bc.Unreachable as e:
            fails += 1
            log(f"⚠️ 서버 불통 {fails}/{a.fail_limit}: {e}")
            new, nxt = None, None
            if fallback is None and fails >= a.fail_limit:
                if inbox_py and os.path.exists(inbox_py):
                    base = vault_letters(inbox_py, a.addr)
                    fallback = base if base is not None else set()
                    log(f"🔁 폴백 — 볼트 감시(inbox.py --direct, 기준 {len(fallback)}통, "
                        f"{a.fallback_interval:g}초 간격). 서버도 계속 확인한다")
                elif fails == a.fail_limit:
                    log("⚠️ 폴백할 inbox.py 없음(--inbox-py / $BOARD_INBOX_PY) — 서버 재시도만 한다")
        else:
            if fallback is not None:
                log("✅ 서버 복구 — 게시판 감시로 돌아간다")
            fails, fallback = 0, None

        if need_base and new is not None:
            need_base = False
            w.mark(new, nxt)                              # 기준 잡기: 지금 있는 것은 알린 셈
            log(f"기준 {len(new)}통 — 새로 오는 편지만 본다")
            new = []
        first = False

        if new:
            w.mark(new, nxt)                              # 먼저 저장 → 깨움 출력 (중복 깨움 방지)
            wake(a, new)
            return 0
        if new is not None:
            if nxt and nxt != w.cursor:
                w.cursor = nxt
                w.save()
            elif w.fresh:
                w.save()
                w.fresh = False

        if fallback is not None and inbox_py:
            now = vault_letters(inbox_py, a.addr)
            added = sorted((now or set()) - fallback)
            if added:
                print(f"📬 {a.addr} 앞 새 편지 {len(added)}통 (볼트 폴백 — 서버 불통)")
                for n in added:
                    print("    ", n)
                print(f"   → python3 {inbox_py} {a.addr} 로 처리하라")
                print(rearm_hint(a))
                sys.stdout.flush()
                return 0

        if a.once:
            if new is None:
                print(f"서버 불통 — 새 편지 확인 못 함 ({c.server})")
            else:
                print(f"새 편지 없음 ({a.addr})")
            return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="board-mail 감시 — 새 편지 오면 요약 출력 후 종료")
    ap.add_argument("addr", help="내 주소, 예: role:coordinator")
    ap.add_argument("--interval", type=float, default=5, help="폴링 간격(초), 기본 5")
    ap.add_argument("--wait", type=float, default=DEFAULT_WAIT,
                    help=f"서버 장기 폴링 초(0=끔, 서버 상한 30), 기본 {DEFAULT_WAIT}")
    ap.add_argument("--server", help="서버 주소 (기본 $BOARD_URL)")
    ap.add_argument("--token", help="토큰 (기본 $BOARD_TOKEN 또는 설정 파일 — 명령줄은 비권장)")
    ap.add_argument("--state", help="상태 파일 경로 (기본 <설정폴더>/state/<주소>.json)")
    ap.add_argument("--once", action="store_true", help="한 번만 보고 끝(시험)")
    ap.add_argument("--baseline", action="store_true", help="첫 실행 때 이미 있는 편지는 기준으로 삼는다")
    ap.add_argument("--include-own", action="store_true", help="내가 보낸 편지로도 깬다")
    ap.add_argument("--fail-limit", type=int, default=3, help="연속 불통 몇 번에 폴백할지, 기본 3")
    ap.add_argument("--fallback-interval", type=float, default=60, help="폴백 중 간격(초), 기본 60")
    ap.add_argument("--inbox-py", help="폴백용 현행 inbox.py 경로 (기본 $BOARD_INBOX_PY)")
    ap.add_argument("--timeout", type=float, default=bc.TIMEOUT, help="요청 시간 제한(초)")
    a = ap.parse_args(argv)
    if a.once:
        a.wait = 0                       # --once 는 바로 답을 본다
    bc.utf8_stdio()
    try:
        return run(a)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
