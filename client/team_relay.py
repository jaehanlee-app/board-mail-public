# -*- coding: utf-8 -*-
"""team_relay — 팀 게시판 ↔ 본 게시판 중계기 (표준 라이브러리만).

팀 게시판 = 같은 server.app 을 팀 기기에 한 벌 더 띄운 것(별도 DB, 루프백). 팀원 세션은 그쪽을 본다.
이 중계기가 둘을 잇는다. 설계: `_meta/team-infra/team-board-design.md`.

    python3 client/team_relay.py --team-url http://127.0.0.1:PORT --team-admin-token-file F \\
        --main-url http://100.x.y.z:8787 --members-file addresses.txt --state-dir DIR

하는 일
- 나가기: 팀 게시판 편지 중 to/cc 에 **팀 밖 주소가 있는 것**(팀 안 `all` 방송·팀 안끼리는 제외)을 같은 id 로 본 게시판에 올린다.
  보낸 이의 **본 게시판 토큰**(`--main-tokens` 폴더)으로 — 본 서버 규칙 그대로 자기 주소로만 보낸다. 본 관리자 토큰은 쓰지 않는다.
  토큰이 없는 보낸 이의 편지는 올리지 못하고 `dead_letters` 에 남긴 채 건너뛴다(로그).
- 들어오기: 팀원이 **팀 게시판에서 대기 중일 때만** 그 팀원 주소로 본 게시판 긴 폴링(wait=25)을 건다(= 본 끊김 탐지기에는 「살아 있음」,
  대기가 끊기면 폴링도 멈춰 가짜 생존이 없다). 온 편지는 같은 id 로 팀 게시판에 올린다(관리자 토큰, from 은 원 보낸 이).
  본 편지를 ack 하지 않는다 — 대신 팀원이 팀 게시판에서 그 편지를 ack 하면 그 ack 를 본 게시판에도 중계한다(승인 261203).
- 루프 방지: 같은 id 재전송은 서버가 중복으로 거른다 · 중계기가 올린 편지엔 `meta.relay` 가 붙고 그것은 다시 중계하지 않는다 · 커서를 상태 파일에 저장한다.
- 첫 실행: 팀원별로 본 게시판의 지금까지 안 읽은 편지는 **전달하지 않고** 커서만 잡는다(`--backfill` 이면 전달).
- 중계기 자신: 팀 게시판 `role:r28` 에서 대기한다(팀 끊김 탐지기가 중계기 끊김을 잡는다).

종료코드: 0 정상(인터럽트) · 2 설정 오류 · 3 이미 중계기가 돈다 · 75 한 갈래가 연속 실패 N회(기본 10, 환경변수 TEAM_RELAY_RESTART_AFTER_FAILS)
  → 일부러 끝내 launchd KeepAlive 가 새로 띄우게 한다(잠자기·네트워크 끊김 뒤 이름풀이 실패가 끝없이 반복되던 것의 자동 복구)
"""
import argparse
import os
import signal
import sys
import threading
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import board_common as bc  # noqa: E402

RELAY_ADDR = "role:r28"
PAGE = 200


def log(msg):
    print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)


