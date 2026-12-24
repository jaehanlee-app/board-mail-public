# -*- coding: utf-8 -*-
"""실사용 기능 시험 — board_inbox 필터·상태 변경·일괄 확인, board_reply, board_status, board_watch 여러 주소."""
import json
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import board_common as bc  # noqa: E402
import board_inbox  # noqa: E402
import board_reply  # noqa: E402
import board_status  # noqa: E402
import board_watch  # noqa: E402
from fake_server import FakeServer  # noqa: E402
from test_client import ME, OTHER, TOK, Base, call, read  # noqa: E402
from test_edges import Bg, Proc, setup_env  # noqa: E402

THIRD = "proj:x"
TOK3 = dict(TOK, **{"tok-x": THIRD})


def per_addr_tokens():
    for tok, addr in TOK3.items():
        p = os.path.join(bc.config_dir(), "tokens", bc.url_addr(addr))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as fh:
            fh.write(tok)
    os.environ.pop("BOARD_TOKEN", None)


class InboxFilterTest(Base):
    def seed(self, srv):
        add = srv.store.add
        add(**{"from": OTHER, "to": [ME], "subject": "옛", "created_at": "2026-11-01T09:00:00.000+09:00"})
        add(**{"from": OTHER, "to": [ME], "subject": "새", "impact": "high"})
        add(**{"from": THIRD, "to": [ME], "subject": "셋째"})
        add(**{"from": THIRD, "to": [ME], "subject": "끝난", "meta": {"status": "done"}})

    def test_from_filter(self):
        with FakeServer(TOK3) as srv:
            setup_env(srv)
            self.seed(srv)
            _, out, _ = call(board_inbox.main, [ME, "--from", OTHER, "-l"])
            self.assertIn("열린 핸드오프 2통", out)
            self.assertNotIn("셋째", out)
            _, out, _ = call(board_inbox.main, [ME, "--from", OTHER, "--from", THIRD])
            self.assertIn("열린 핸드오프 3통", out)

    def test_status_filter(self):
        with FakeServer(TOK3) as srv:
            setup_env(srv)
            self.seed(srv)
            _, out, _ = call(board_inbox.main, [ME, "-l"])
            self.assertNotIn("끝난", out)                            # 기본 open 만(inbox.py 와 같다)
            _, out, _ = call(board_inbox.main, [ME, "--status", "done", "-l"])
            self.assertIn("열린 핸드오프 1통", out)
            self.assertIn("끝난", out)
            _, out, _ = call(board_inbox.main, [ME, "--status", "any"])
            self.assertIn("열린 핸드오프 4통", out)

    def test_since_filter(self):
        with FakeServer(TOK3) as srv:
            setup_env(srv)
            self.seed(srv)
            for v in ("2026-11-03", "261103", "1d"):
                _, out, _ = call(board_inbox.main, [ME, "--since", v, "-l"])
                with self.subTest(v=v):
                    self.assertNotIn("↳ role:lead · 옛", out)
                    self.assertIn("새", out)
            code, _, err = call(board_inbox.main, [ME, "--since", "엉터리"])
            self.assertEqual(code, 2)
            self.assertIn("--since 를 못 읽음", err)

    def test_all_includes_acked(self):
        with FakeServer(TOK3) as srv:
            setup_env(srv)
            self.seed(srv)
            call(board_inbox.main, [ME, "--ack-all"])
            self.assertIn("열린 핸드오프 0통", call(board_inbox.main, [ME])[1])
            self.assertIn("열린 핸드오프 3통", call(board_inbox.main, [ME, "--all"])[1])

    def test_ack_all_is_one_request(self):
        with FakeServer(TOK3) as srv:
            setup_env(srv)
            for i in range(30):
                srv.store.add(**{"from": OTHER, "to": [ME], "subject": f"{i}"})
            _, out, _ = call(board_inbox.main, [ME, "--ack-all"])
            self.assertIn("30통 수신 확인", out)
            bulk = [r for r in srv.store.requests if r[0] == "BULKACK"]
            single = [r for r in srv.store.requests if r[0] == "POST" and r[1].startswith("/v0/letters/")
                      and r[1].endswith("/ack")]
        self.assertEqual(len(bulk), 1)
        self.assertEqual(len(single), 0)

    def test_ack_all_old_server_falls_back(self):
        with FakeServer(TOK3) as srv:
            setup_env(srv)
            srv.store.no_v1 = True
            for i in range(3):
                srv.store.add(**{"from": OTHER, "to": [ME], "subject": f"{i}"})
            _, out, _ = call(board_inbox.main, [ME, "--ack-all"])
            self.assertIn("3통 수신 확인", out)
            self.assertEqual(len(srv.store.acked), 3)

    def test_done_and_set_status(self):
        with FakeServer(TOK3) as srv:
            setup_env(srv)
            l, _ = srv.store.add(**{"from": OTHER, "to": [ME], "subject": "처리할 것"})
            code, out, _ = call(board_inbox.main, [ME, "--done", l["id"]])
            self.assertEqual(code, 0)
            self.assertIn("open → done", out)
            self.assertNotIn("처리할 것", call(board_inbox.main, [ME, "-l"])[1])
            _, out, _ = call(board_inbox.main, [ME, "--set-status", "open", l["id"]])
            self.assertIn("done → open", out)
            self.assertIn("처리할 것", call(board_inbox.main, [ME, "-l"])[1])


