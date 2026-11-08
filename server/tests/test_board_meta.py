"""조직 정보(team·lead·is_lead·display_name) — 게시판 목록 응답에 필드 추가(하위 호환)."""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

from server.tests.helpers import LiveServer, ROOT

TEAM = """---
type: dashboard
scope: role:team-x
---

# 팀 X

## 명단
| 팀원 | 일 |
|---|---|
| `proj:x-one` | a |
| `role:res@dev2` · `@dev3` | b |
| ~~`proj:x-gone`~~ | 퇴장 |
"""


class BoardMeta(unittest.TestCase):
    def setUp(self):
        self.s = LiveServer()
        self.admin = self.s.store.issue_token(admin=True)["token"]
        self.tok = self.s.store.issue_token("proj:x-one")["token"]

    def tearDown(self):
        self.s.close()

    def test_defaults_then_set(self):
        st, o = self.s.req("GET", "/v0/boards", self.admin)
        e = [b for b in o["boards"] if b["address"] == "proj:x-one"][0]
        self.assertEqual((e["team"], e["lead"], e["is_lead"], e["display_name"]), ("", "", False, ""))
        entries = [{"address": "role:team-x", "team": "x", "lead": "role:team-x", "display_name": "엑스 팀장"},
                   {"address": "proj:x-one", "team": "x", "lead": "role:team-x"}]
        st, o = self.s.req("POST", "/v0/admin/boards/meta", self.admin, {"entries": entries})
        self.assertEqual((st, o["count"]), (200, 2))
        st, o = self.s.req("GET", "/v0/boards", self.admin)
        by = {b["address"]: b for b in o["boards"]}
        self.assertTrue(by["role:team-x"]["is_lead"])          # 게시판이 없던 팀장도 목록에 소속과 함께
        self.assertEqual(by["role:team-x"]["display_name"], "엑스 팀장")
        self.assertEqual((by["proj:x-one"]["team"], by["proj:x-one"]["is_lead"]), ("x", False))
        # 자기 게시판만 보는 직원 토큰 · 단건 · 관리자 목록에도 같은 필드
        st, o = self.s.req("GET", "/v0/boards", self.tok)
        self.assertEqual(o["boards"][0]["lead"], "role:team-x")
        st, o = self.s.req("GET", "/v0/boards/proj%3Ax-one", self.admin)
        self.assertEqual(o["team"], "x")
        st, o = self.s.req("GET", "/v0/admin/boards", self.admin)
        self.assertIn("is_lead", o["boards"][0])
        # 통째로 교체: 없어진 주소는 빈 값으로 돌아간다
        self.s.req("POST", "/v0/admin/boards/meta", self.admin, {"entries": entries[:1]})
        st, o = self.s.req("GET", "/v0/boards/proj%3Ax-one", self.admin)
        self.assertEqual(o["team"], "")

    def test_admin_only_and_validation(self):
        st, _ = self.s.req("POST", "/v0/admin/boards/meta", self.tok, {"entries": []})
        self.assertIn(st, (401, 403))
        st, _ = self.s.req("POST", "/v0/admin/boards/meta", self.admin, {"entries": "x"})
        self.assertEqual(st, 400)
        st, _ = self.s.req("POST", "/v0/admin/boards/meta", self.admin, {"entries": [{"address": "bad addr"}]})
        self.assertEqual(st, 400)


class TeamMapTool(unittest.TestCase):
    def test_build_and_push(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import team_map
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "x.md").write_text(TEAM, encoding="utf-8")
            (pathlib.Path(d) / "README.md").write_text("# 팀제\n", encoding="utf-8")   # scope 없음 → 건너뜀
            got = {e["address"]: e for e in team_map.build(d)}
            self.assertEqual(set(got), {"role:team-x", "proj:x-one", "role:res@dev2", "role:res", "role:res@dev3"})
            self.assertEqual(got["proj:x-one"]["team"], "x")
            self.assertEqual(got["proj:x-one"]["lead"], "role:team-x")
            srv = LiveServer()
            try:
                admin = srv.store.issue_token(admin=True)["token"]
                env = dict(os.environ, BOARD_MAIL_URL=srv.base, BOARD_MAIL_ADMIN_TOKEN=admin, PYTHONIOENCODING="utf-8")
                r = subprocess.run([sys.executable, str(ROOT / "tools" / "team_map.py"), d], env=env,
                                   cwd=str(ROOT), capture_output=True, text=True, timeout=40)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                st, o = srv.req("GET", "/v0/boards/proj%3Ax-one", admin)
                self.assertEqual(o["lead"], "role:team-x")
            finally:
                srv.close()


if __name__ == "__main__":
    unittest.main()


class TeamMapState(unittest.TestCase):
    def test_state_skips_unchanged(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import team_map
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "x.md").write_text(TEAM, encoding="utf-8")
            st = pathlib.Path(d) / "st.json"
            srv = LiveServer()
            try:
                admin = srv.store.issue_token(admin=True)["token"]
                args = [d, "--server", srv.base, "--token", admin, "--state", str(st)]
                self.assertEqual(team_map.main(args), 0)
                self.assertTrue(st.is_file())
                srv.store.set_board_meta([])                      # 서버 값을 비워도 — 안 바뀌었으니 다시 안 보낸다
                self.assertEqual(team_map.main(args), 0)
                _, o = srv.req("GET", "/v0/boards/proj%3Ax-one", admin)
                self.assertEqual(o["team"], "")
                (pathlib.Path(d) / "x.md").write_text(TEAM + "\n| `proj:x-two` | c |\n", encoding="utf-8")
                self.assertEqual(team_map.main(args), 0)          # 팀 한 장이 바뀌면 다시 보낸다
                _, o = srv.req("GET", "/v0/boards/proj%3Ax-one", admin)
                self.assertEqual(o["team"], "x")
                self.assertEqual(o["display_name"], "proj:x-one")  # 모르는 주소는 주소 그대로
            finally:
                srv.close()


class ExistingV2Db(unittest.TestCase):
    def test_board_meta_created_on_existing_v2_db(self):
        """이미 스키마 v2 인 운영 DB(board_meta 없음)를 열어도 표가 생긴다 — 첫 병합 때 500 이 났던 자리."""
        import sqlite3
        s = LiveServer()
        try:
            db = s.db
            s.stop()
            c = sqlite3.connect(db)
            c.execute("DROP TABLE board_meta")
            c.commit()
            c.close()
            s.start()
            admin = s.store.issue_token(admin=True)["token"]
            st, o = s.req("GET", "/v0/boards", admin)
            self.assertEqual(st, 200)
            st, _ = s.req("POST", "/v0/admin/boards/meta", admin, {"entries": []})
            self.assertEqual(st, 200)
        finally:
            s.close()
