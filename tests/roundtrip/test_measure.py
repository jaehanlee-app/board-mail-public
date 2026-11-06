"""tools/measure.py — 실제 서버에서 지연·미확인·누락 후보·의심 중복."""
import datetime as dt
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT))

from server.tests.helpers import LiveServer  # noqa: E402
import boardhttp  # noqa: E402
import measure  # noqa: E402


class Measure(unittest.TestCase):
    def test_measure(self):
        srv = LiveServer()
        try:
            st = srv.store
            admin = st.issue_token(admin=True)["token"]
            a = st.issue_token("role:a")["token"]
            b = st.issue_token("role:b")["token"]
            st.issue_token("proj:c")
            s, r1 = srv.req("POST", "/v0/letters", token=a, body={"to": ["role:b"], "cc": ["proj:c"], "subject": "x", "body_md": "1"})
            s, r2 = srv.req("POST", "/v0/letters", token=a, body={"to": ["all"], "subject": "방송", "body_md": "2"})
            s, r3 = srv.req("POST", "/v0/letters", token=a, body={"to": ["role:b"], "subject": "x", "body_md": "1"})  # 내용 같은 재전송(id 없음)
            for lid in (r1["id"], r2["id"]):
                self.assertEqual(srv.req("POST", "/v0/letters/%s/ack" % lid, token=b)[0], 200)
            cli = boardhttp.Client(srv.base, admin)
            boards = [x["address"] for x in cli.req("GET", "/v0/boards")[1]["boards"]]
            letters = [lt for lt, _ in cli.paged("/v0/letters", "0")]
            unread = measure.unread_map(cli, boards)
            r = measure.measure(letters, boards, late=600, unread=unread)
            self.assertEqual(r["letters"], 3)
            self.assertEqual(r["latency"]["n"], 2)                       # b 가 두 통 확인
            self.assertLess(r["latency"]["max_s"], 30)
            self.assertEqual(sorted((u["id"], u["board"]) for u in r["unacked_recent"]),
                             sorted([(r1["id"], "proj:c"), (r2["id"], "proj:c"), (r3["id"], "role:b")]
                                    + [(r2["id"], "user")] * ("user" in boards)))   # v1: 폰 user 도 방송을 받는다
            self.assertEqual(r["missing_candidates"], [])
            self.assertEqual(r["suspected_duplicates"], [[r1["id"], r3["id"]]])
            later = dt.datetime.now(measure.KST) + dt.timedelta(hours=1)
            r = measure.measure(letters, boards, late=600, now=later, unread=unread)
            self.assertEqual(len(r["missing_candidates"]), 3 + ("user" in boards))
            self.assertEqual(measure.measure(letters, boards, only={"role:b"})["latency"]["n"], 2)
        finally:
            srv.close()


if __name__ == "__main__":
    unittest.main()
