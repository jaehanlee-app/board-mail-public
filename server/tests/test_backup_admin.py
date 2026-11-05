import contextlib
import io
import pathlib
import sqlite3
import tempfile
import unittest

from server import admin, backup
from server.store import Store
from server.tests.helpers import LiveServer

ADMIN = {"admin": True, "address": None}


def post(st, i):
    return st.post_letter({"from": "role:a", "to": ["role:b"], "subject": "s%d" % i,
                           "body_md": "b"}, ADMIN)[0]


class BackupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)
        self.db = self.d / "live.sqlite3"

    def tearDown(self):
        self.tmp.cleanup()

    def test_backup_restore_round_trip(self):
        st = Store(self.db)
        ids = [post(st, i)["id"] for i in range(3)]
        st.ack(ids[0], "role:b")
        tok = st.issue_token("role:b")["token"]
        dst, info = backup.backup(self.db, self.d / "bk")        # 서버가 연 채로 백업
        self.assertEqual((info["letters"], info["acks"], info["cursor"]), (3, 1, 3))
        post(st, 99)                                              # 백업 뒤 편지 — 복원하면 사라진다
        st.close()

        target, saved, info2 = backup.restore(dst, self.db)
        self.assertEqual(info2["letters"], 3)
        self.assertTrue(saved and saved.exists())
        self.assertEqual(backup.verify(saved)[1]["letters"], 4)   # 복원 전 DB 보관
        st2 = Store(self.db)
        self.assertEqual([l["id"] for l in st2.board_letters("role:b")], ids)
        self.assertEqual([l["id"] for l in st2.board_letters("role:b", unread=True)], ids[1:])
        self.assertIsNotNone(st2.auth(tok))                       # 토큰도 복원
        # 복원 뒤 새 편지 커서는 이어진다
        self.assertGreater(post(st2, 5)["seq"], 3)
        st2.close()

    def test_restore_keeps_cursor_moving_forward(self):
        """복원 뒤 새 편지 seq 는 복원 **전** DB 가 내준 가장 큰 seq 뒤로 — 앞서 간 커서가 놓치지 않게."""
        st = Store(self.db)
        for i in range(3):
            post(st, i)
        dst, _ = backup.backup(self.db, self.d / "bk")
        for i in range(10, 15):
            post(st, i)                                           # seq 4..8 — 감시가 커서 8 까지 감
        st.close()
        backup.restore(dst, self.db)
        st2 = Store(self.db)
        new = post(st2, 50)
        self.assertGreater(new["seq"], 8)
        self.assertEqual([l["id"] for l in st2.board_letters("role:b", since=8)], [new["id"]])
        st2.close()

    def test_restore_seq_floor_option(self):
        st = Store(self.db)
        post(st, 1)
        dst, _ = backup.backup(self.db, self.d / "bk")
        st.close()
        pathlib.Path(self.db).unlink()                            # 옛 DB 를 잃었다
        for suffix in ("-wal", "-shm"):
            p = pathlib.Path(str(self.db) + suffix)
            if p.exists():
                p.unlink()
        backup.restore(dst, self.db, seq_floor=1000)
        st2 = Store(self.db)
        self.assertEqual(post(st2, 2)["seq"], 1001)

    def test_backup_leaves_single_file(self):
        """백업 폴더에 *.tmp-wal / *.tmp-shm / *-wal 찌꺼기가 남지 않는다(서버 WAL 모드에서도)."""
        st = Store(self.db)
        post(st, 1)
        for _ in range(3):
            dst, _info = backup.backup(self.db, self.d / "bk")
            backup.verify(dst)
        st.close()
        names = sorted(p.name for p in (self.d / "bk").iterdir())
        self.assertTrue(names and all(n.endswith(".sqlite3") for n in names), names)
        c = sqlite3.connect(str(dst))
        self.assertEqual(c.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        c.close()
        target, saved, info = backup.restore(dst, self.db)       # 복원한 DB 는 서버가 다시 WAL 로 연다
        st2 = Store(self.db)
        self.assertEqual(st2.conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        st2.close()

    def test_restore_into_running_server(self):
        """서버 재시작 + 복원 시나리오: 멈춤 → 복원 → 다시 띄움 → 회수."""
        s = LiveServer(str(self.db))
        tok = s.store.issue_token("role:b")["token"]
        a = s.store.issue_token("role:a")["token"]
        st, b = s.req("POST", "/v0/letters", a, {"to": ["role:b"], "subject": "x"})
        dst, _ = backup.backup(self.db, self.d / "bk")
        s.stop()
        backup.restore(dst, self.db)
        s.start()
        st, ib = s.req("GET", "/v0/boards/role__b/letters?state=unread", tok)
        self.assertEqual([x["id"] for x in ib["letters"]], [b["id"]])
        s.close()

    def test_refuses_in_use_db(self):
        st = Store(self.db)
        post(st, 1)
        dst, _ = backup.backup(self.db, self.d / "bk")
        lock = sqlite3.connect(str(self.db))
        lock.execute("BEGIN EXCLUSIVE")
        try:
            with self.assertRaises(SystemExit):
                backup.restore(dst, self.db)
        finally:
            lock.rollback()
            lock.close()
            st.close()

    def test_verify_rejects_garbage(self):
        bad = self.d / "bad.sqlite3"
        bad.write_bytes(b"not a database at all" * 100)
        self.assertFalse(backup.verify(bad)[0])
        other = self.d / "other.sqlite3"
        c = sqlite3.connect(str(other))
        c.execute("CREATE TABLE x(a)")
        c.commit()
        c.close()
        self.assertFalse(backup.verify(other)[0])
        with self.assertRaises(SystemExit):
            backup.restore(bad, self.db)

    def test_keep_rotation(self):
        st = Store(self.db)
        post(st, 1)
        st.close()
        for _ in range(4):
            backup.backup(self.db, self.d / "bk", keep=2)
        self.assertEqual(len(list((self.d / "bk").glob("board-mail-*.sqlite3"))), 2)

    def test_cli(self):
        Store(self.db).close()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(backup.main(["backup", "--db", str(self.db), "--dir",
                                          str(self.d / "bk")]), 0)
        self.assertIn("백업:", out.getvalue())


class AdminCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(pathlib.Path(self.tmp.name) / "a.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = admin.main(["--db", self.db] + list(args))
        return rc, out.getvalue(), err.getvalue()

    def test_issue_list_revoke(self):
        rc, out, _ = self.run_cli("issue", "role:coordinator", "--label", "dev2")
        self.assertEqual(rc, 0)
        token = out.strip()
        self.assertTrue(token.startswith("bmt_"))
        rc, out, _ = self.run_cli("issue", "--admin", "--label", "phone")
        self.assertEqual(rc, 0)
        st = Store(self.db)
        self.assertEqual(st.auth(token), {"admin": False, "address": "role:coordinator"})
        self.assertTrue(st.auth(out.strip())["admin"])
        # DB 에 원문 토큰이 없다
        raw = pathlib.Path(self.db).read_bytes()
        self.assertNotIn(token.encode(), raw)
        st.close()
        rc, out, _ = self.run_cli("list")
        self.assertIn("role:coordinator", out)
        self.assertNotIn(token, out)
        self.assertEqual(self.run_cli("revoke", "1")[0], 0)
        self.assertEqual(self.run_cli("revoke", "1")[0], 1)
        st = Store(self.db)
        self.assertIsNone(st.auth(token))
        st.close()

    def test_import_tokens_file(self):
        f = pathlib.Path(self.tmp.name) / "tokens.json"
        f.write_text('{"admin": "admin-tok-123", "boards": {"proj:x": "x-tok-1234", '
                     '"proj:y": ["y-tok-1234", "y-tok-5678"]}}', encoding="utf-8")
        rc, out, _ = self.run_cli("import", str(f))
        self.assertIn("4", out)
        rc, out, _ = self.run_cli("import", str(f))
        self.assertIn("0", out)                       # 두 번 해도 그대로
        st = Store(self.db)
        self.assertTrue(st.auth("admin-tok-123")["admin"])
        self.assertEqual(st.auth("y-tok-5678")["address"], "proj:y")
        st.close()

    def test_bad_address(self):
        rc, _, err = self.run_cli("issue", "no-colon")
        self.assertEqual(rc, 2)
        self.assertIn("주소", err)


if __name__ == "__main__":
    unittest.main()
