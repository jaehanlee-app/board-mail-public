# -*- coding: utf-8 -*-
"""우편 배달부 시험 — 가짜 게시판 서버 + 가짜 세션 등록부 + 진짜 유닉스 소켓(받은 줄을 모은다)."""
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import board_common as bc  # noqa: E402
import courier_hook  # noqa: E402
import mail_courier as mc  # noqa: E402
from fake_server import FakeServer  # noqa: E402
from test_client import ME, OTHER, TOK, Base, call  # noqa: E402


class Inbox:
    """세션 우편함 흉내 — 한 연결에서 받은 줄을 모은다."""

    def __init__(self, path):
        self.path, self.lines, self.conns = path, [], 0
        self.srv = socket.socket(socket.AF_UNIX)
        self.srv.bind(path)
        self.srv.listen(8)
        self.stop = False
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while not self.stop:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            self.conns += 1
            buf = b""
            c.settimeout(1)
            try:
                while True:
                    d = c.recv(65536)
                    if not d:
                        break
                    buf += d
            except OSError:
                pass
            c.close()
            self.lines.append([json.loads(x) for x in buf.decode().splitlines() if x.strip()])

    def close(self):
        self.stop = True
        self.srv.close()


class CourierBase(Base):
    def setUp(self):
        super().setUp()
        self.reg = os.path.join(self.tmp, "sessions")
        os.makedirs(self.reg)
        self.sockdir = tempfile.mkdtemp(dir="/tmp", prefix="cc")
        self.addCleanup(shutil.rmtree, self.sockdir, True)
        self.inboxes = []
        self.srv = FakeServer(TOK)
        self.srv.__enter__()
        self.addCleanup(self.srv.__exit__, None, None, None)
        os.environ["BOARD_URL"] = self.srv.url
        for tok, addr in TOK.items():
            self.write(f"cfg/tokens/{bc.url_addr(addr)}", tok)

    def tearDown(self):
        for i in self.inboxes:
            i.close()
        super().tearDown()

    def session(self, name, pid=None, sid="sid-1", status="idle", listen=True, token="peer-secret"):
        pid = pid or os.getpid()
        path = os.path.join(self.sockdir, f"{pid}.sock")
        if listen:
            box = Inbox(path)
            self.inboxes.append(box)
        else:
            box = None
        self.write(f"sessions/{pid}.json", json.dumps({
            "pid": pid, "sessionId": sid, "name": name, "messagingSocketPath": path,
            "status": status, "procStart": "T", "cwd": "/x"}))
        self.write(f"sessions/{pid}.deadbeef.key", json.dumps({"peerToken": token, "procStart": "T"}))
        return box

    def args(self, **kw):
        ns = type("A", (), {"server": None, "sessions": self.reg, "remind": mc.REMIND, "dry_run": False})()
        for k, v in kw.items():
            setattr(ns, k, v)
        return ns

    def mail(self, **kw):
        kw.setdefault("frm", OTHER)
        kw.setdefault("to", [ME])
        kw["from"] = kw.pop("frm")
        l, _ = self.srv.store.add(**kw)
        return l


