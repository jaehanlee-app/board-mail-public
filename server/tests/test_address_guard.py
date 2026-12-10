"""주소 유실 방지(261114): 꼬리 없는 주소 자동 배달·모호하면 거부, 쌍 발급 거부, 회신 대상 불일치 거부."""
import unittest

from server.store import Store, StoreError

ADMIN = {"admin": True, "address": None}


def L(frm, to, **kw):
    d = {"from": frm, "to": to if isinstance(to, list) else [to], "subject": "s", "body_md": "b"}
    d.update(kw)
    return d


class AddressGuard(unittest.TestCase):
    def setUp(self):
        self.st = Store(":memory:")
        self.addr = lambda a: {"admin": False, "address": a}

    def tos(self, summary):
        return [r[0] for r in self.st.conn.execute(
            "SELECT address FROM recipients WHERE letter_seq=? ORDER BY pos", (summary["seq"],))]

    def test_redirect_single_tail(self):
        self.st.issue_token("proj:p95@dev1")
        s, _ = self.st.post_letter(L("role:coordinator", "proj:p95"), self.addr("role:coordinator"))
        self.assertEqual(self.tos(s), ["proj:p95@dev1"])
        self.assertEqual(s["redirected"], {"proj:p95": "proj:p95@dev1"})

    def test_ambiguous_rejected_with_candidates(self):
        self.st.issue_token("role:r33@dev2")
        self.st.issue_token("role:r33@dev3")
        with self.assertRaises(StoreError) as cm:
            self.st.post_letter(L("role:coordinator", "role:r33"), ADMIN)
        self.assertEqual(cm.exception.code, "ambiguous_address")
        self.assertIn("role:r33@dev2", cm.exception.message)
        self.assertIn("role:r33@dev3", cm.exception.message)

    def test_ambiguous_ack_for_does_not_reject_but_cc_does(self):
        self.st.issue_token("role:r33@dev2")
        self.st.issue_token("role:r33@dev3")
        self.st.issue_token("role:coordinator")
        s, _ = self.st.post_letter(L("role:coordinator", "role:coordinator", ack_for=["role:r33"]), ADMIN)   # 가져오기의 읽음 처리
        self.assertEqual(self.tos(s), ["role:coordinator"])
        with self.assertRaises(StoreError) as cm:                                                  # cc 는 엄격 — 안 보이는 cc 를 만들지 않는다
            self.st.post_letter(L("role:coordinator", "role:coordinator", cc=["role:r33"]), ADMIN)
        self.assertEqual(cm.exception.code, "ambiguous_address")

    def test_existing_letter_is_not_rechecked(self):
        """가드 전에 이미 든 편지는 같은 id·같은 발신자로 다시 오면 검사 없이 「중복」."""
        self.st.issue_token("proj:server-tools")
        self.st.issue_token("role:lead")
        o, _ = self.st.post_letter(L("proj:server-tools", "role:lead", id="o1"), ADMIN)
        with self.st._tx() as c:      # 옛날에 든 모호한 편지를 흉내 — 규칙 없이 직접 넣는다
            self.st._ensure_board(c, "role:r33@dev2", allow_pair=True)
            self.st._ensure_board(c, "role:r33@dev3", allow_pair=True)
        bad = L("role:lead", "role:r33", id="old2")
        with self.assertRaises(StoreError):
            self.st.post_letter(bad, ADMIN)            # 새 편지는 거부
        with self.st._tx() as c:
            c.execute("INSERT INTO letters(id, from_addr, subject, body_md, impact, for_program, meta_json,"
                      " masked_count, created_at, created_ms, status) VALUES ('old2','role:lead','s','b','','','{}',0,'x',0,'open')")
        s2, created = self.st.post_letter(bad, ADMIN)
        self.assertFalse(created)                      # 이미 있으니 중복 — 거부하지 않는다

    def test_live_tokened_plain_board_untouched(self):
        # 꼬리 없는 주소가 토큰이 살아 있는 진짜 자리면 돌리지 않는다(먼저 있던 쪽 — 쌍은 allow_pair 로만)
        self.st.issue_token("proj:a")
        with self.st._tx() as c:
            self.st._ensure_board(c, "proj:a@dev1", allow_pair=True)
        s, _ = self.st.post_letter(L("role:coordinator", "proj:a"), ADMIN)
        self.assertEqual(self.tos(s), ["proj:a"])
        self.assertNotIn("redirected", s)

    def test_pair_creation_rejected(self):
        self.st.issue_token("proj:x@dev1")
        with self.assertRaises(StoreError) as cm:
            self.st.issue_token("proj:x")
        self.assertEqual(cm.exception.code, "address_pair")
        self.st.issue_token("proj:y")
        with self.assertRaises(StoreError):
            self.st.issue_token("proj:y@dev2")
        with self.assertRaises(StoreError):
            self.st.create_board("proj:y@dev2")
        self.st.issue_token("proj:x@dev2")                   # 꼬리끼리는 여럿 가능

    def test_reply_target_mismatch(self):
        self.st.issue_token("proj:server-tools")
        self.st.issue_token("role:lead")
        o, _ = self.st.post_letter(L("proj:server-tools", "role:lead", id="o1"), ADMIN)
        with self.assertRaises(StoreError) as cm:
            self.st.post_letter(L("role:lead", "role:board-server", in_reply_to="o1"), ADMIN)
        self.assertEqual(cm.exception.code, "reply_target_mismatch")
        # meta 안의 in_reply_to(볼트 편지)도 같다
        with self.assertRaises(StoreError):
            self.st.post_letter(L("role:lead", "role:board-server", meta={"in_reply_to": "o1"}), ADMIN)
        # 올바른 회신, cc 에 있어도 통과, force 우회, 내 편지에 이어쓰기 통과, 모르는 원본은 통과
        self.st.post_letter(L("role:lead", "proj:server-tools", in_reply_to="o1"), ADMIN)
        self.st.post_letter(L("role:lead", "role:x", cc=["proj:server-tools"], in_reply_to="o1"), ADMIN)
        self.st.post_letter(L("role:lead", "role:board-server", in_reply_to="o1", force=True), ADMIN)
        self.st.post_letter(L("proj:server-tools", "role:z", in_reply_to="o1"), ADMIN)
        self.st.post_letter(L("role:lead", "role:z", in_reply_to="nope"), ADMIN)


if __name__ == "__main__":
    unittest.main()
