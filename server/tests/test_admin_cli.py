"""board-admin CLI — 로컬 DB 와 --url(/v0/admin) 두 길 모두."""
import contextlib
import io
import json
import os
import pathlib
import subprocess
import tempfile
import unittest

from server import admin
from server.tests.helpers import LiveServer

ROOT = pathlib.Path(__file__).resolve().parents[2]
ADMIN = {"admin": True, "address": None}


class CliBase:
    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = admin.main(self.prefix() + list(args))
        return rc, out.getvalue(), err.getvalue()

    def test_board_token_stats_flow(self):
        rc, out, err = self.cli("board", "create", "proj:new", "--label", "새 자리", "--token")
        self.assertEqual(rc, 0, err)
        self.assertIn("만듦", err)
        tok = out.strip()
        self.assertTrue(tok.startswith("bmt_"))
        rc, out, err = self.cli("board", "create", "proj:new")
        self.assertIn("이미 있음", err)
        rc, out, _ = self.cli("token", "issue", "role:coordinator", "--label", "dev2")
        meta_tok = out.strip()
        self.post_as(meta_tok, {"to": ["proj:new"], "subject": "안녕"})
        self.post_as(meta_tok, {"to": ["proj:new"], "subject": "둘째"})
        rc, out, _ = self.cli("board", "list")
        self.assertEqual(rc, 0)
        line = [l for l in out.splitlines() if l.startswith("proj:new")][0]
        self.assertEqual(line.split()[1:5], ["○", "2", "2", "2"])
        self.assertIn("새 자리", line)
        rc, out, _ = self.cli("board", "list", "--json")
        row = [b for b in json.loads(out) if b["address"] == "proj:new"][0]
        self.assertEqual((row["unread"], row["tokens"]), (2, 1))
        rc, out, _ = self.cli("board", "show", "proj:new")
        self.assertEqual(json.loads(out)["letters"], 2)
        rc, out, _ = self.cli("stats")
        self.assertEqual(rc, 0)
        self.assertIn("편지 2", out)
        self.assertIn("둘째", out)
        rc, out, _ = self.cli("stats", "--json")
        s = json.loads(out)
        self.assertEqual(s["letters"], 2)
        rc, out, _ = self.cli("token", "list", "--address", "proj:new")
        self.assertEqual(len(out.strip().splitlines()), 1)
        self.assertNotIn(tok, out)
        rc, out, _ = self.cli("board", "delete", "proj:new")
        self.assertIn("토큰 1개 폐기", out)
        rc, out, _ = self.cli("board", "list")
        self.assertFalse([l for l in out.splitlines() if l.startswith("proj:new ") and "○" in l])
        rc, out, _ = self.cli("board", "list", "--deleted")
        self.assertIn("삭제", [l for l in out.splitlines() if l.startswith("proj:new")][0])
        rc, _, err = self.cli("board", "delete", "proj:never")
        self.assertEqual(rc, 2)
        rc, out, _ = self.cli("token", "list", "--active")
        self.assertNotIn("proj:new", out)
        tid = [r for r in json.loads(self.cli("token", "list", "--json")[1])
               if r["address"] == "role:coordinator"][0]["id"]
        self.assertEqual(self.cli("token", "revoke", str(tid))[0], 0)
        self.assertEqual(self.cli("token", "revoke", str(tid))[0], 1)


class LocalCliTest(CliBase, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(pathlib.Path(self.tmp.name) / "a.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def prefix(self):
        return ["--db", self.db]

    def post_as(self, tok, body):
        from server.store import Store
        st = Store(self.db)
        try:
            st.post_letter(dict(body, **{"from": st.auth(tok)["address"]}), st.auth(tok))
        finally:
            st.close()

    def test_old_style_commands(self):
        rc, out, _ = self.cli("issue", "role:x")
        self.assertEqual(rc, 0)
        self.assertTrue(out.strip().startswith("bmt_"))
        rc, out, _ = self.cli("list")
        self.assertIn("role:x", out)
        rc, out, _ = self.cli("migrate")
        self.assertIn("스키마 v2", out)

    def test_wrapper_script(self):
        r = subprocess.run([str(ROOT / "server" / "board-admin"), "--db", self.db, "board", "list"],
                           capture_output=True, text=True, cwd="/", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("user", r.stdout)


class HttpCliTest(CliBase, unittest.TestCase):
    def setUp(self):
        self.s = LiveServer()
        self.tmp = tempfile.TemporaryDirectory()
        self.tf = pathlib.Path(self.tmp.name) / "admin.tok"
        self.tf.write_text(self.s.store.issue_token(admin=True)["token"])

    def tearDown(self):
        self.s.close()
        self.tmp.cleanup()

    def prefix(self):
        return ["--url", self.s.base, "--token-file", str(self.tf)]

    def post_as(self, tok, body):
        st, _ = self.s.req("POST", "/v0/letters", tok, body)
        self.assertEqual(st, 201)

    def test_local_only_commands_refused(self):
        self.assertEqual(self.cli("migrate")[0], 2)
        self.assertEqual(self.cli("token", "import", "x.json")[0], 2)

    def test_non_admin_token_refused(self):
        self.tf.write_text(self.s.store.issue_token("role:coordinator")["token"])
        rc, _, err = self.cli("stats")
        self.assertEqual(rc, 2)
        self.assertIn("관리자", err)


if __name__ == "__main__":
    unittest.main()