class DeliverTest(CourierBase):
    def test_direct_letter_is_delivered_with_auth_and_message(self):
        box = self.session(ME)
        l = self.mail(subject="배정: 시험", impact="medium")
        n, errs = mc.sweep(self.args(), now=1000)
        self.assertEqual((n, errs), (1, 0))
        import time
        time.sleep(0.3)
        got = box.lines[0]
        self.assertEqual(got[0], {"type": "auth", "token": "peer-secret"})
        self.assertEqual(got[1]["type"], "user")
        text = got[1]["message"]["content"]
        self.assertIn(l["id"], text)
        self.assertIn("배정: 시험", text)
        self.assertIn(ME, text)

    def test_not_resent_until_remind_then_capped(self):
        box = self.session(ME)
        self.mail(subject="a")
        a = self.args(remind=100)
        self.assertEqual(mc.sweep(a, now=1000)[0], 1)
        self.assertEqual(mc.sweep(a, now=1050)[0], 0)          # 아직 이르다
        self.assertEqual(mc.sweep(a, now=1101)[0], 1)          # 다시 알림
        for t in (1300, 1500):
            mc.sweep(a, now=t)
        self.assertEqual(mc.sweep(a, now=2000)[0], 0)          # 상한 MAX_REMIND 뒤엔 그만
        self.assertEqual(len(self.state()[ME]["sent"]), 1)

    def test_new_session_id_gets_it_again(self):
        self.session(ME, sid="s1")
        self.mail(subject="a")
        a = self.args()
        self.assertEqual(mc.sweep(a, now=1000)[0], 1)
        self.session(ME, sid="s2", listen=False)               # 재시작(같은 소켓 경로)
        self.assertEqual(mc.sweep(a, now=1001)[0], 1)

    def test_acked_letter_clears_and_is_not_resent(self):
        self.session(ME)
        l = self.mail(subject="a")
        a = self.args(remind=0)
        mc.sweep(a, now=1000)
        bc.Client(None, "tok-meta").ack(l["id"])
        self.assertEqual(mc.sweep(a, now=2000)[0], 0)
        self.assertEqual(self.state()[ME]["sent"], {})

    def test_broadcast_low_is_skipped_but_high_broadcast_is_sent(self):
        self.session(ME)
        self.mail(to=["all"], subject="low", impact="low", cc=[ME])
        self.assertEqual(mc.sweep(self.args(), now=1000)[0], 0)
        self.mail(to=["all"], subject="hi", impact="high", cc=[ME])
        self.assertEqual(mc.sweep(self.args(), now=1001)[0], 1)

    def test_failure_and_cap_are_logged_for_counting(self):
        import contextlib, io
        self.session(ME, listen=False)
        self.mail(subject="a")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            mc.sweep(self.args(), now=1000)
        self.assertIn("⚠ 배달실패 " + ME, buf.getvalue())     # 실패는 세어 볼 수 있게 한 줄씩 남는다
        for f in os.listdir(self.reg):
            os.remove(os.path.join(self.reg, f))
        self.session(ME)
        a = self.args(remind=100)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            for t in (2000, 2101, 2202, 2303, 2404):
                mc.sweep(a, now=t)
        self.assertEqual(buf.getvalue().count("⏹ " + ME), 1)    # 상한에 닿은 편지는 딱 한 번 찍힌다
        self.assertEqual(buf.getvalue().count("📬 " + ME), mc.MAX_REMIND)

    def test_name_with_device_suffix_and_label(self):
        self.assertEqual(mc.address_of("role:coordinator@dev1 · 상위정책", lambda a: a == "role:coordinator"), "role:coordinator")
        self.assertEqual(mc.address_of("role:coordinator · 상위정책", lambda a: True), "role:coordinator")
        self.assertIsNone(mc.address_of("untitled session", lambda a: True))
        self.assertIsNone(mc.address_of("role:nobody", lambda a: False))

    def test_dead_pid_and_no_listener_do_not_crash(self):
        self.session(ME, pid=999999)                            # 없는 pid
        self.mail(subject="a")
        self.assertEqual(mc.sweep(self.args(), now=1000), (0, 0))
        for f in os.listdir(self.reg):
            os.remove(os.path.join(self.reg, f))
        self.session(ME, listen=False)                           # 소켓 파일 없음
        n, errs = mc.sweep(self.args(), now=1001)
        self.assertEqual((n, errs), (0, 1))
        self.assertEqual(self.state(), {})                       # 실패는 기록하지 않는다 → 다음 바퀴에 다시

    def test_key_with_other_procstart_is_ignored(self):
        box = self.session(ME)
        self.write(f"sessions/{os.getpid()}.deadbeef.key", json.dumps({"peerToken": "old", "procStart": "OTHER"}))
        s = mc.read_registry(self.reg)[0]
        self.assertIsNone(s["token"])

    def test_dry_run_sends_nothing(self):
        box = self.session(ME)
        self.mail(subject="a")
        code, out, _ = call(lambda x: mc.main(x), ["--sessions", self.reg, "--once", "--dry-run"])
        self.assertEqual(code, 0)
        self.assertIn("(시험)", out)
        self.assertEqual(box.conns, 0)

    def test_old_unread_letters_are_not_pushed(self):
        self.session(ME)
        self.mail(subject="묵은 것", impact="high", created_at="2026-09-09T10:00:00+09:00")
        self.assertEqual(mc.sweep(self.args(max_age=3), now=1796468111)[0], 0)      # 2026-12-05 무렵
        self.mail(subject="새것", impact="high", created_at="2026-12-05T10:00:00+09:00")
        self.assertEqual(mc.sweep(self.args(max_age=3), now=1796468111)[0], 1)

    def test_only_limits_delivery(self):
        a = self.session(ME, pid=os.getpid())
        self.mail(subject="x")
        self.assertEqual(mc.sweep(self.args(only=[OTHER]), now=1000)[0], 0)
        self.assertEqual(mc.sweep(self.args(only=[ME]), now=1001)[0], 1)

    def test_list(self):
        self.session(ME)
        code, out, _ = call(mc.main, ["--sessions", self.reg, "--list"])
        self.assertIn(ME, out)
        self.assertIn("인증키 있음", out)
        self.assertNotIn("peer-secret", out)

    def state(self):
        return bc.load_json(mc.state_file(), {})


