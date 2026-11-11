# -*- coding: utf-8 -*-
"""자체 검토 라운드 1·2 에서 찾은 결함의 회귀 시험 (재시작·중복 깨움·커서 유실 중심).

각 시험 docstring 에 「결함 → 고침」을 적었다.
"""
import json
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import board_common as bc  # noqa: E402
import board_send  # noqa: E402
import board_watch  # noqa: E402
from fake_server import FakeServer  # noqa: E402
from test_client import ME, OTHER, TOK, Base, call, read  # noqa: E402
from test_edges import Bg, Proc, setup_env  # noqa: E402


class Round1Test(Base):
    def test_cursor_ahead_of_server_is_reset(self):
        """R1-1 서버를 백업에서 복원하면 서버 seq 가 내 커서보다 작아져 since=<내 커서> 로는 새 편지를 영영 못 본다
        → 시작·복구 때 /health 의 cursor 와 비교해 내 커서를 버린다(중복은 seen 이 막음)."""
        with FakeServer(TOK) as srv:
            setup_env(srv)
            bc.save_json(bc.state_path(ME), {"cursor": "500", "seen": ["옛편지"]})
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "복원 뒤 새 편지"})
            code, out, err = call(board_watch.main, [ME, "--once"])
        self.assertIn("복원 뒤 새 편지", out)
        self.assertIn("서버가 복원된 듯", err)

    def test_cursor_reset_after_outage(self):
        """R1-1b 감시 도중 서버가 내려갔다가 **복원된 DB 로** 올라와도 새 편지를 본다."""
        with FakeServer(TOK) as srv:
            setup_env(srv)
            for i in range(5):
                srv.store.add(**{"from": OTHER, "to": [ME], "subject": f"옛{i}"})
            call(board_watch.main, [ME])                              # 커서 5
        from fake_server import Store
        store = Store(TOK)                                            # 빈 DB 로 복원
        srv2 = FakeServer(store=store).start()
        try:
            w = Bg([ME, "--server", srv2.url, "--wait", "1", "--interval", "0.1"])
            time.sleep(0.5)
            store.add(id="restored-new-1", **{"from": OTHER}, to=[ME], subject="복원 DB 새 편지")
            code, out, err = w.result(self)
        finally:
            srv2.stop()
        self.assertIn("복원 DB 새 편지", out)

    def test_pending_wake_is_redelivered(self):
        """R1-2 상태 저장(알림 처리) 뒤 출력 전에 죽으면 그 편지는 알린 셈인데 세션은 못 깼다 → 잃음
        → pending 에 적어 두고 출력 뒤 비운다. 다음 감시가 pending 을 보면 그 편지로 다시 깨운다."""
        with FakeServer(TOK) as srv:
            setup_env(srv)
            l, _ = srv.store.add(**{"from": OTHER, "to": [ME], "subject": "죽기 직전 편지"})
            bc.save_json(bc.state_path(ME), {"cursor": "1", "seen": [l["id"]], "pending": [l["id"]]})
            code, out, err = call(board_watch.main, [ME])
            self.assertEqual(code, 0)
            self.assertIn("지난 깨움 다시", out)
            self.assertIn("죽기 직전 편지", out)
            self.assertEqual(bc.load_json(bc.state_path(ME), {})["pending"], [])
            code, out, _ = call(board_watch.main, [ME, "--once"])
            self.assertIn("새 편지 없음", out)

    def test_pending_cleared_after_normal_wake(self):
        """R1-2b 정상 깨움 뒤에는 pending 이 비어 있어 재장전이 같은 편지로 안 깬다."""
        with FakeServer(TOK) as srv:
            setup_env(srv)
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "정상"})
            call(board_watch.main, [ME])
            st = bc.load_json(bc.state_path(ME), {})
        self.assertEqual(st["pending"], [])
        self.assertEqual(len(st["seen"]), 1)

    def test_pending_server_down_still_wakes(self):
        """R1-2c pending 다시 알릴 때 서버가 불통이어도 id(볼트 이름)로 깨운다."""
        os.environ["BOARD_TOKEN"] = "tok-meta"
        bc.save_json(bc.state_path(ME), {"cursor": "1", "seen": ["a:b"], "pending": ["a:b"]})
        code, out, _ = call(board_watch.main, [ME, "--server", "http://127.0.0.1:9", "--timeout", "0.5"])
        self.assertEqual(code, 0)
        self.assertIn("확인하라 — a__b.md", out)

    def test_bell_file_kept_until_wake_saved(self):
        """R1-3 초인종을 읽자마자 지우면 그 사이 죽을 때 초인종을 잃는다 → peek 후 깨움 저장 뒤 지운다."""
        os.makedirs(bc.bell_dir(ME))
        bc.ring(ME, "x.md")
        self.assertEqual([n for _, n in bc.peek_bells(ME)], ["x.md"])
        self.assertEqual([n for _, n in bc.peek_bells(ME)], ["x.md"])          # 아직 남아 있다
        self.assertEqual(bc.take_bells(ME), ["x.md"])
        self.assertEqual(bc.peek_bells(ME), [])

    def test_stale_bell_dropped(self):
        """R1-4 감시가 사라진 주소의 bell 폴더에 쌓인 낡은 초인종이 한참 뒤 헛깨움 → 하루 넘은 것은 버린다."""
        os.makedirs(bc.bell_dir(ME))
        bc.ring(ME, "old.md")
        p = os.path.join(bc.bell_dir(ME), "old.md.ring")
        os.utime(p, (time.time() - 2 * 86400,) * 2)
        self.assertEqual(bc.peek_bells(ME), [])
        self.assertFalse(os.path.exists(p))

    def test_bell_of_seen_letter_dropped_without_wake(self):
        """R1-5 이미 알린 편지의 초인종이 남아 있으면 지우기만 하고 깨우지 않는다."""
        with FakeServer(TOK) as srv:
            setup_env(srv)
            l, _ = srv.store.add(**{"from": OTHER, "to": [ME], "subject": "s"})
            call(board_watch.main, [ME])
            bc.ring(ME, bc.vault_name(l["id"]))
            code, out, _ = call(board_watch.main, [ME, "--once"])
        self.assertIn("새 편지 없음", out)
        self.assertEqual([n for n in os.listdir(bc.bell_dir(ME)) if n.endswith(".ring")], [])

    def test_colon_id_bell_and_board_wake_once(self):
        """R1-6 id 에 `:` 가 있으면 초인종 파일명은 `__` 꼴 — 같은 편지인데 두 통으로 세던 것 → key() 로 맞춤."""
        with FakeServer(TOK) as srv:
            setup_env(srv)
            call(board_watch.main, [ME, "--once"])
            w = Bg([ME])
            time.sleep(0.3)
            bc.ring(ME, "261105-1_role:x_1.md".replace(":", "__"))
            srv.store.add(id="261105-1_role:x_1", **{"from": OTHER}, to=[ME], subject="콜론")
            code, out, _ = w.result(self)
        self.assertIn("새 편지 1통", out)
        self.assertIn("확인하라 — 261105-1_role__x_1.md", out)
        self.assertEqual(out.count("확인하라"), 1)

    def test_lock_is_per_address_not_per_state_file(self):
        """R1-7 --state 를 달리하면 같은 주소 감시가 둘 떠서 이중 깨움 → 잠금은 주소 기준."""
        with FakeServer(TOK) as srv:
            env = dict(os.environ, BOARD_URL=srv.url, BOARD_TOKEN="tok-meta")
            a = Proc([ME, "--state", os.path.join(self.tmp, "a.json")], env)
            time.sleep(1.0)
            b = Proc([ME, "--state", os.path.join(self.tmp, "b.json")], env)
            code_b, out_b, _ = b.result()
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "x"})
            a.result()
        self.assertEqual(code_b, 3)

    def test_server_rejecting_wait_falls_back_to_short_poll(self):
        """R1-8 wait 를 모르는(400 주는) 서버면 감시가 400 반복 → 짧은 폴링으로 바꾼다."""
        with FakeServer(TOK) as srv:
            setup_env(srv)
            srv.store.reject_wait = True
            call(board_watch.main, [ME, "--once"])
            w = Bg([ME, "--interval", "0.1"])
            time.sleep(0.5)
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "짧은 폴링으로"})
            code, out, err = w.result(self)
        self.assertIn("짧은 폴링으로", out)
        self.assertIn("wait 를 거절", err)
        self.assertNotIn("--wait", out)                               # 재장전 안내는 기본값 그대로

    def test_rearm_hint_quotes_paths_with_spaces(self):
        """R1-9 iCloud 볼트(`Mobile Documents`) 경로에 빈칸 → 재장전 명령을 붙여 넣으면 깨진다 → 따옴표."""
        with FakeServer(TOK) as srv:
            setup_env(srv)
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "x"})
            ipy = os.path.join(self.tmp, "Mobile Documents", "inbox.py")
            code, out, _ = call(board_watch.main, [ME, "--inbox-py", ipy])
        self.assertIn(f"--inbox-py '{ipy}'", out)


