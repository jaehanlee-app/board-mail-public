"""스키마 판·마이그레이션 · 백업 찌꺼기 · 내부 meta 숨김."""
import pathlib
import sqlite3
import tempfile
import unittest

from server import backup, letterfmt, store as store_mod
from server.store import Store, StoreError

ADMIN = {"admin": True, "address": None}


def make_v1_db(path):
    """v1 서버(스키마 1)가 만든 것과 같은 DB 를 만든다."""
    c = sqlite3.connect(str(path))
    c.executescript(store_mod.SCHEMA_V1)
    c.execute("INSERT INTO meta VALUES ('schema_version', '1')")
    c.execute("INSERT INTO tokens(token_hash, address, is_admin, label, created_at)"
              " VALUES ('h1', 'role:coordinator', 0, '', '2026-11-05T10:00:00.000+09:00')")
    for i, st in enumerate(["open", "done", None]):
        meta = '{"status": "%s"}' % st if st else "{}"
        c.execute("INSERT INTO letters(id, from_addr, subject, body_md, meta_json, created_at,"
                  " created_ms) VALUES (?, 'role:coordinator', 's', 'b', ?, '2026-11-05T10:00:00.000+09:00',"
                  " 0)", ("old-%d" % i, meta))
        c.execute("INSERT INTO recipients VALUES (?, 'role:lead', 'to', 0)", (i + 1,))
    c.execute("INSERT INTO letters(id, from_addr, created_at, created_ms)"
              " VALUES ('old-b', 'role:x', '2026-11-05T10:00:00.000+09:00', 0)")
    c.execute("INSERT INTO recipients VALUES (4, 'all', 'to', 0)")
    c.execute("INSERT INTO acks VALUES (1, 'role:lead', '2026-11-05T10:01:00.000+09:00', 60000)")
    c.commit()
    c.close()


class SchemaTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_fresh_db_is_latest(self):
        st = Store(self.d / "new.sqlite3")
        self.assertEqual(st.schema_version(), store_mod.SCHEMA_VERSION)
        self.assertIsNone(st.migration_backup)                 # 빈 DB 는 사본 안 뜸
        st.close()

    def test_migrate_v1_to_v2_keeps_data(self):
        db = self.d / "old.sqlite3"
        make_v1_db(db)
        st = Store(db)
        try:
            self.assertEqual(st.schema_version(), 2)
            self.assertTrue(st.migration_backup and pathlib.Path(st.migration_backup).exists())
            ok, info = backup.verify(st.migration_backup)
            self.assertEqual(info["letters"], 4)               # 옛 사본은 v1 그대로
            self.assertEqual([st.get_letter("old-%d" % i)["status"] for i in range(3)],
                             ["open", "done", "open"])
            self.assertEqual(st.board_info("role:coordinator")["first_seq"], 0)   # 토큰 주소 → 게시판
            ls = st.board_letters("role:lead")
            self.assertEqual([l["id"] for l in ls], ["old-0", "old-1", "old-2", "old-b"])
            self.assertEqual([l["id"] for l in st.board_letters("role:lead", unread=True)],
                             ["old-1", "old-2", "old-b"])
            s, created = st.post_letter({"from": "role:coordinator", "to": ["role:lead"]}, ADMIN)
            self.assertEqual(s["seq"], 5)                       # 커서 이어짐
        finally:
            st.close()
        # 다시 열어도 그대로(멱등), 사본 또 안 뜸
        st = Store(db)
        self.assertIsNone(st.migration_backup)
        self.assertEqual(st.schema_version(), 2)
        st.close()

    def test_refuses_newer_schema(self):
        db = self.d / "future.sqlite3"
        Store(db).close()
        c = sqlite3.connect(str(db))
        c.execute("UPDATE meta SET value = '99' WHERE key = 'schema_version'")
        c.commit()
        c.close()
        with self.assertRaises(StoreError) as cm:
            Store(db)
        self.assertEqual(cm.exception.code, "schema_too_new")

    def test_failed_migration_rolls_back(self):
        db = self.d / "broken.sqlite3"
        make_v1_db(db)

        def boom(c):
            c.execute("CREATE TABLE half_done(x)")
            raise RuntimeError("마이그레이션 도중 실패")
        old = store_mod.MIGRATIONS
        store_mod.MIGRATIONS = [(2, boom)]
        try:
            with self.assertRaises(RuntimeError):
                Store(db)
        finally:
            store_mod.MIGRATIONS = old
        c = sqlite3.connect(str(db))
        self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], "1")
        self.assertIsNone(c.execute("SELECT name FROM sqlite_master WHERE name='half_done'").fetchone())
        c.close()
        st = Store(db)                                         # 고친 코드로는 올라간다
        self.assertEqual(st.schema_version(), 2)
        st.close()

    def test_backup_leaves_no_wal_shm(self):
        db = self.d / "live.sqlite3"
        st = Store(db)
        st.post_letter({"from": "role:a", "to": ["role:b"]}, ADMIN)
        dst, _ = backup.backup(db, self.d / "bk")
        names = sorted(p.name for p in (self.d / "bk").iterdir())
        self.assertEqual(names, [dst.name])
        st.close()

    def test_vault_fmt_meta_hidden_in_export(self):
        st = Store(":memory:")
        s, _ = st.post_letter({"from": "role:a", "to": ["role:b"], "subject": "t",
                               "meta": {"type": "handoff", "vault_fmt": "1i"}}, ADMIN)
        md = letterfmt.to_markdown(st.get_letter(s["id"]))
        self.assertIn("type: handoff", md)
        self.assertNotIn("vault_fmt", md)
        st.close()


if __name__ == "__main__":
    unittest.main()