def read_members(path):
    out = []
    with open(path, encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if ln and not ln.startswith("#"):
                out.append(ln.split(",")[0].strip())
    return out


def read_token(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def relay_meta(letter, via, team):
    m = dict(letter.get("meta") or {})
    m.pop("_fm", None)                                   # 원문 모양 예약 키는 옮기지 않는다
    m["relay"] = {"via": via, "team": team}
    return m


def payload(letter, via, team):
    return {"id": letter["id"], "from": letter["from"], "to": letter.get("to") or [], "cc": letter.get("cc") or [],
            "subject": letter.get("subject", ""), "body_md": letter.get("body_md", ""),
            "impact": letter.get("impact", ""), "for_program": letter.get("for_program", ""),
            "meta": relay_meta(letter, via, team)}


class Relay:
    def on_fail(self, name, fails):
        """한 갈래의 연속 실패 횟수가 한도에 닿으면 프로세스를 끝낸다(launchd KeepAlive 가 새로 띄움)."""
        if fails >= self.restart_after:
            log(f"🔁 {name} {fails}회 연속 실패 — 중계기 재시작(종료코드 75, launchd 가 다시 띄움)")
            self.exit_fn(75)
            return True
        return False

    def __init__(self, team_client, main_url, members, main_tokens_dir, state_path, team="team", backfill=False):
        self.team = team_client
        self.main_url = main_url
        self.members = list(members)
        self.mset = set(self.members)
        self.tokens_dir = main_tokens_dir
        self.state_path = state_path
        self.team_name = team
        self.backfill = backfill
        self.restart_after = max(1, int(os.environ.get("TEAM_RELAY_RESTART_AFTER_FAILS", "10")))  # 약 6~7분
        self.exit_fn = os._exit            # 시험이 바꿔 끼운다
        self.lock = threading.Lock()
        self.st = bc.load_json(state_path, {})
        self.st.setdefault("out_cursor", "0")
        self.st.setdefault("in_cursor", {})
        self.st.setdefault("pending_ack", {})
        self.st.setdefault("dead_letters", [])
        self.alive = {}                 # 팀원 → 팀 게시판에서 대기 중인가
        self.stop = threading.Event()
        self.presence_every = 5.0
        self.alive_window = 90.0          # 팀 게시판 대기가 이 초 안에 보였으면 살아 있음(탐지기와 같은 값)
        self.stats = {"out": 0, "in": 0, "acks": 0}

    # --- 공통 ---
    def save(self):
        with self.lock:
            bc.save_json(self.state_path, self.st)

    def main_client(self, addr):
        tok = read_token(os.path.join(self.tokens_dir, bc.url_addr(addr)))
        return bc.Client(self.main_url, tok) if tok else None

    def need_out(self, l):
        rcpt = bc.as_list(l.get("to")) + bc.as_list(l.get("cc"))
        if not rcpt or rcpt == ["all"]:
            return False
        return any(r != "all" and r not in self.mset for r in rcpt)

    def dead(self, l, why):
        d = self.st["dead_letters"]
        d.append({"id": l.get("id"), "from": l.get("from"), "why": why, "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
        del d[:-200]
        log(f"💀 {l.get('id')} 중계 못 함 — {why}")

    # --- 나가기 ---
    def out_pass(self):
        """팀 게시판의 새 편지를 훑어 팀 밖으로 나갈 것을 본 게시판에 올린다. → 올린 통수. 본 서버 불통이면 거기서 멈춘다(커서 유지)."""
        sent = 0
        while not self.stop.is_set():
            r = self.team.request("GET", "/letters", query={"since": self.st["out_cursor"], "limit": str(PAGE)})
            batch = r.get("letters") or []
            if not batch:
                return sent
            for l in batch:
                if (l.get("meta") or {}).get("relay"):
                    pass                                          # 중계기가 올린 것 — 되돌리지 않는다
                elif self.need_out(l):
                    mc = self.main_client(l.get("from", ""))
                    if mc is None:
                        self.dead(l, "보낸 이의 본 게시판 토큰이 없다")
                    else:
                        try:
                            mc.post(payload(l, "team", self.team_name))
                            sent += 1
                            self.stats["out"] += 1
                            log(f"⬆️ {l['id']} → 본 게시판 ({l['from']})")
                        except bc.Unreachable as e:
                            log(f"⚠️ 본 서버 불통 — 나가기 멈춤, 다음에 다시: {e}")
                            self.save()
                            return sent
                        except bc.ApiError as e:
                            if e.status >= 500 or e.status in (408, 429):   # 일시 거절 — 버리지 않고 커서 유지, 다음에 다시
                                log(f"⚠️ 본 서버 일시 거절 {e.status} — 나가기 멈춤, 다음에 다시")
                                self.save()
                                return sent
                            self.dead(l, f"본 서버가 거절 {e.status}")
                self.st["out_cursor"] = str(l.get("cursor") or l.get("seq") or self.st["out_cursor"])
            self.save()
            if not r.get("has_more"):
                return sent
        return sent

    def resend_dead(self, match="429"):
        """버린 편지(dead_letters) 가운데 사유에 match 가 든 것을 팀 게시판에서 다시 읽어 본 게시판에 올린다.
        본 게시판은 id 중복을 거절하므로 이미 닿은 것(409)은 성공으로 친다. → (올림, 남음)"""
        keep, sent = [], 0
        for d in self.st["dead_letters"]:
            if match not in (d.get("why") or ""):
                keep.append(d)
                continue
            try:
                l = self.team.request("GET", "/letters/" + urllib.parse.quote(d["id"], safe=""))
                mc = self.main_client(l.get("from", ""))
                if mc is None:
                    keep.append(d)
                    continue
                mc.post(payload(l, "team", self.team_name))
                sent += 1
                log(f"♻️ {d['id']} 다시 올림 → 본 게시판")
            except bc.ApiError as e:
                if e.status == 409:
                    log(f"♻️ {d['id']} 이미 본 게시판에 있다")
                    continue
                log(f"⚠️ {d['id']} 다시 올리기 실패 {e.status}")
                keep.append(d)
            except bc.Unreachable as e:
                log(f"⚠️ 본 서버 불통 — 다시 올리기 멈춤: {e}")
                keep.append(d)
        self.st["dead_letters"] = keep
        self.save()
        return sent, len([d for d in keep if match in (d.get("why") or "")])

    # --- ack 중계 ---
    def ack_pass(self):
        n = 0
        for m, ids in list(self.st["pending_ack"].items()):
            if not ids:
                continue
            try:
                unread = self.team_unread_ids(m)
            except (bc.Unreachable, bc.ApiError):
                continue
            mc = self.main_client(m)
            keep = []
            for lid in ids:
                if lid in unread or mc is None:
                    keep.append(lid)
                    continue
                try:
                    mc.ack(lid)
                    n += 1
                    self.stats["acks"] += 1
                except bc.Unreachable:
                    keep.append(lid)
                except bc.ApiError as e:
                    if e.status >= 500 or e.status in (408, 429):
                        keep.append(lid)             # 4xx(없는 편지·권한)는 다시 해도 안 된다 — 버린다
            self.st["pending_ack"][m] = keep
        if n:
            self.save()
        return n

    def team_unread_ids(self, member):
        out, since = set(), None
        while True:
            q = {"state": "unread", "reader": member, "limit": "500"}
            if since:
                q["since"] = since
            r = self.team.request("GET", f"/boards/{urllib.parse.quote(bc.url_addr(member))}/letters", query=q)
            for l in r.get("letters") or []:
                out.add(l["id"])
            if not r.get("has_more") or not r.get("next_cursor") or r["next_cursor"] == since:
                return out
            since = r["next_cursor"]

    # --- 들어오기 ---
    def in_pass(self, member, wait=None):
        """한 팀원의 본 게시판 새 편지를 팀 게시판으로. → 전달 통수"""
        mc = self.main_client(member)
        if mc is None:
            return 0
        cur = self.st["in_cursor"].get(member)
        if cur is None:                                          # 첫 실행 — 지금까지 것은 커서만
            letters, nxt = mc.all_letters(member, state="unread")
            cur = nxt or "0"
            if not self.backfill:
                self.st["in_cursor"][member] = cur
                self.save()
                return 0
            self.st["in_cursor"][member] = "0"
            cur = "0"
        letters, nxt = mc.all_letters(member, since=cur, state="unread", wait=wait)
        n = 0
        for l in letters:
            if (l.get("meta") or {}).get("relay"):
                continue                                         # 우리가 올린 것
            try:
                self.team.post(payload(l, "main", self.team_name))
            except bc.Unreachable as e:
                log(f"⚠️ 팀 서버 불통 — 들어오기 멈춤: {e}")
                return n
            except bc.ApiError as e:
                if e.status >= 500:
                    return n
                self.dead(l, f"팀 서버가 거절 {e.status}")
                continue
            n += 1
            self.stats["in"] += 1
            rc = bc.as_list(l.get("to")) + bc.as_list(l.get("cc"))
            if member in rc or "all" in rc:
                p = self.st["pending_ack"].setdefault(member, [])
                if l["id"] not in p:
                    p.append(l["id"])
            log(f"⬇️ {l['id']} → 팀 게시판 ({member})")
        self.st["in_cursor"][member] = nxt or cur
        self.save()
        return n

    # --- 존재 ---
    def presence_pass(self, now=None):
        import datetime
        import watch_guard
        r = self.team.request("GET", "/admin/waiting")
        now = now or datetime.datetime.now(bc.KST)
        boards = (r or {}).get("boards") or {}
        for m in self.members:
            self.alive[m] = watch_guard.alive(boards.get(m), now, self.alive_window)
        return dict(self.alive)

    # --- 스레드 ---
    def run_threads(self, poll=2.0, wait=25):
        ths = []

        def guarded(fn):
            def w():
                fails = 0
                while not self.stop.is_set():
                    try:
                        fn()
                        fails = 0
                    except (bc.Unreachable, bc.ApiError) as e:
                        fails += 1
                        log(f"⚠️ {fn.__name__} 실패 {fails}회: {e}")
                        self.on_fail(fn.__name__, fails)
                        self.stop.wait(min(60, 2 ** min(fails, 6)))
                    except Exception as e:  # noqa: BLE001 — 한 갈래가 죽어도 중계기는 산다
                        log(f"❌ {fn.__name__} 예외: {e!r}")
                        self.stop.wait(5)
            return w

        def out_loop():
            self.out_pass()
            self.ack_pass()
            self.stop.wait(poll)

        def presence_loop():
            self.presence_pass()
            self.stop.wait(self.presence_every)

        def heartbeat_loop():
            # 중계기 자신의 대기 — 팀 끊김 탐지기가 본다. 관리자 토큰으로 role:r28 게시판에서 긴 폴링.
            self.team.request("GET", f"/boards/{urllib.parse.quote(bc.url_addr(RELAY_ADDR))}/letters",
                              query={"state": "unread", "reader": RELAY_ADDR, "wait": str(int(wait)), "since": self.hb_cursor()},
                              timeout=self.team.timeout + wait)
            self.stop.wait(0.2)

        def member_loop(m):
            def f():
                if not self.alive.get(m):
                    self.stop.wait(2)
                    return
                self.in_pass(m, wait=wait)
            f.__name__ = f"in:{m}"
            return f

        for fn in [out_loop, presence_loop, heartbeat_loop] + [member_loop(m) for m in self.members]:
            t = threading.Thread(target=guarded(fn), daemon=True, name=getattr(fn, "__name__", "t"))
            t.start()
            ths.append(t)
        return ths

    def hb_cursor(self):
        if not hasattr(self, "_hbc"):
            try:
                r = self.team.request("GET", "/health")
                self._hbc = str((r or {}).get("cursor") or "0")
            except (bc.Unreachable, bc.ApiError):
                self._hbc = "0"
        return self._hbc


def main(argv=None):
    bc.utf8_stdio()
    ap = argparse.ArgumentParser(description="팀 게시판 ↔ 본 게시판 중계기")
    ap.add_argument("--team-url", required=True)
    ap.add_argument("--team-admin-token-file", default=os.environ.get("BOARD_TEAM_ADMIN_TOKEN_FILE"))
    ap.add_argument("--main-url", required=True)
    ap.add_argument("--members-file", required=True, help="팀원 주소 목록(한 줄에 하나, # 주석)")
    ap.add_argument("--main-tokens", default=os.path.join(os.path.expanduser("~"), ".config", "board-mail", "tokens"),
                    help="팀원 주소별 본 게시판 토큰 폴더")
    ap.add_argument("--state-dir", required=True)
    ap.add_argument("--team", default="team")
    ap.add_argument("--poll", type=float, default=2.0, help="나가기 훑기 간격 초")
    ap.add_argument("--wait", type=float, default=25)
    ap.add_argument("--backfill", action="store_true", help="첫 실행 때 본 게시판의 안 읽은 옛 편지도 전달")
    ap.add_argument("--once", action="store_true", help="나가기·ack·들어오기를 한 번씩만 하고 끝(존재 무시)")
    ap.add_argument("--resend-dead", nargs="?", const="429", metavar="사유", help="버린 편지 중 사유에 이 글자가 든 것을 다시 올리고 끝(기본 429). 중계기를 멈춘 뒤 돌린다")
    a = ap.parse_args(argv)
    tok = read_token(a.team_admin_token_file) if a.team_admin_token_file else os.environ.get("BOARD_TEAM_ADMIN_TOKEN", "")
    if not tok:
        log("❌ 팀 관리자 토큰이 없다 (--team-admin-token-file 또는 $BOARD_TEAM_ADMIN_TOKEN)")
        return 2
    try:
        members = read_members(a.members_file)
    except OSError as e:
        log(f"❌ 팀원 목록을 못 읽는다: {e}")
        return 2
    if not members:
        log("❌ 팀원 목록이 비었다")
        return 2
    os.makedirs(a.state_dir, exist_ok=True)
    import fcntl                       # POSIX 전용 — 함수 안에서만
    lk = open(os.path.join(a.state_dir, "team_relay.lock"), "w")
    try:
        fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("❌ 중계기가 이미 돈다")
        return 3
    r = Relay(bc.Client(a.team_url, tok), a.main_url, members, a.main_tokens,
              os.path.join(a.state_dir, f"team_relay.{a.team}.json"), a.team, a.backfill)
    log(f"👀 중계기 시작 — 팀 {a.team_url} ↔ 본 {a.main_url} · 팀원 {len(members)}명")
    try:
        signal.signal(signal.SIGTERM, lambda *_: r.stop.set())
    except ValueError:
        pass
    try:
        if a.resend_dead:
            n, left = r.resend_dead(a.resend_dead)
            log(f"♻️ 다시 올림 {n}통 · 남음 {left}통")
            return 0
        if a.once:
            r.out_pass()
            for m in members:
                r.in_pass(m)
            r.ack_pass()
            return 0
        r.run_threads(a.poll, a.wait)
        while not r.stop.wait(1):
            pass
    except KeyboardInterrupt:
        log("⏹ 인터럽트")
    finally:
        r.stop.set()
        lk.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
