import unittest

from server import letterfmt
from server.store import Store
from server.tests.helpers import ROOT

SAMPLE = (ROOT / "reference" / "sample_letter.md").read_text(encoding="utf-8")


class LetterFormatTest(unittest.TestCase):
    def setUp(self):
        self.st = Store(":memory:")
        self.admin = {"admin": True, "address": None}

    def tearDown(self):
        self.st.close()

    def test_parse_sample(self):
        d = letterfmt.parse_markdown(SAMPLE)
        self.assertEqual(d["from"], "role:coordinator")
        self.assertEqual(d["to"], ["role:lead"])
        self.assertEqual(d["cc"], ["proj:p29"])
        self.assertEqual(d["impact"], "high")
        self.assertEqual(d["for_program"], "teams")
        self.assertTrue(d["subject"].startswith("meta → team-infra"))
        self.assertEqual(d["meta"]["needs_review"], False)
        self.assertEqual(list(d["meta"])[:2], ["type", "domain"])

    def test_round_trip_sample_exact(self):
        """볼트 편지 → POST → export 가 원문 + `id:` 한 줄과 같아야 한다."""
        d = letterfmt.parse_markdown(SAMPLE)
        d["id"] = "261104-101500_role__coordinator_000001"
        s, created = self.st.post_letter(d, self.admin)
        self.assertTrue(created)
        md = letterfmt.to_markdown(self.st.get_letter(s["id"]))
        expect = SAMPLE.replace("\n---\n\n", "\nid: %s\n---\n\n" % d["id"], 1)
        if not expect.endswith("\n"):
            expect += "\n"
        self.assertEqual(md, expect)
        # 다시 읽으면 같은 id 로 돌아온다 → 재전송은 중복
        again = letterfmt.parse_markdown(md)
        self.assertEqual(again["id"], d["id"])
        _, created2 = self.st.post_letter(again, self.admin)
        self.assertFalse(created2)

    def test_minimal_letter_gets_heading_and_dates(self):
        s, _ = self.st.post_letter({"from": "role:a", "to": ["role:b", "proj:c"],
                                    "subject": "제목", "body_md": "본문"}, self.admin)
        md = letterfmt.to_markdown(self.st.get_letter(s["id"]))
        self.assertIn("to: [role:b, proj:c]\n", md)
        self.assertNotIn("cc:", md)
        self.assertIn("\n# 제목\n\n본문\n", md)
        created = s["created_at"]
        self.assertIn("created: %s%s%s\n" % (created[2:4], created[5:7], created[8:10]), md)
        self.assertTrue(md.rstrip().endswith("본문"))
        fm = md.split("---\n")[1]
        self.assertTrue(fm.strip().splitlines()[-1].startswith("id: "))


if __name__ == "__main__":
    unittest.main()