class DoneAckedTest(Base):
    def test_only_sole_to_acked_open_letters_are_closed(self):
        with FakeServer(TOK3) as srv:
            setup_env(srv)
            mine, _ = srv.store.add(**{"from": OTHER, "to": [ME], "subject": "혼자 받은 것"})
            multi, _ = srv.store.add(**{"from": OTHER, "to": [ME, THIRD], "subject": "여럿 받은 것"})
            cc, _ = srv.store.add(**{"from": OTHER, "to": [THIRD], "cc": [ME], "subject": "참조"})
            bcast, _ = srv.store.add(**{"from": OTHER, "to": ["all"], "subject": "방송"})
            unread, _ = srv.store.add(**{"from": OTHER, "to": [ME], "subject": "안 읽은 것"})
            for l in (mine, multi, cc, bcast):
                call(board_inbox.main, [ME, "--ack", l["id"]])
            code, out, err = call(board_inbox.main, [ME, "--done-acked", "--dry-run"])
            self.assertIn("혼자 받은 것", out)
            for name in ("여럿", "참조", "방송", "안 읽은"):
                self.assertNotIn(name, out)
            self.assertEqual({l["id"]: l.get("status", "open") for l in srv.store.letters}[mine["id"]], "open")  # dry-run
            code, out, err = call(board_inbox.main, [ME, "--done-acked"])
            self.assertEqual(code, 0)
            st = {l["id"]: l.get("status", "open") for l in srv.store.letters}
            self.assertEqual(st[mine["id"]], "done")
            for l in (multi, cc, bcast, unread):
                self.assertEqual(st[l["id"]], "open")


class StatusCliTest(Base):
    def test_status_cli(self):
        with FakeServer(TOK3) as srv:
            setup_env(srv)
            l, _ = srv.store.add(**{"from": OTHER, "to": [ME], "subject": "s"})
            code, out, _ = call(board_status.main, [ME, l["id"]])
            self.assertEqual((code, srv.store.letters[0]["status"]), (0, "done"))
            code, out, _ = call(board_status.main, [ME, l["id"]])
            self.assertIn("이미 그 상태", out)
            code, out, _ = call(board_status.main, [ME, l["id"], "--to", "wip"])
            self.assertIn("done → wip", out)
            code, _, err = call(board_status.main, [ME, "없는-id"])
            self.assertEqual(code, 2)
            self.assertIn("없는 편지", err)
            m, _ = srv.store.add(**{"from": OTHER, "to": [THIRD], "subject": "남의 것"})
            code, _, err = call(board_status.main, [ME, m["id"]])
            self.assertEqual(code, 2)
            self.assertIn("보내거나 받은 편지가 아니다", err)

    def test_status_server_down(self):
        os.environ["BOARD_TOKEN"] = "t"
        self.assertEqual(call(board_status.main, [ME, "x", "--server", "http://127.0.0.1:9"])[0], 3)


