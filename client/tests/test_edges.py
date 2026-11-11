# -*- coding: utf-8 -*-
"""경계 시험 — 서버 재시작·토큰 오류·느린 응답·대량 1000통·동시 감시·초인종·지연 기록·inbox.py 꼴 대조.

가짜 서버(fake_server.py)로 돌린다. 실제 서버 시험은 test_real_server.py.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import board_common as bc  # noqa: E402
import board_inbox  # noqa: E402
import board_send  # noqa: E402
import board_watch  # noqa: E402
from fake_server import FakeServer, Store  # noqa: E402
from test_client import ME, OTHER, TOK, Base, call, free_port  # noqa: E402

REF_INBOX = os.path.join(os.path.dirname(os.path.dirname(HERE)), "reference", "inbox.py")


class Bg:
    """감시를 스레드로 돌린다(같은 프로세스 — stdout 가로채기는 한 번에 하나)."""

    def __init__(self, argv):
        self.box = {}
        self.t = threading.Thread(target=lambda: self.box.update(r=call(board_watch.main, argv)), daemon=True)
        self.t.start()

    def result(self, tc, timeout=15):
        self.t.join(timeout)
        tc.assertFalse(self.t.is_alive(), "감시가 끝나지 않았다")
        return self.box["r"]


class Proc:
    """감시를 진짜 프로세스로 — 동시 감시 시험용."""

    def __init__(self, argv, env):
        self.p = subprocess.Popen([sys.executable, os.path.join(os.path.dirname(HERE), "board_watch.py")] + argv,
                                  env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def result(self, timeout=15):
        out, err = self.p.communicate(timeout=timeout)
        return self.p.returncode, out.decode("utf-8"), err.decode("utf-8")


def setup_env(srv, token="tok-meta"):
    os.environ["BOARD_URL"] = srv.url
    os.environ["BOARD_TOKEN"] = token


# ── 서버 재시작 · 토큰 · 느린 응답 ─────────────────────────────────────────────
class ServerEdgeTest(Base):
    def test_server_restart_mid_long_poll(self):
        store = Store(TOK)
        srv = FakeServer(store=store).start()
        port = srv.port
        setup_env(srv)
        store.add(**{"from": OTHER, "to": [ME], "subject": "재시작 전"})
        call(board_watch.main, [ME, "--once"])                       # 알림 1 (상태 저장)
        w = Bg([ME, "--wait", "2", "--interval", "0.1", "--timeout", "1"])
        time.sleep(0.5)
        srv.stop()                                                   # 긴 폴링 도중 서버 내림
        time.sleep(0.6)
        srv = FakeServer(store=store, port=port).start()             # 같은 DB 로 다시 올림
        try:
            time.sleep(0.4)
            store.add(**{"from": OTHER, "to": [ME], "subject": "재시작 뒤"})
            code, out, err = w.result(self)
        finally:
            srv.stop()
        self.assertEqual(code, 0)
        self.assertIn("재시작 뒤", out)
        self.assertNotIn("재시작 전", out)                           # 중복 없음
        self.assertIn("새 편지 1통", out)

    def test_token_revoked_while_watching(self):
        with FakeServer(TOK) as srv:
            setup_env(srv)
            w = Bg([ME, "--wait", "1", "--interval", "0.1"])
            time.sleep(0.4)
            del srv.store.tokens["tok-meta"]                         # 폐기
            code, out, err = w.result(self)
        self.assertEqual(code, 2)
        self.assertIn("인증 거절(401)", err)

    def test_non_ascii_token_is_401_not_crash(self):
        """잘못 붙여 넣은 한글 섞인 토큰 → UnicodeEncodeError 로 죽지 않고 인증 오류(코드 2) (통합 F 발견)."""
        with FakeServer(TOK) as srv:
            setup_env(srv, "토큰-붙여넣기")
            code, _, err = call(board_watch.main, [ME, "--once"])
        self.assertEqual(code, 2)
        self.assertIn("인증 거절(401)", err)

    def test_wrong_token_everywhere(self):
        with FakeServer(TOK) as srv:
            setup_env(srv, "nope")
            self.assertEqual(call(board_watch.main, [ME, "--once"])[0], 2)
            self.assertEqual(call(board_inbox.main, [ME])[0], 2)
            p = self.write("l.md", "---\nfrom: role:coordinator\nto: role:x\n---\n\n# t\n")
            self.assertEqual(call(board_send.main, [p, "--no-ring"])[0], 2)

    def test_slow_server_times_out_then_recovers(self):
        with FakeServer(TOK) as srv:
            setup_env(srv)
            srv.store.delay = 1.0
            w = Bg([ME, "--wait", "0", "--interval", "0.05", "--timeout", "0.3", "--fail-limit", "99"])
            time.sleep(1.2)
            srv.store.delay = 0
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "느린 뒤"})
            code, out, err = w.result(self)
        self.assertEqual(code, 0)
        self.assertIn("느린 뒤", out)
        self.assertIn("서버 불통 1/99", err)
        self.assertIn("timed out", err)

    def test_slow_but_within_timeout_is_fine(self):
        with FakeServer(TOK) as srv:
            setup_env(srv)
            srv.store.delay = 0.3
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "느림"})
            code, out, err = call(board_watch.main, [ME, "--once", "--timeout", "2"])
        self.assertIn("느림", out)
        self.assertNotIn("불통", err)

    def test_long_poll_is_used_and_returns_fast(self):
        with FakeServer(TOK) as srv:
            setup_env(srv)
            call(board_watch.main, [ME, "--once"])                   # 상태 만들기
            w = Bg([ME])                                             # 기본 wait=25
            time.sleep(0.5)
            t0 = time.monotonic()
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "긴폴링"})
            code, out, _ = w.result(self)
            took = time.monotonic() - t0
        self.assertIn("긴폴링", out)
        self.assertLess(took, 1.5)
        self.assertTrue(any("wait=25" in r[1] for r in srv.store.requests))
        polls = [r for r in srv.store.requests if "/boards/" in r[1]]
        self.assertLessEqual(len(polls), 4)                          # 짧은 폴링이면 수십 번

    def test_short_poll_interval(self):
        with FakeServer(TOK) as srv:
            setup_env(srv)
            call(board_watch.main, [ME, "--once"])
            w = Bg([ME, "--wait", "0", "--interval", "0.2"])
            time.sleep(1.1)
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "짧은"})
            code, out, _ = w.result(self)
        polls = [r for r in srv.store.requests if "/boards/" in r[1]]
        self.assertTrue(4 <= len(polls) <= 10, len(polls))
        self.assertFalse(any("wait=" in r[1] for r in polls))


# ── 대량 ────────────────────────────────────────────────────────────────────
class BulkTest(Base):
    N = 1000

    def test_1000_letters(self):
        with FakeServer(TOK) as srv:
            setup_env(srv)
            for i in range(self.N):
                srv.store.add(**{"from": OTHER, "to": [ME] if i % 2 else ["all"], "subject": f"대량{i}",
                                 "impact": "low"})
            t0 = time.monotonic()
            code, out, _ = call(board_watch.main, [ME, "--wake", "all"])   # 첫 실행 = 밀린 편지 회수
            took = time.monotonic() - t0
            self.assertEqual(code, 0)
            self.assertIn(f"새 편지 {self.N}통", out)
            self.assertIn(f"외 {self.N - board_watch.SHOW_MAX}통", out)
            self.assertLess(len(out.splitlines()), board_watch.SHOW_MAX * 2 + 10)   # 출력이 폭주하지 않음
            self.assertLess(took, 10)
            st = bc.load_json(bc.state_path(ME), {})
            self.assertEqual(st["cursor"], str(self.N))
            self.assertEqual(len(st["seen"]), self.N)
            pages = [r for r in srv.store.requests if "/boards/" in r[1]]
            self.assertLessEqual(len(pages), self.N // 100 + 1)      # 쪽 100통(+ has_more 확인 1번)
            # 재장전 — 다시 깨지 않는다
            code, out, _ = call(board_watch.main, [ME, "--once"])
            self.assertIn("새 편지 없음", out)
            # 편지함 · 전부 확인
            code, out, _ = call(board_inbox.main, [ME])
            self.assertIn(f"열린 핸드오프 {self.N}통", out)
            self.assertEqual(len([l for l in out.splitlines() if l.endswith(".md")]), self.N)
            code, out, _ = call(board_inbox.main, [ME, "--ack-all"])
            self.assertIn(f"{self.N}통 수신 확인", out)
            code, out, _ = call(board_inbox.main, [ME, "--json"])
            self.assertEqual(json.loads(out), [])

    def test_seen_list_is_bounded(self):
        with FakeServer(TOK) as srv:
            setup_env(srv)
            for i in range(1500):
                srv.store.add(**{"from": OTHER, "to": [ME], "subject": f"{i}"})
            call(board_watch.main, [ME])
            st = bc.load_json(bc.state_path(ME), {})
            self.assertEqual(len(st["seen"]), board_watch.SEEN_MAX)
            self.assertEqual(st["seen"][-1], srv.store.letters[-1]["id"])


# ── 동시 감시 ────────────────────────────────────────────────────────────────
class ConcurrentTest(Base):
    def test_two_watchers_different_boards_both_wake_once(self):
        with FakeServer(TOK) as srv:
            env = dict(os.environ, BOARD_URL=srv.url)
            for addr, tok in ((ME, "tok-meta"), (OTHER, "tok-infra")):     # 상태 만들기
                os.environ["BOARD_TOKEN"] = tok
                call(board_watch.main, [addr, "--once", "--server", srv.url])
            a = Proc([ME, "--wake", "all"], dict(env, BOARD_TOKEN="tok-meta"))
            b = Proc([OTHER, "--wake", "all"], dict(env, BOARD_TOKEN="tok-infra"))
            time.sleep(1.0)
            srv.store.add(**{"from": "role:x", "to": ["all"], "subject": "모두에게"})
            ra, rb = a.result(), b.result()
        for code, out, err in (ra, rb):
            self.assertEqual(code, 0, err)
            self.assertIn("모두에게", out)
            self.assertIn("새 편지 1통", out)

    def test_same_board_second_watcher_refused(self):
        with FakeServer(TOK) as srv:
            env = dict(os.environ, BOARD_URL=srv.url, BOARD_TOKEN="tok-meta")
            os.environ.update(BOARD_URL=srv.url, BOARD_TOKEN="tok-meta")
            call(board_watch.main, [ME, "--once"])
            a = Proc([ME], env)
            time.sleep(1.0)
            b = Proc([ME], env)
            code_b, out_b, _ = b.result()
            self.assertEqual(code_b, 3)
            self.assertIn("이미 돌고 있다", out_b)
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "한 번만"})
            code_a, out_a, _ = a.result()
            self.assertEqual(code_a, 0)
            self.assertIn("한 번만", out_a)
            # 첫 감시가 끝나면 잠금이 풀려 재장전된다
            code, out, _ = call(board_watch.main, [ME, "--once"])
            self.assertEqual(code, 0)
            self.assertIn("새 편지 없음", out)

    def test_state_file_survives_parallel_writes(self):
        """원자적 저장 — 동시에 써도 깨진 JSON 이 남지 않는다."""
        path = os.path.join(self.tmp, "s.json")

        def hammer(n):
            for i in range(200):
                bc.save_json(path, {"n": n, "i": i, "pad": "x" * 500})
        # 같은 tmp 이름을 쓰므로 os.replace 경쟁이 있어도 결과는 온전한 JSON 이어야 한다
        ts = [threading.Thread(target=hammer, args=(k,)) for k in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertIn("n", bc.load_json(path, {}))


# ── 같은 기기 초인종 ──────────────────────────────────────────────────────────
class BellTest(Base):
    def letter_file(self, frm=OTHER, to=ME, name="261105_infra-to-meta_bell.md"):
        return self.write(name, f"---\nfrom: {frm}\nto: {to}\nimpact: low\nstatus: open\n---\n\n# 초인종 시험\n\n본문\n")

    def test_send_rings_and_board_wakes_once(self):
        with FakeServer(TOK) as srv:
            setup_env(srv)
            call(board_watch.main, [ME, "--once"])
            w = Bg([ME])
            time.sleep(0.4)
            os.environ["BOARD_TOKEN"] = "tok-infra"
            code, _, err = call(board_send.main, [self.letter_file()])
            self.assertEqual(code, 0)
            self.assertIn("초인종: role:coordinator", err)
            code, out, _ = w.result(self)
            self.assertIn("새 편지 1통", out)                        # 게시판+초인종이 한 통으로
            self.assertEqual(out.count("확인하라 — "), 1)
            os.environ["BOARD_TOKEN"] = "tok-meta"
            code, out, _ = call(board_watch.main, [ME, "--once"])
            self.assertIn("새 편지 없음", out)                        # 남은 초인종으로 다시 깨지 않음

    def test_bell_when_server_down_wakes_with_vault_filename(self):
        dead = f"http://127.0.0.1:{free_port()}"
        os.environ["BOARD_TOKEN"] = "tok-meta"
        w = Bg([ME, "--server", dead, "--interval", "0.2", "--timeout", "0.5", "--fail-limit", "99"])
        time.sleep(0.6)
        os.environ["BOARD_TOKEN"] = "tok-infra"
        code, _, err = call(board_send.main, [self.letter_file(), "--server", dead])
        self.assertEqual(code, 1)
        code, out, err = w.result(self)
        self.assertEqual(code, 0)
        self.assertIn("초인종 — 서버 불통", out)
        self.assertIn("확인하라 — 261105_infra-to-meta_bell.md", out)

    def test_bell_for_letter_not_on_server(self):
        with FakeServer(TOK) as srv:
            setup_env(srv)
            call(board_watch.main, [ME, "--once"])
            w = Bg([ME, "--bell-grace", "0.3"])
            time.sleep(0.4)
            self.assertTrue(bc.ring(ME, "261105_hand-written.md"))   # 볼트에만 쓴 편지의 초인종
            code, out, _ = w.result(self, timeout=5)
        self.assertIn("서버에 아직 없음", out)
        self.assertIn("확인하라 — 261105_hand-written.md", out)

    def test_bell_rung_while_watch_was_off(self):
        with FakeServer(TOK) as srv:
            setup_env(srv)
            call(board_watch.main, [ME, "--once"])                   # bell 폴더 생김
            bc.ring(ME, "261105_offline.md")
            code, out, _ = call(board_watch.main, [ME])
        self.assertEqual(code, 0)
        self.assertIn("261105_offline.md", out)

    def test_broadcast_rings_every_local_watcher_but_sender(self):
        for addr in (ME, OTHER, "role:z"):
            os.makedirs(bc.bell_dir(addr))
        p = self.letter_file(frm=OTHER, to="all")
        os.environ["BOARD_TOKEN"] = "t"
        call(board_send.main, [p, "--server", f"http://127.0.0.1:{free_port()}"])
        self.assertTrue(os.listdir(bc.bell_dir(ME)))
        self.assertTrue(os.listdir(bc.bell_dir("role:z")))
        self.assertFalse(os.listdir(bc.bell_dir(OTHER)))
        self.assertEqual(bc.take_bells(ME), [os.path.basename(p)])
        self.assertEqual(bc.take_bells(ME), [])

    def test_no_bell_dir_no_ring(self):
        self.assertFalse(bc.ring("role:nobody", "x.md"))


# ── 지연 계측 ─────────────────────────────────────────────────────────────────
class LatencyTest(Base):
    def test_latency_logged_ms(self):
        with FakeServer(TOK) as srv:
            setup_env(srv)
            call(board_watch.main, [ME, "--once"])
            w = Bg([ME])
            time.sleep(0.3)
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "지연"})
            code, out, _ = w.result(self)
        self.assertRegex(out, r"⏱\d+ms")
        with open(bc.latency_log_path(), encoding="utf-8") as fh:
            rows = [json.loads(l) for l in fh]
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r["addr"], ME)
        self.assertEqual(r["source"], "게시판")
        self.assertEqual(r["mode"], "wait=25")
        self.assertIsInstance(r["latency_ms"], int)
        self.assertTrue(0 <= r["latency_ms"] < 2000, r)

    def test_latency_off_and_custom_path(self):
        with FakeServer(TOK) as srv:
            setup_env(srv)
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "a"})
            call(board_watch.main, [ME, "--latency-log", "-"])
            self.assertFalse(os.path.exists(bc.latency_log_path()))
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "b"})
            path = os.path.join(self.tmp, "lat.jsonl")
            call(board_watch.main, [ME, "--latency-log", path])
            self.assertTrue(os.path.exists(path))

    def test_latency_ms_parsing(self):
        self.assertEqual(bc.latency_ms("2026-11-05T12:00:00.000+09:00",
                                       bc.parse_time("2026-11-05T12:00:01.250+09:00")), 1250)
        self.assertEqual(bc.latency_ms("2026-11-05T03:00:00Z", bc.parse_time("2026-11-05T12:00:00.5+09:00")), 500)
        self.assertIsNone(bc.latency_ms("엉터리"))


# ── inbox.py 와 같은 꼴 ───────────────────────────────────────────────────────
@unittest.skipUnless(os.path.exists(REF_INBOX), "reference/inbox.py 없음")
class InboxFormatTest(Base):
    """같은 편지를 볼트(현행 inbox.py)와 게시판(board_inbox.py)에 두고 출력이 바이트까지 같은지 본다."""

    LETTERS = [  # (id, from, to, cc, impact, for_program, extra meta)
        ("261101-090000_role__a_000001", "role:a", ["role:coordinator"], [], "high", "", {"created": "261101"}),
        ("261104-090000_role__b_000002", "role:b", ["role:coordinator"], ["proj:x"], "low", "meta", {"created": "261104"}),
        ("261105-090000_role__c_000003", "role:c", ["all"], [], "high", "", {"created": "261105"}),
        ("261105-091000_role__d_000004", "role:d", ["role:y"], ["role:coordinator"], "medium", "", {"created": "261105"}),
        ("261105-092000_role__e_000005", "role:e", ["all"], [], "high", "", {"created": "261105", "stop": "true"}),
        ("261105-093000_role__f_000006", "role:f", ["role:coordinator"], [], "low", "", {"created": "261105", "status": "done"}),
    ]

    def vault(self):
        root = os.path.join(self.tmp, "vault")
        os.makedirs(os.path.join(root, "_meta", "handoffs"))
        os.makedirs(os.path.join(root, "_meta", "tools"))
        shutil.copy(REF_INBOX, os.path.join(root, "_meta", "tools", "inbox.py"))
        for lid, frm, to, cc, imp, prog, meta in self.LETTERS:
            m = dict(meta)
            status = m.pop("status", "open")
            lines = ["---", "type: handoff", f"from: {frm}",
                     f"to: {to[0] if len(to) == 1 else '[' + ', '.join(to) + ']'}"]
            if cc:
                lines.append(f"cc: [{', '.join(cc)}]")
            if prog:
                lines.append(f"for_program: {prog}")
            lines += [f"{k}: {v}" for k, v in m.items()]
            lines += [f"status: {status}", f"impact: {imp}", f"id: {lid}", "---", "", f"# {lid}", ""]
            with open(os.path.join(root, "_meta", "handoffs", lid + ".md"), "w", encoding="utf-8") as fh:
                fh.write("\n".join(lines))
        return os.path.join(root, "_meta", "tools", "inbox.py")

    def board(self, srv):
        for lid, frm, to, cc, imp, prog, meta in self.LETTERS:
            m = dict(meta)
            m.setdefault("status", "open")
            m["type"] = "handoff"
            srv.store.add(id=lid, **{"from": frm}, to=to, cc=cc, impact=imp, for_program=prog, meta=m,
                          subject=lid, body_md=f"# {lid}\n")

    def test_same_output_as_inbox_py(self):
        inbox_py = self.vault()
        with FakeServer(TOK) as srv:
            setup_env(srv)
            self.board(srv)
            for extra in ([], ["--direct"]):
                ref = subprocess.run([sys.executable, inbox_py, ME] + extra, capture_output=True,
                                     text=True, encoding="utf-8")
                code, out, _ = call(board_inbox.main, [ME] + extra)
                with self.subTest(extra=extra):
                    self.assertEqual(out, ref.stdout)
                    self.assertEqual(code, ref.returncode)
                    self.assertEqual(code, 1)                        # 4일 묵은 high

    def test_names_match_inbox_watch_rule(self):
        """board_inbox 줄 끝이 inbox_watch.py 파일명 규칙(\\S+\\.md)에 걸린다 → 폴백 도구가 그대로 읽는다."""
        with FakeServer(TOK) as srv:
            setup_env(srv)
            self.board(srv)
            _, out, _ = call(board_inbox.main, [ME, "--direct"])
        names = {m.group(1) for line in out.splitlines() if (m := board_watch.NAME.search(line))}
        self.assertEqual(names, {"261101-090000_role__a_000001.md", "261104-090000_role__b_000002.md",
                                 "261105-092000_role__e_000005.md"})


if __name__ == "__main__":
    unittest.main()
