"""⊕ ack_for (세션 H) — 저장·읽음 한 트랜잭션, 관리자만, 푸시는 받는 쪽을 모두 덮을 때만 건너뜀."""
import unittest

from server.store import Store, StoreError

ADMIN = {"admin": True, "address": None}


class AckFor(unittest.TestCase):
    def setUp(self):
        import tempfile, pathlib
        self.tmp = tempfile.TemporaryDirectory()
        self.st = Store(str(pathlib.Path(self.tmp.name) / "t.sqlite3"))
        self.pushed = []
        self.st.listeners.append(lambda info: self.pushed.append(info["id"]))

    def tearDown(self):
        self.st.close()
        self.tmp.cleanup()

    def post(self, **kw):
        d = {"from": "role:a", "to": ["role:b"], "subject": "s", "body_md": "b"}
        d.update(kw)
        return self.st.post_letter(d, ADMIN)

    def test_acked_in_same_transaction_and_push_rules(self):
        s, new = self.post(ack_for=["role:b"])
        self.assertTrue(new)
        self.assertEqual([l["id"] for l in self.st.board_letters("role:b", unread=True)], [])
        self.assertEqual(self.pushed, [])                       # 받는 쪽을 모두 덮음 → 조용히
        s2, _ = self.post(cc=["role:c"], ack_for=["role:b"])   # 일부만 덮음 → 푸시
        self.assertEqual(self.pushed, [s2["id"]])
        self.assertEqual([l["id"] for l in self.st.board_letters("role:c", unread=True)], [s2["id"]])
        s3, _ = self.post(to=["all"], ack_for=["role:b"])        # 방송 가져오기 → 조용히
        self.assertEqual(self.pushed, [s2["id"]])
        s4, dup = self.post(id=s["id"], ack_for=["role:c"])     # 중복이면 무시
        self.assertFalse(dup)

    def test_admin_only_and_address_check(self):
        with self.assertRaises(StoreError) as e:
            self.st.post_letter({"from": "role:a", "to": ["role:b"], "ack_for": ["role:b"]},
                                {"admin": False, "address": "role:a"})
        self.assertEqual(e.exception.status, 403)
        with self.assertRaises(StoreError):
            self.post(ack_for=["team-infra"])                    # 접두어 없는 이름은 안 받는다


if __name__ == "__main__":
    unittest.main()