class Round2Test(Base):
    def test_restart_mid_wake_sequence_no_duplicate(self):
        """R2-1 깨움 → 재장전 → 깨움을 여러 번 돌려도 편지마다 정확히 한 번 깬다."""
        with FakeServer(TOK) as srv:
            setup_env(srv)
            seen = []
            for i in range(5):
                srv.store.add(**{"from": OTHER, "to": [ME], "subject": f"순번{i}"})
                code, out, _ = call(board_watch.main, [ME, "--wait", "1"])
                self.assertEqual(code, 0)
                self.assertIn(f"순번{i}", out)
                self.assertEqual(out.count("확인하라"), 1)
                seen.append(out)
            self.assertIn("새 편지 없음", call(board_watch.main, [ME, "--once"])[1])

    def test_state_file_deleted_recovers_unread_only(self):
        """R2-2 상태 파일을 통째로 잃으면(커서·seen 유실) 안 읽은 편지로만 한 번 깬다 — ack 한 것은 안 깬다."""
        with FakeServer(TOK) as srv:
            setup_env(srv)
            a, _ = srv.store.add(**{"from": OTHER, "to": [ME], "subject": "읽음"})
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "안읽음"})
            srv.store.acked[(a["id"], ME)] = "t"
            call(board_watch.main, [ME])
            os.remove(bc.state_path(ME))
            code, out, _ = call(board_watch.main, [ME])
            self.assertIn("안읽음", out)
            self.assertIn("새 편지 1통", out)
            self.assertIn("새 편지 없음", call(board_watch.main, [ME, "--once"])[1])

    def test_corrupt_state_file_treated_as_fresh(self):
        """R2-3 상태 파일이 깨지면(디스크 꽉 참 등) 죽지 않고 처음 실행처럼 동작한다."""
        with FakeServer(TOK) as srv:
            setup_env(srv)
            os.makedirs(os.path.dirname(bc.state_path(ME)), exist_ok=True)
            with open(bc.state_path(ME), "w") as fh:
                fh.write("{깨짐")
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "깨진 뒤"})
            code, out, _ = call(board_watch.main, [ME])
        self.assertEqual(code, 0)
        self.assertIn("깨진 뒤", out)
        self.assertIsInstance(bc.load_json(bc.state_path(ME), None), dict)

    def test_letter_arriving_during_page_walk_not_lost(self):
        """R2-4 쪽을 넘기는 사이 새 편지가 와도 다음 폴링에서 받는다(커서는 받은 마지막 seq 까지만)."""
        with FakeServer(TOK) as srv:
            setup_env(srv)
            srv.store.page_max = 3
            for i in range(7):
                srv.store.add(**{"from": OTHER, "to": [ME], "subject": f"p{i}"})
            code, out, _ = call(board_watch.main, [ME])
            self.assertIn("새 편지 7통", out)
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "뒤늦게"})
            code, out, _ = call(board_watch.main, [ME, "--once"])
            self.assertIn("뒤늦게", out)
            self.assertIn("새 편지 1통", out)

    def test_own_letter_to_self_wakes(self):
        """R2-5 내가 나를 to 로 넣은 편지(메모)는 inbox.py 처럼 깨운다."""
        with FakeServer(TOK) as srv:
            setup_env(srv)
            srv.store.add(**{"from": ME, "to": [ME], "subject": "나에게"})
            self.assertIn("나에게", call(board_watch.main, [ME, "--once"])[1])

    def test_wake_output_order_saved_before_print(self):
        """R2-6 깨움 출력 시점에는 상태가 이미 저장돼 있다(출력 도중 죽어도 pending 으로 다시 알림)."""
        with FakeServer(TOK) as srv:
            setup_env(srv)
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "순서"})
            snap = {}
            orig = board_watch.wake

            def spy(a, letters, source, bells=(), **kw):
                snap.update(bc.load_json(bc.state_path(ME), {}))
                return orig(a, letters, source, bells, **kw)
            board_watch.wake = spy
            try:
                call(board_watch.main, [ME])
            finally:
                board_watch.wake = orig
        self.assertEqual(len(snap["seen"]), 1)
        self.assertEqual(snap["pending"], snap["seen"])

    def test_send_retry_after_failure_same_id(self):
        """R2-7 서버 불통으로 실패한 편지를 복구 뒤 다시 보내면 같은 id(파일에 적혀 있음) → 한 통."""
        p = self.write("l.md", "---\nfrom: role:lead\nto: role:coordinator\n---\n\n# 재시도\n")
        os.environ["BOARD_TOKEN"] = "tok-infra"
        self.assertEqual(call(board_send.main, [p, "--server", "http://127.0.0.1:9", "--no-ring"])[0], 1)
        lid = [l for l in read(p).splitlines() if l.startswith("id: ")][0][4:]
        with FakeServer(TOK) as srv:
            for _ in range(2):
                self.assertEqual(call(board_send.main, [p, "--server", srv.url, "--no-ring"])[0], 0)
            self.assertEqual([l["id"] for l in srv.store.letters], [lid])

    def test_latency_rows_for_bell_wake(self):
        """R2-8 초인종 깨움도 지연 기록에 남는다(latency_ms 는 null — 생성 시각을 모름)."""
        os.environ["BOARD_TOKEN"] = "tok-meta"
        os.makedirs(bc.bell_dir(ME))
        bc.ring(ME, "v.md")
        call(board_watch.main, [ME, "--server", "http://127.0.0.1:9", "--timeout", "0.3", "--interval", "0.1"])
        with open(bc.latency_log_path(), encoding="utf-8") as fh:
            row = json.loads(fh.readline())
        self.assertEqual(row["id"], "v")
        self.assertIsNone(row["latency_ms"])
        self.assertIn("초인종", row["source"])


if __name__ == "__main__":
    unittest.main()
