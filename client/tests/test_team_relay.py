# -*- coding: utf-8 -*-
"""team_relay 시험 — 실제 server.app 2개(팀·본)로 돌린다."""
import os
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, ROOT)

import board_common as bc  # noqa: E402
import team_relay  # noqa: E402
from server.tests.helpers import LiveServer  # noqa: E402

A, B, X = "proj:tfm-a", "proj:tfm-b", "proj:outside-x"


def L(frm, to, cc=(), **kw):
    d = {"from": frm, "to": list(to), "cc": list(cc), "subject": kw.pop("subject", "제목"),
         "body_md": kw.pop("body_md", "본문"), "impact": "low", "for_program": ""}
    d.update(kw)
    return d


class Base(unittest.TestCase):
    def setUp(self):
        self.main, self.team = LiveServer(), LiveServer()
        self.tmp = tempfile.mkdtemp()
        self.tokdir = os.path.join(self.tmp, "tokens")
        os.makedirs(self.tokdir)
        self.mtok = {}
        for ad in (A, B, X):
            self.mtok[ad] = self.main.store.issue_token(ad)["token"]
        for ad in (A, B):                                       # 본 토큰 파일은 팀원만(밖 사람 X 는 중계기가 안 쓴다)
            with open(os.path.join(self.tokdir, bc.url_addr(ad)), "w") as f:
                f.write(self.mtok[ad])
        self.admin = self.team.store.issue_token(admin=True, label="relay")["token"]
        self.ttok = {}
        for ad in (A, B, team_relay.RELAY_ADDR):
            self.team.store.create_board(ad)
            self.ttok[ad] = self.team.store.issue_token(ad)["token"]
        self.state = os.path.join(self.tmp, "state.json")
        self.addCleanup(self.main.close)
        self.addCleanup(self.team.close)
        self.r = self.make()

    def make(self, **kw):
        return team_relay.Relay(bc.Client(self.team.base, self.admin), self.main.base, [A, B], self.tokdir,
                                self.state, "tfm", **kw)

    def tpost(self, frm, body):
        st, b = self.team.req("POST", "/v0/letters", self.ttok[frm], body)
        self.assertIn(st, (200, 201), b)
        return b["id"]

    def mpost(self, frm, body):
        st, b = self.main.req("POST", "/v0/letters", self.mtok[frm], body)
        self.assertIn(st, (200, 201), b)
        return b["id"]

    def main_ids(self, addr, q="?state=all"):
        st, b = self.main.req("GET", f"/v0/boards/{bc.url_addr(addr)}/letters{q}", self.mtok[addr])
        return [l["id"] for l in b["letters"]]

    def team_ids(self, addr, q="?state=all"):
        st, b = self.team.req("GET", f"/v0/boards/{bc.url_addr(addr)}/letters{q}", self.ttok[addr])
        return [l["id"] for l in b["letters"]]

    def main_letter(self, lid):
        return self.main.req("GET", f"/v0/letters/{lid}", self.mtok[A])[1]