class ChainLabelTest(CourierBase):
    def test_notice_line_shows_label_and_rejection_text_only_when_not_fit(self):
        base = {"id": "x1", "impact": "high", "from": "proj:a", "subject": "지시"}
        ok = mc.compose(ME, [dict(base, chain_label="적합")])
        self.assertNotIn("🚫", ok)
        bad = mc.compose(ME, [dict(base, chain_label="부적합")])
        self.assertIn("🚫부적합", bad)
        self.assertIn("실행하지 말고 보낸 쪽에 거절", bad)
        per_addr = mc.compose(ME, [dict(base, chain={ME: "부적합"})])    # 주소별 표로 와도 읽는 주소 기준
        self.assertIn("🚫부적합", per_addr)
        tail = mc.compose(ME, [dict(base, chain={ME + "@dev1": "부적합"})])   # 키는 꼬리 있는 주소
        self.assertIn("🚫부적합", tail)
        permit = mc.compose(ME, [dict(base, chain_label="허가:vast.ai")])
        self.assertIn("[허가:vast.ai]", permit)
        self.assertNotIn("실행하지 말고", permit)
        self.assertNotIn("🚫", mc.compose(ME, [base]))                  # 라벨 없는 옛 서버

    def test_inbox_show_prints_label(self):
        import board_inbox
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            board_inbox.show({"id": "x1", "from": "proj:a", "to": [ME], "subject": "s", "body_md": "b", "chain_label": "부적합"})
        out = buf.getvalue()
        self.assertIn("지휘계통 : 부적합", out)
        self.assertIn("실행하지 말고", out)


class DormantTest(CourierBase):
    """프로세스가 내려간 세션(앱 세션 메타만 있음) → 깨움 요청 목록 한 통(role:lead), 하루 1회."""

    def app(self, title, sid="local_abc", archived=False, last=1):
        d = os.path.join(self.tmp, "app", "x", "y")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{sid}.json"), "w", encoding="utf-8") as fh:
            json.dump({"sessionId": sid, "title": title, "isArchived": archived, "lastActivityAt": last}, fh)
        return os.path.join(self.tmp, "app")

    def args2(self, appdir, **kw):
        kw.setdefault("app_sessions", appdir)
        kw.setdefault("sender", OTHER)
        kw.setdefault("wake_to", "role:wake")
        return self.args(**kw)

    def wake_letters(self):
        return [l for l in self.srv.store.letters if l["to"] == ["role:wake"]]

    def test_dormant_session_with_old_unread_is_listed_once_a_day(self):
        appdir = self.app(f"{ME} · 시험")
        l = self.mail(subject="배정", impact="medium")
        a = self.args2(appdir)
        now = time.time()
        mc.sweep(a, now=now)
        self.assertEqual(self.wake_letters(), [])                  # 편지가 1시간 안 됐다
        mc.sweep(a, now=now + 3700)
        got = self.wake_letters()
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["impact"], "high")
        self.assertIn(ME, got[0]["body_md"])
        self.assertIn("local_abc", got[0]["body_md"])
        self.assertIn(l["id"], got[0]["body_md"])
        mc.sweep(a, now=now + 3800)
        mc.sweep(a, now=now + 80000)
        self.assertEqual(len(self.wake_letters()), 1)              # 하루 안엔 다시 안 보낸다
        mc.sweep(a, now=now + 3700 + 86500)
        self.assertEqual(len(self.wake_letters()), 2)              # 하루 지나면 한 번 더(아직 안 읽혔다)

    def test_broadcast_only_unread_does_not_wake_dormant(self):
        self.mail(subject="방송", impact="high", to=["all"])
        mc.sweep(self.args2(self.app(f"{ME} · 시험")), now=time.time() + 7200)
        self.assertEqual(self.wake_letters(), [])

    def test_live_or_archived_or_unknown_sessions_are_not_listed(self):
        self.mail(subject="배정")
        now = time.time() + 7200
        self.session(ME)                                           # 살아 있는 세션 → 소켓으로 간다
        mc.sweep(self.args2(self.app(f"{ME} · 시험")), now=now)
        self.assertEqual(self.wake_letters(), [])
        for f in os.listdir(self.reg):
            os.remove(os.path.join(self.reg, f))
        mc.sweep(self.args2(self.app(f"{ME} · 시험", archived=True)), now=now)   # 보관된 세션
        self.assertEqual(self.wake_letters(), [])
        mc.sweep(self.args2(os.path.join(self.tmp, "nope")), now=now)          # 앱 폴더 없음 → 꺼짐
        self.assertEqual(self.wake_letters(), [])

    def test_bridge_route_address_is_skipped_while_bridge_runs(self):
        import fcntl
        self.mail(subject="배정")
        cfg = os.path.join(self.tmp, "bridge.json")
        with open(cfg, "w", encoding="utf-8") as fh:
            json.dump({"routes": [{"address": ME}]}, fh)
        state = os.path.join(bc.config_dir(), "state")
        os.makedirs(state, exist_ok=True)
        a = self.args2(self.app(f"{ME} · 시험"), bridge_config=cfg)
        now = time.time() + 7200
        with open(os.path.join(state, "codex-bridge.lock"), "a") as holder:
            fcntl.flock(holder, fcntl.LOCK_EX)                       # 브리지가 도는 척
            mc.sweep(a, now=now)
        self.assertEqual(self.wake_letters(), [])                    # 브리지 주소 → 옛 세션 안 깨운다
        mc.sweep(a, now=now + 10)                                    # 브리지가 죽으면 옛 판정대로 목록
        self.assertEqual(len(self.wake_letters()), 1)

    def test_no_unread_means_no_listing(self):
        mc.sweep(self.args2(self.app(f"{ME} · 시험")), now=time.time() + 7200)
        self.assertEqual(self.wake_letters(), [])


