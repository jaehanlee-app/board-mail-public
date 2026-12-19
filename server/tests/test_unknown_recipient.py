"""없는 주소로 보낸 편지는 거부한다(unknown_recipient, 후보 포함) — 261219 배송사고."""
import os
import unittest
from unittest import mock

from server.store import Store, StoreError

ADMIN = {"admin": True, "address": None}


def user(a):
    return {"admin": False, "address": a}


class UnknownRecipient(unittest.TestCase):
    def setUp(self):
        self.p = mock.patch.dict(os.environ, {"BOARD_MAIL_STRICT_RECIPIENTS": "1"})
        self.p.start()
        self.st = Store(":memory:")
        for a in ("proj:p09", "role:lead", "proj:p15@dev1", "proj:a"):
            self.st.issue_token(a)

    def tearDown(self):
        self.p.stop()

    def send(self, to, cc=None, who="proj:a", **kw):
        d = {"from": who, "to": to, "subject": "s", "body_md": "b"}
        if cc:
            d["cc"] = cc
        d.update(kw)
        return self.st.post_letter(d, user(who))

    def test_typo_rejected_with_candidates(self):
        with self.assertRaises(StoreError) as cm:
            self.send(["proj:multivendor-cli-wiring"], impact="high")
        e = cm.exception
        self.assertEqual((e.status, e.code), (400, "unknown_recipient"))
        self.assertIn("proj:p09", e.message)

    def test_unknown_cc_rejected(self):
        with self.assertRaises(StoreError) as cm:
            self.send(["role:lead"], cc=["role:team-infraa"])
        self.assertEqual(cm.exception.code, "unknown_recipient")
        self.assertIn("role:lead", cm.exception.message)

    def test_good_addresses_pass(self):
        self.send(["role:lead"], cc=["proj:p09"])
        self.send(["all"])
        self.send(["user"])
        self.send(["team-infra"])                       # 접두어 없는 이름 — role:/proj: 게시판이 있으면 통과
        self.send(["proj:p15"])            # 꼬리 없는 이름 → 기기 꼬리 쪽으로 돌린다

    def test_deleted_board_rejected(self):
        self.st.conn.execute("UPDATE boards SET deleted_at='2026-01-01' WHERE address='proj:a'")
        with self.assertRaises(StoreError) as cm:
            self.send(["proj:a"], who="role:lead")
        self.assertEqual(cm.exception.code, "unknown_recipient")

    def test_admin_closed_history_is_kept(self):       # 가져오기: 닫힌 옛 편지는 죽은 주소여도 들인다
        self.st.post_letter({"from": "proj:a", "to": ["proj:gone"], "subject": "s", "body_md": "b",
                             "meta": {"status": "done"}}, ADMIN)
        with self.assertRaises(StoreError):
            self.st.post_letter({"from": "proj:a", "to": ["proj:gone"], "subject": "s", "body_md": "b"}, ADMIN)


if __name__ == "__main__":
    unittest.main()