class ReplyTest(Base):
    def test_compose_flip_and_reply_all(self):
        orig = {"id": "261105-1_role:coordinator_1", "from": OTHER, "to": [ME, THIRD], "cc": ["proj:y"],
                "subject": "게시판 승인", "for_program": "teams", "impact": "high"}
        md, lid, to, cc = board_reply.compose(ME, orig, "받았다", reply_all=True)
        self.assertEqual(to, [OTHER])
        self.assertEqual(cc, [THIRD, "proj:y"])
        self.assertIn("in_reply_to: 261105-1_role:coordinator_1", md)
        self.assertIn("회신 대상: [[261105-1_role__coordinator_1]]", md)
        self.assertIn("# coordinator → lead: 회신 — 게시판 승인", md)
        self.assertIn("impact: high", md)
        md2, *_ = board_reply.compose(OTHER, {"id": lid, "from": ME, "to": [OTHER],
                                              "subject": "coordinator → lead: 회신 — 게시판 승인"}, "재회신")
        self.assertIn("# lead → coordinator: 회신 — 게시판 승인", md2)          # 회신 — 회신 겹침 없음

    def test_reply_to_own_letter_goes_to_original_recipients(self):
        md, _, to, _ = board_reply.compose(ME, {"id": "a", "from": ME, "to": [OTHER]}, "덧붙임")
        self.assertEqual(to, [OTHER])

    def test_reply_end_to_end(self):
        with FakeServer(TOK3) as srv:
            per_addr_tokens()
            os.environ["BOARD_URL"] = srv.url
            o, _ = srv.store.add(**{"from": ME, "to": [OTHER], "cc": [THIRD], "subject": "질문",
                                    "for_program": "teams"})
            code, out, err = call(board_reply.main, [OTHER, o["id"], "-m", "답이다", "--all", "--ack", "--done"])
            self.assertEqual(code, 0, err)
            r = srv.store.letters[-1]
            self.assertEqual((r["from"], r["to"], r["cc"]), (OTHER, [ME], [THIRD]))
            self.assertEqual(r["meta"]["in_reply_to"], o["id"])
            self.assertIn("답이다", r["body_md"])
            self.assertIn((o["id"], OTHER), srv.store.acked)
            self.assertEqual(srv.store.letters[0]["status"], "done")
            path = os.path.join(bc.config_dir(), "outbox", bc.vault_name(r["id"]))
            self.assertIn(f"id: {r['id']}", read(path))                       # 볼트로 옮길 사본
            code, _, _ = call(board_reply.main, [OTHER, o["id"], "-m", "x", "--dry-run"])
            self.assertEqual(len(srv.store.letters), 2)

    def test_reply_errors(self):
        with FakeServer(TOK3) as srv:
            setup_env(srv)
            self.assertEqual(call(board_reply.main, [ME, "없음", "-m", "x"])[0], 2)
        self.assertEqual(call(board_reply.main, [ME, "x", "-m", "y", "--server", "http://127.0.0.1:9"])[0], 3)
        with self.assertRaises(SystemExit):
            call(board_reply.main, [ME, "x"])                                  # 본문 없음


