# -*- coding: utf-8 -*-
"""깨우기 필터(--wake)와 상시 감시(--stream) 시험 (팀장 지시 261111)."""
import os
import subprocess
import sys
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import board_common as bc  # noqa: E402
import board_watch  # noqa: E402
from fake_server import FakeServer  # noqa: E402
from test_client import ME, OTHER, TOK, Base, call  # noqa: E402
from test_edges import Bg, Proc, setup_env  # noqa: E402


class WakeFilterTest(Base):
    def test_cc_broadcast_low_do_not_wake_direct_and_high_do(self):
        with FakeServer(TOK) as srv:
            setup_env(srv)
            call(board_watch.main, [ME, "--once", "--baseline"])
            srv.store.add(**{"from": OTHER, "to": ["role:z"], "cc": [ME], "subject": "참조", "impact": "medium"})
            srv.store.add(**{"from": OTHER, "to": ["all"], "subject": "방송", "impact": "medium"})
            code, out, _ = call(board_watch.main, [ME, "--once"])
            self.assertIn("새 편지 없음", out)                  # 아무것도 깨우지 않음
            self.assertIn("쌓아 둔 알림 2통", out)
            held = bc.load_json(bc.state_path(ME), {})["held"]
            self.assertEqual({h["subject"] for h in held}, {"참조", "방송"})
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "직접", "impact": "low"})
            code, out, _ = call(board_watch.main, [ME])
            self.assertIn("새 편지 1통", out)
            self.assertIn("직접", out)
            self.assertIn("함께 쌓인 알림 2통", out)             # 다음에 깰 때 목록으로 함께
            self.assertIn("참조", out)
            self.assertIn("방송", out)
            self.assertEqual(bc.load_json(bc.state_path(ME), {})["held"], [])   # 보여 줬으니 비움
            # 같은 편지로 다시 깨지 않는다
            self.assertIn("새 편지 없음", call(board_watch.main, [ME, "--once"])[1])

    def test_high_broadcast_wakes(self):
        with FakeServer(TOK) as srv:
            setup_env(srv)
            call(board_watch.main, [ME, "--once", "--baseline"])
            srv.store.add(**{"from": OTHER, "to": ["all"], "subject": "긴급방송", "impact": "high"})
            code, out, _ = call(board_watch.main, [ME])
            self.assertIn("긴급방송", out)
            self.assertIn("새 편지 1통", out)

    def test_wake_all_restores_old_behavior(self):
        with FakeServer(TOK) as srv:
            setup_env(srv)
            call(board_watch.main, [ME, "--once", "--baseline"])
            srv.store.add(**{"from": OTHER, "to": ["all"], "subject": "방송", "impact": "low"})
            code, out, _ = call(board_watch.main, [ME, "--wake", "all"])
            self.assertIn("방송", out)
            self.assertIn("--wake all", out)                   # 재장전 안내에 옵션 유지

    def test_waits_through_held_then_wakes_on_direct(self):
        """쌓을 편지만 와도 감시는 끝나지 않고 계속 기다린다 — 직접 편지가 오면 그때 깨운다."""
        with FakeServer(TOK) as srv:
            setup_env(srv)
            call(board_watch.main, [ME, "--once", "--baseline"])
            w = Bg([ME, "--wait", "1"])
            time.sleep(0.6)
            srv.store.add(**{"from": OTHER, "to": ["all"], "subject": "조용히", "impact": "low"})
            time.sleep(1.5)
            self.assertTrue(w.t.is_alive(), "쌓을 편지에 깨면 안 된다")
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "깨워라", "impact": "low"})
            code, out, _ = w.result(tc=self)
        self.assertEqual(code, 0)
        self.assertIn("깨워라", out)
        self.assertIn("조용히", out)
        self.assertIn("함께 쌓인 알림 1통", out)


class StreamTest(Base):
    def test_stream_stays_alive_and_prints_per_wake(self):
        with FakeServer(TOK) as srv:
            env = dict(os.environ, BOARD_URL=srv.url, BOARD_TOKEN="tok-meta")
            os.environ.update(BOARD_URL=srv.url, BOARD_TOKEN="tok-meta")
            call(board_watch.main, [ME, "--once", "--baseline"])
            p = subprocess.Popen([sys.executable, os.path.join(os.path.dirname(HERE), "board_watch.py"),
                                  ME, "--stream", "--wait", "1"], env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
            lines = []
            threading.Thread(target=lambda: [lines.append(x) for x in p.stdout], daemon=True).start()
            try:
                time.sleep(1.0)
                self.assertEqual(lines, [])                     # 조용할 땐 stdout 에 아무것도 없다(이벤트 없음)
                srv.store.add(**{"from": OTHER, "to": [ME], "subject": "첫째", "impact": "low"})
                for _ in range(40):
                    if any("첫째" in x for x in lines):
                        break
                    time.sleep(0.1)
                self.assertTrue(any("첫째" in x for x in lines), lines)
                self.assertIsNone(p.poll(), "깨운 뒤에도 프로세스가 살아 있어야 한다")
                self.assertFalse(any("재장전" in x for x in lines))
                n = len(lines)
                srv.store.add(**{"from": OTHER, "to": ["all"], "subject": "방송무시", "impact": "low"})
                srv.store.add(**{"from": OTHER, "to": [ME], "subject": "둘째", "impact": "high"})
                for _ in range(40):
                    if any("둘째" in x for x in lines[n:]):
                        break
                    time.sleep(0.1)
                tail = "".join(lines[n:])
                self.assertIn("둘째", tail)
                self.assertIn("방송무시", tail)                  # 쌓인 알림으로 함께 보임
                self.assertIn("함께 쌓인 알림 1통", tail)
                self.assertIsNone(p.poll())
                self.assertEqual(sum("첫째" in x for x in lines), 1)   # 중복 깨움 없음
            finally:
                p.terminate()
                p.wait(5)

    def test_stream_refuses_second_watcher(self):
        with FakeServer(TOK) as srv:
            env = dict(os.environ, BOARD_URL=srv.url, BOARD_TOKEN="tok-meta")
            os.environ.update(BOARD_URL=srv.url, BOARD_TOKEN="tok-meta")
            call(board_watch.main, [ME, "--once", "--baseline"])
            a = subprocess.Popen([sys.executable, os.path.join(os.path.dirname(HERE), "board_watch.py"),
                                  ME, "--stream", "--wait", "1"], env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                time.sleep(1.0)
                code, out, _ = Proc([ME, "--stream"], env).result()
                self.assertEqual(code, 3)
            finally:
                a.terminate()
                a.wait(5)

    def test_stream_with_once_is_error(self):
        code, _, err = call(board_watch.main, [ME, "--stream", "--once"])
        self.assertEqual(code, 2)

    def test_stream_dies_loudly_on_auth_error(self):
        """토큰이 거절되면 조용히 계속하지 않고 끝난다(Monitor 가 종료 알림을 준다)."""
        with FakeServer(TOK) as srv:
            os.environ.update(BOARD_URL=srv.url, BOARD_TOKEN="틀린토큰")
            code, out, err = call(board_watch.main, [ME, "--stream", "--wait", "1"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
