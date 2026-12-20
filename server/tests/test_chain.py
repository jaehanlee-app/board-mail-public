"""지휘 계통 라벨: 같은 팀·상대 팀장 적합, 다른 팀 팀원 부적합, 허가 표, 예외(user·all·meta·회신·독립)."""
import os
import tempfile
import unittest
from unittest import mock

from server import chain
from server.store import Store

ADMIN = {"admin": True, "address": None}
META = [
    {"address": "role:r36", "team": "tfm", "lead": "role:r36"},
    {"address": "proj:tfm-a", "team": "tfm", "lead": "role:r36"},
    {"address": "role:lead", "team": "infra", "lead": "role:lead"},
    {"address": "role:r33@dev1", "team": "infra", "lead": "role:lead"},
    {"address": "proj:server-tools", "team": "infra", "lead": "role:lead"},
    {"address": "role:coordinator", "team": "policy", "lead": "role:coordinator"},
]


class ChainLabel(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pf = os.path.join(self.tmp.name, "permits.tsv")
        open(self.pf, "w").write("보내는 쪽\t받는 쪽\t범위\n# 주석\n")
        self.p = mock.patch.dict(os.environ, {"BOARD_MAIL_CHAIN_PERMITS": self.pf})
        self.p.start()
        self.st = Store(":memory:")
        self.st.set_board_meta(META)
        self.mp = self.st.board_meta_map()

    def tearDown(self):
        self.p.stop(); self.tmp.cleanup()

    def L(self, s, r, **kw):
        return chain.label(s, r, self.mp, **kw)

    def test_rules(self):
        self.assertEqual(self.L("proj:tfm-a", "role:r36"), "적합")             # 같은 팀(팀장에게)
        self.assertEqual(self.L("role:r36", "proj:tfm-a"), "적합")             # 같은 팀(팀원에게)
        self.assertEqual(self.L("proj:tfm-a", "role:lead"), "적합")           # 상대 팀장
        self.assertEqual(self.L("role:r36", "role:lead"), "적합")
        self.assertEqual(self.L("role:r36", "role:r33@dev1"), "부적합")    # 팀장 → 다른 팀 팀원 (261217~ 사고)
        self.assertEqual(self.L("proj:tfm-a", "proj:server-tools"), "부적합")
        self.assertEqual(self.L("role:r36", "role:r33"), "부적합")        # 꼬리 없는 이름도 알아본다

    def test_exceptions(self):
        for r in ("user", "all", "role:coordinator", "proj:unknown-independent"):
            self.assertEqual(self.L("proj:tfm-a", r), "적합", r)
        self.assertEqual(self.L("user", "role:r33@dev1"), "적합")
        self.assertEqual(self.L("proj:unknown", "role:r33@dev1"), "적합")        # 보낸 이 조직 정보 없음
        self.assertEqual(self.L("role:r36", "role:r33@dev1", reply_to_sender="role:r33@dev1"), "적합")

    def test_permit_table(self):
        open(self.pf, "w").write("보내는 쪽\t받는 쪽\t범위\nrole:r36\trole:resource@dev1\tvast.ai 한정\nteam:tfm\tteam:policy\t전체\n")
        self.assertEqual(self.L("role:r36", "role:r33@dev1"), "허가:vast.ai 한정")
        self.assertEqual(self.L("proj:tfm-a", "role:r33@dev1"), "부적합")        # 쌍이 다르면 그대로
        os.utime(self.pf, ns=(1, 2))                                                # 파일이 바뀌면 다시 읽는다
        open(self.pf, "w").write("")
        self.assertEqual(self.L("role:r36", "role:r33@dev1"), "부적합")

    def test_letter_carries_chain_and_is_delivered(self):
        for a in ("role:r36", "role:r33@dev1", "role:lead"):
            self.st.issue_token(a)
        s, _ = self.st.post_letter({"id": "x1", "from": "role:r36", "to": ["role:r33@dev1"], "cc": ["role:lead"],
                                    "subject": "s", "body_md": "b"}, {"admin": False, "address": "role:r36"})
        l = self.st.get_letter("x1")
        self.assertEqual(l["chain"], {"role:r33@dev1": "부적합", "role:lead": "적합"})
        self.assertEqual([x["id"] for x in self.st.board_letters("role:r33@dev1")], ["x1"])   # 막지 않는다
        # 회신(in_reply_to 로 받은 편지의 보낸 이에게)은 적합
        self.st.post_letter({"id": "x2", "from": "role:r33@dev1", "to": ["role:r36"], "in_reply_to": "x1",
                             "subject": "re", "body_md": "b"}, {"admin": False, "address": "role:r33@dev1"})
        self.assertEqual(self.st.get_letter("x2")["chain"], {"role:r36": "적합"})
        self.st.post_letter({"id": "x3", "from": "role:r36", "to": ["role:r33@dev1"], "in_reply_to": "x2",
                             "subject": "re2", "body_md": "b"}, {"admin": False, "address": "role:r36"})
        self.assertEqual(self.st.get_letter("x3")["chain"], {"role:r33@dev1": "적합"})


if __name__ == "__main__":
    unittest.main()