class MultiWatchTest(Base):
    def test_multi_wakes_for_either_address_once(self):
        with FakeServer(TOK3) as srv:
            per_addr_tokens()
            os.environ["BOARD_URL"] = srv.url
            call(board_watch.main, [ME, THIRD, "--once"])
            w = Bg([ME, THIRD])
            time.sleep(0.5)
            srv.store.add(**{"from": OTHER, "to": [THIRD], "subject": "셋째에게"})
            code, out, err = w.result(self)
            self.assertEqual(code, 0, err)
            self.assertIn("📬 proj:x 앞 새 편지 1통", out)
            self.assertIn(f"board_watch.py {ME} {THIRD}", out)                # 재장전도 두 주소
            self.assertIn("새 편지 없음 (role:coordinator)", call(board_watch.main, [ME, "--once"])[1])

    def test_multi_loser_does_not_mark(self):
        """두 주소에 동시에 와도 깨움은 한 주소로 한 번, 나머지는 재장전 뒤 바로 — 잃지 않는다."""
        with FakeServer(TOK3) as srv:
            per_addr_tokens()
            os.environ["BOARD_URL"] = srv.url
            srv.store.add(**{"from": OTHER, "to": [ME, THIRD], "subject": "둘 다"})
            code, out, _ = call(board_watch.main, [ME, THIRD])
            self.assertEqual(out.count("📬"), 1)
            code, out2, _ = call(board_watch.main, [ME, THIRD])
            self.assertEqual(out2.count("📬"), 1)
            self.assertNotEqual(out.split("앞")[0], out2.split("앞")[0])     # 다른 주소
            self.assertIn("새 편지 없음", call(board_watch.main, [ME, THIRD, "--once"])[1])

    def test_multi_comma_and_flag(self):
        with FakeServer(TOK3) as srv:
            per_addr_tokens()
            os.environ["BOARD_URL"] = srv.url
            _, out, _ = call(board_watch.main, [f"{ME},{THIRD}", "--multi", OTHER, "--once"])
        for a in (ME, THIRD, OTHER):
            self.assertIn(f"새 편지 없음 ({a})", out)

    def test_multi_skips_address_watched_elsewhere(self):
        with FakeServer(TOK3) as srv:
            per_addr_tokens()
            env = dict(os.environ, BOARD_URL=srv.url)
            os.environ["BOARD_URL"] = srv.url
            call(board_watch.main, [ME, THIRD, "--once"])
            solo = Proc([ME], env)
            time.sleep(1.0)
            w = Bg([ME, THIRD])
            time.sleep(0.6)
            srv.store.add(**{"from": OTHER, "to": [THIRD], "subject": "셋째만"})
            code, out, err = w.result(self)
            self.assertIn("다른 감시(pid", err)
            self.assertIn("셋째만", out)
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "혼자 감시"})
            self.assertIn("혼자 감시", solo.result()[1])

    def test_multi_all_locked_exit3(self):
        with FakeServer(TOK3) as srv:
            per_addr_tokens()
            env = dict(os.environ, BOARD_URL=srv.url)
            os.environ["BOARD_URL"] = srv.url
            p = Proc([ME, THIRD], env)
            time.sleep(1.0)
            code, out, _ = call(board_watch.main, [ME, THIRD])
            self.assertEqual(code, 3)
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "끝"})
            p.result()

    def test_multi_auth_error_stops_all(self):
        with FakeServer(TOK3) as srv:
            per_addr_tokens()
            with open(os.path.join(bc.config_dir(), "tokens", bc.url_addr(THIRD)), "w") as fh:
                fh.write("폐기된토큰x".encode().hex())
            os.environ["BOARD_URL"] = srv.url
            code, out, _ = call(board_watch.main, [ME, THIRD, "--wait", "1"])
        self.assertEqual(code, 2)
        self.assertIn("proj:x 인증 거절", out)

    def test_multi_rejects_state(self):
        self.assertEqual(call(board_watch.main, [ME, THIRD, "--state", "x.json"])[0], 2)


if __name__ == "__main__":
    unittest.main()