class OutTest(Base):
    def test_outbound_only_when_a_recipient_is_outside_the_team(self):
        out = self.tpost(A, L(A, [X], subject="밖으로"))
        inner = self.tpost(A, L(A, [B], subject="팀 안"))
        bcast = self.tpost(A, L(A, ["all"], subject="팀 방송"))
        mixed = self.tpost(A, L(A, [B], cc=[X], subject="섞임"))
        self.assertEqual(self.r.out_pass(), 2)
        ids = self.main_ids(X)
        self.assertIn(out, ids)
        self.assertIn(mixed, ids)
        self.assertNotIn(inner, ids)
        self.assertNotIn(bcast, ids)
        l = self.main_letter(out)
        self.assertEqual(l["from"], A)
        self.assertEqual(l["meta"]["relay"]["via"], "team")

    def test_no_loop_and_no_double_relay(self):
        mixed = self.tpost(A, L(A, [B], cc=[X]))
        self.assertEqual(self.r.out_pass(), 1)
        self.assertEqual(self.r.out_pass(), 0)                  # 커서 — 다시 안 보냄
        self.r.in_pass(B)                                       # 첫 실행: 커서만
        self.assertEqual(self.r.in_pass(B), 0)                  # 본 게시판의 mixed 는 meta.relay 가 있어 되돌리지 않는다
        self.assertEqual(self.team_ids(B).count(mixed), 1)

    def test_restart_keeps_cursors(self):
        self.tpost(A, L(A, [X]))
        self.r.out_pass()
        r2 = self.make()
        self.assertEqual(r2.out_pass(), 0)
        self.r.in_pass(A)
        new = self.mpost(X, L(X, [A]))
        self.assertEqual(self.r.in_pass(A), 1)
        r3 = self.make()
        self.assertEqual(r3.in_pass(A), 0)
        self.assertEqual(self.team_ids(A).count(new), 1)

    def test_main_down_waits_then_delivers_after_recovery(self):
        a = self.tpost(A, L(A, [X]))
        self.main.stop()
        self.assertEqual(self.r.out_pass(), 0)
        self.assertEqual(self.r.st["out_cursor"], "0")          # 못 올렸으니 커서 그대로
        self.main.start()
        self.r.main_url = self.main.base
        self.assertEqual(self.r.out_pass(), 1)
        self.assertIn(a, self.main_ids(X))

    def test_sender_without_main_token_goes_to_dead_letters_and_does_not_block(self):
        self.team.store.create_board("role:r26")
        gt = self.team.store.issue_token("role:r26")["token"]
        self.team.req("POST", "/v0/letters", gt, L("role:r26", [X], subject="토큰 없음"))
        ok = self.tpost(A, L(A, [X]))
        self.assertEqual(self.r.out_pass(), 1)
        self.assertEqual(len(self.r.st["dead_letters"]), 1)
        self.assertIn(ok, self.main_ids(X))


class InTest(Base):
    def test_first_run_only_sets_cursor_unless_backfill(self):
        old = self.mpost(X, L(X, [A], subject="옛 편지"))
        self.assertEqual(self.r.in_pass(A), 0)
        self.assertNotIn(old, self.team_ids(A))
        new = self.mpost(X, L(X, [A], subject="새 편지"))
        self.assertEqual(self.r.in_pass(A), 1)
        self.assertIn(new, self.team_ids(A))
        self.assertNotIn(old, self.team_ids(A))
        # backfill
        self.state = os.path.join(self.tmp, "state2.json")
        r2 = self.make(backfill=True)
        self.assertEqual(r2.in_pass(B), 0)                      # B 앞 편지 없음
        o2 = self.mpost(X, L(X, [B]))
        r3 = self.make(backfill=True)
        self.state = os.path.join(self.tmp, "state3.json")
        r3 = self.make(backfill=True)
        self.assertEqual(r3.in_pass(B), 1)
        self.assertIn(o2, self.team_ids(B))

    def test_inbound_keeps_id_sender_and_marks_relay(self):
        self.r.in_pass(A)
        lid = self.mpost(X, L(X, [A], subject="안녕", body_md="내용"))
        self.r.in_pass(A)
        st, l = self.team.req("GET", f"/v0/letters/{lid}", self.ttok[A])
        self.assertEqual(l["from"], X)
        self.assertEqual(l["subject"], "안녕")
        self.assertEqual(l["meta"]["relay"]["via"], "main")

    def test_ack_on_team_is_relayed_to_main_and_main_is_not_acked_before(self):
        self.r.in_pass(A)
        lid = self.mpost(X, L(X, [A]))
        self.r.in_pass(A)
        self.assertEqual(self.r.ack_pass(), 0)                  # 팀원이 아직 안 읽음
        self.assertIn(lid, self.main_ids(A, "?state=unread"))   # 본 쪽도 안 읽음 그대로
        self.team.req("POST", f"/v0/letters/{lid}/ack", self.ttok[A], {})
        self.assertEqual(self.r.ack_pass(), 1)
        self.assertNotIn(lid, self.main_ids(A, "?state=unread"))
        self.assertEqual(self.r.st["pending_ack"][A], [])

    def test_broadcast_from_main_reaches_team_board_once(self):
        self.r.in_pass(A)
        self.r.in_pass(B)
        lid = self.mpost(X, L(X, ["all"], subject="전체 방송"))
        self.r.in_pass(A)
        self.r.in_pass(B)
        self.assertEqual(self.team_ids(A).count(lid), 1)
        self.assertEqual(self.team_ids(B).count(lid), 1)


