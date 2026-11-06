# -*- coding: utf-8 -*-
"""폰 웹(web/) × 실제 서버 — Playwright(Node) 로 진짜 브라우저에서 누른다.

node 와 playwright 가 없으면 건너뛴다. 실행:  python3 -m unittest tests.contract.test_web -v
"""
import json
import pathlib
import shutil
import subprocess
import unittest

from tests.contract.harness import TOKENS, LiveServer, tok

HERE = pathlib.Path(__file__).resolve().parent


def have_playwright():
    if not shutil.which("node"):
        return False
    r = subprocess.run(["node", "-e", "require('playwright')"], capture_output=True)
    return r.returncode == 0


@unittest.skipUnless(have_playwright(), "node + playwright 없음")
class WebContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = LiveServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def test_phone_flow(self):
        st, r = self.srv.post({"from": "role:lead", "to": ["role:coordinator"], "subject": "폰 계약",
                               "body_md": "# 폰 계약\n\n폰 계약 본문", "impact": "high"},
                              token=tok("role:lead"))
        self.assertEqual(st, 201)
        lid = r["id"]
        p = subprocess.run(["node", str(HERE / "web_contract.js"), self.srv.url, TOKENS["admin"], lid,
                            "role:coordinator"], capture_output=True, text=True, timeout=120)
        lines = [l for l in p.stdout.splitlines() if l.startswith("{")]
        self.assertTrue(lines, p.stdout + p.stderr)
        res = json.loads(lines[-1])
        self.assertTrue(res["ok"], res)
        # 서버 쪽에서 본 결과
        st, l = self.srv.call("GET", "/v0/letters/" + lid, token=TOKENS["admin"])
        self.assertIn("user", [a["board"] for a in l["acks"]])          # 폰 ack = board user
        st, r = self.srv.call("GET", "/v0/boards/role__coordinator/letters?state=unread", token=tok("role:coordinator"))
        self.assertIn(lid, [x["id"] for x in r["letters"]])            # 세션의 안 읽음은 그대로
        st, s = self.srv.call("GET", "/v0/letters/" + res["sent_id"], token=tok("role:coordinator"))
        self.assertEqual((st, s["from"], s["to"]), (200, "user", ["role:coordinator"]))
        self.assertNotIn(":", res["sent_id"])


if __name__ == "__main__":
    unittest.main()
