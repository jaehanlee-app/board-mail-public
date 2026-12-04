# -*- coding: utf-8 -*-
"""board_send 409 문구 — 서버가 준 error 코드·message 를 그대로 보이고 코드별 안내를 붙인다(실제 server.app)."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, ROOT)

import board_common as bc  # noqa: E402
import board_send  # noqa: E402
from server.tests.helpers import LiveServer  # noqa: E402


class Send409Test(unittest.TestCase):
    def test_reply_target_mismatch_is_named_and_has_hint(self):
        srv = LiveServer()
        self.addCleanup(srv.close)
        tok = {}
        for ad in ("proj:a", "proj:b", "proj:c"):
            srv.store.create_board(ad)
            tok[ad] = srv.store.issue_token(ad)["token"]
        st, b = srv.req("POST", "/v0/letters", tok["proj:a"],
                        {"from": "proj:a", "to": ["proj:b"], "subject": "s", "body_md": "b", "impact": "low"})
        self.assertIn(st, (200, 201), b)
        # 남끼리 편지(a→b)에 c 가 회신하는데 받는 쪽(c 자신)에 원 발신자 a 가 없다 → reply_target_mismatch
        bad = {"from": "proj:c", "to": ["proj:c"], "cc": [], "subject": "r", "body_md": "b", "impact": "low",
               "for_program": "", "id": "261204-1500_c_reply", "in_reply_to": b["id"]}
        with self.assertRaises(bc.ApiError) as cm:
            bc.Client(srv.base, tok["proj:c"]).post(bad)
        e = cm.exception
        self.assertEqual(e.status, 409)
        out = board_send.explain_409(e.body, bad)
        self.assertIn("reply_target_mismatch", out)
        self.assertIn("in_reply_to", out)
        self.assertNotIn("다른 from 이 이미 썼다", out.split("→")[0])   # 원인을 id 충돌로 오해하게 하는 문구가 아니다
        self.assertIn(bad["id"], out)

    def test_id_conflict_keeps_its_own_hint(self):
        out = board_send.explain_409('{"error":"id_conflict","message":"같은 id 가 다른 발신자로 이미 있다"}', {"id": "x"})
        self.assertIn("id_conflict", out)
        self.assertIn("id 를 바꾸거나", out)

    def test_non_json_body_still_shows_text(self):
        out = board_send.explain_409("proxy says no", {"id": "x"})
        self.assertIn("proxy says no", out)


if __name__ == "__main__":
    unittest.main()
