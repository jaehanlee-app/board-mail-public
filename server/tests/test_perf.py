"""부하·장애 시험(tests/load·tests/drills, 세션 G)에서 나온 서버 수정의 회귀 시험."""
import http.client
import json
import random
import tempfile
import time
import pathlib
import unittest

from server import app
from server.store import Store, why_mine
from server.tests.helpers import LiveServer

ADMIN = {"admin": True, "address": None}


class BoardQueryTest(unittest.TestCase):
    """색인으로 바꾼 board_letters 가 옛 규칙(to·cc·접두어 없는 이름·남의 방송)과 똑같이 고르는가."""

    def test_matches_bruteforce_with_paging(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        st = Store(pathlib.Path(tmp.name) / "q.sqlite3")
        self.addCleanup(st.close)
        rnd = random.Random(5)
        names = ["role:a", "proj:a", "role:b", "proj:c", "role:d"]
        for i in range(600):
            frm = rnd.choice(names)
            r = rnd.random()
            if r < 0.1:
                to, cc = ["all"], []
            elif r < 0.2:
                to, cc = ["a"], []                      # 접두어 없는 이름 → role:a·proj:a 모두
            else:
                to = [rnd.choice(names)]
                cc = [rnd.choice(names)] if rnd.random() < 0.3 else []
            st.post_letter({"from": frm, "to": to, "cc": cc, "subject": str(i), "body_md": "x"},
                           ADMIN)
        acked = set()
        for l in st.all_letters(0, 500)[::7]:
            for b in names:
                if why_mine(l, b):
                    st.ack(l["id"], b)
                    acked.add((l["seq"], b))
        first = st.all_letters(0, 500)          # seq 는 연속이 아니다(id 충돌 재시도) — 마지막 seq 로 이어 받는다
        everything = first + st.all_letters(first[-1]["seq"], 500)
        for b in names:
            for unread in (False, True):
                want = [l["seq"] for l in everything if why_mine(l, b)
                        and not (unread and (l["seq"], b) in acked)]
                got, since = [], 0
                while True:
                    page = st.board_letters(b, since, unread, limit=37)
                    if not page:
                        break
                    got += [l["seq"] for l in page]
                    since = page[-1]["seq"]
                self.assertEqual(got, want, (b, unread))


class LetterBriefTest(unittest.TestCase):
    """ack 가 쓰는 가벼운 조회(letter_brief)가 편지 전체와 같은 수신 판정을 내는가."""

    def test_brief_matches_full_letter(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        st = Store(pathlib.Path(tmp.name) / "b.sqlite3")
        self.addCleanup(st.close)
        names = ["role:a", "proj:a", "role:b", "proj:c"]
        cases = [(["all"], []), (["a"], []), (["role:b"], ["proj:c", "role:a"]), (["proj:c"], [])]
        for i, (to, cc) in enumerate(cases):
            for frm in names:
                lid = "brief-%d-%s" % (i, frm.replace(":", "_"))
                st.post_letter({"id": lid, "from": frm, "to": to, "cc": cc, "body_md": "x"}, ADMIN)
                full, brief = st.get_letter(lid), st.letter_brief(lid)
                self.assertEqual((brief["seq"], brief["created_at"]), (full["seq"], full["created_at"]))
                for b in names:
                    self.assertEqual(why_mine(brief, b), why_mine(full, b), (lid, b))
        self.assertIsNone(st.letter_brief("없는-id"))


class KeepAliveTest(unittest.TestCase):
    def setUp(self):
        self.s = LiveServer()
        self.tok = self.s.store.issue_token("role:b")["token"]
        self.admin = self.s.store.issue_token(admin=True)["token"]

    def tearDown(self):
        self.s.close()

    def test_second_request_on_keepalive_is_fast(self):
        """Nagle+지연 ACK 이면 keep-alive 두 번째 요청부터 ~40ms. TCP_NODELAY 면 수 ms."""
        host, port = self.s.srv.server_address
        c = http.client.HTTPConnection(host, port, timeout=10)
        self.addCleanup(c.close)
        h = {"Authorization": "Bearer " + self.admin, "Content-Type": "application/json"}
        lat = []
        for i in range(12):
            body = json.dumps({"from": "role:a", "to": ["role:b"], "id": "ka%02d" % i})
            t0 = time.perf_counter()
            c.request("POST", "/v0/letters", body, h)
            r = c.getresponse()
            r.read()
            c.request("POST", "/v0/letters/ka%02d/ack" % i, "{}",
                      {"Authorization": "Bearer " + self.tok, "Content-Type": "application/json"})
            r = c.getresponse()
            r.read()
            self.assertEqual(r.status, 200)
            lat.append(time.perf_counter() - t0)
        lat.sort()
        self.assertLess(lat[len(lat) // 2], 0.030, lat)

    def test_idle_timeout_is_longer_than_long_poll(self):
        self.assertGreater(app.Handler.timeout, app.MAX_WAIT)


if __name__ == "__main__":
    unittest.main()