class MirrorTest(Base):
    def waiting(self, srv):
        tok = srv.store.issue_token(admin=True)["token"]
        return srv.req("GET", "/v0/admin/waiting", tok)[1]["boards"]

    def test_presence_mirror_and_heartbeat(self):
        self.r.presence_every = 0.3
        self.r.alive_window = 1.5
        self.r.in_pass(A)                                       # 커서 잡기
        self.r.run_threads(poll=0.3, wait=3)
        self.addCleanup(self.r.stop.set)
        for _ in range(40):                                     # 중계기 자신의 대기가 보일 때까지(고정 2초 대기 제거)
            if self.waiting(self.team).get(team_relay.RELAY_ADDR, {}).get("waiting"):
                break
            time.sleep(0.05)
        self.assertFalse(self.waiting(self.main).get(A, {}).get("waiting"))   # A 가 팀에서 대기 안 함 → 본에도 대기 없음
        self.assertTrue(self.waiting(self.team).get(team_relay.RELAY_ADDR, {}).get("waiting"))   # 중계기 자신의 대기
        # A 가 팀 게시판에서 대기
        def team_wait():
            self.team.req("GET", f"/v0/boards/{bc.url_addr(A)}/letters?state=unread&wait=6", self.ttok[A])
        t = threading.Thread(target=team_wait, daemon=True)
        t.start()
        ok = False
        for _ in range(40):
            if self.waiting(self.main).get(A, {}).get("waiting"):
                ok = True
                break
            time.sleep(0.25)
        self.assertTrue(ok, "A 가 팀에서 대기하는데 본 게시판에 대기가 안 보인다")
        # 들어오기도 그 폴링이 맡는다
        lid = self.mpost(X, L(X, [A], subject="미러 중 도착"))
        for _ in range(40):
            if lid in self.team_ids(A):
                break
            time.sleep(0.25)
        self.assertIn(lid, self.team_ids(A))
        t.join(timeout=10)
        # 팀 대기가 끝나면 본 대기도 사라진다(가짜 생존 없음)
        gone = False
        for _ in range(60):
            w = self.waiting(self.main).get(A, {})
            if not w.get("waiting"):
                gone = True
                break
            time.sleep(0.5)
        self.assertTrue(gone)


if __name__ == "__main__":
    unittest.main()


class SelfRestartTest(unittest.TestCase):
    def relay(self, env):
        from unittest.mock import patch
        with patch.dict(os.environ, env):
            r = team_relay.Relay(None, "http://x", [A], tempfile.mkdtemp(), os.path.join(tempfile.mkdtemp(), "st.json"))
        codes = []
        r.exit_fn = codes.append
        return r, codes

    def test_exits_75_after_n_consecutive_failures(self):
        r, codes = self.relay({"TEAM_RELAY_RESTART_AFTER_FAILS": "3"})
        self.assertFalse(r.on_fail("out_loop", 1))
        self.assertFalse(r.on_fail("out_loop", 2))
        self.assertEqual(codes, [])
        self.assertTrue(r.on_fail("out_loop", 3))
        self.assertEqual(codes, [75])

    def test_default_limit_is_ten(self):
        r, codes = self.relay({})
        self.assertEqual(r.restart_after, 10)
        r.on_fail("x", 9)
        self.assertEqual(codes, [])
        r.on_fail("x", 10)
        self.assertEqual(codes, [75])
