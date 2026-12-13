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