class HookTest(CourierBase):
    def run_hook(self, mode, data):
        fn = {"start": courier_hook.start, "stop": courier_hook.stop}[mode]
        return fn(data, directory=self.reg)

    def test_stop_blocks_once_per_letter(self):
        self.session(ME, sid="s1")
        self.mail(subject="a")
        first = self.run_hook("stop", {"session_id": "s1"})
        self.assertEqual(first["decision"], "block")
        self.assertIn("안 읽은 편지 1통", first["reason"])
        self.assertIsNone(self.run_hook("stop", {"session_id": "s1"}))      # 같은 편지로는 두 번 막지 않는다
        self.mail(subject="b")
        self.assertEqual(self.run_hook("stop", {"session_id": "s1"})["decision"], "block")

    def test_stop_hook_active_and_unknown_session_pass(self):
        self.session(ME, sid="s1")
        self.mail(subject="a")
        self.assertIsNone(self.run_hook("stop", {"session_id": "s1", "stop_hook_active": True}))
        self.assertIsNone(self.run_hook("stop", {"session_id": "nope"}))

    def test_stop_passes_when_server_down(self):
        self.session(ME, sid="s1")
        self.mail(subject="a")
        os.environ["BOARD_URL"] = "http://127.0.0.1:9"
        self.assertIsNone(self.run_hook("stop", {"session_id": "s1"}))

    def test_start_adds_context(self):
        self.session(ME, sid="s1")
        self.assertIsNone(self.run_hook("start", {"session_id": "s1"}))
        self.mail(subject="배정")
        out = self.run_hook("start", {"session_id": "s1", "source": "compact"})
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertIn("배정", out["hookSpecificOutput"]["additionalContext"])

    def test_main_never_raises_and_prints_json(self):
        self.session(ME, sid="s1")
        self.mail(subject="a")
        os.environ["CLAUDE_SESSIONS_DIR"] = self.reg
        self.addCleanup(os.environ.pop, "CLAUDE_SESSIONS_DIR", None)
        buf = io.StringIO()
        old = sys.stdout
        sys.stdout = buf
        try:
            code = courier_hook.main(["stop"], stdin=io.StringIO(json.dumps({"session_id": "s1"})))
            bad = courier_hook.main(["stop"], stdin=io.StringIO("not json"))
        finally:
            sys.stdout = old
        self.assertEqual((code, bad), (0, 0))
        self.assertEqual(json.loads(buf.getvalue())["decision"], "block")


if __name__ == "__main__":
    unittest.main()
