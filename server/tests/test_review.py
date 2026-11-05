"""자체 검토 라운드에서 찾은 결함의 재발 방지 시험."""
import json
import pathlib
import sqlite3
import tempfile
import threading
import time
import unittest

from server import letterfmt, masking, store as store_mod
from server.store import Store, StoreError
from server.tests.helpers import LiveServer

ADMIN = {"admin": True, "address": None}


class Round1Test(unittest.TestCase):
    # 1. 마스킹 제곱 시간
    def test_masking_is_linear_on_1mb_pathological_input(self):
        cases = {
            "a.": "a." * 512 * 1024,
            "v1.": "v1." * 350000,
            "token-run": "token" * 210000,
            "url-ish": "http://a" * 130000,
            "pem-no-end": "-----BEGIN RSA PRIVATE KEY-----\n" * 33000,
            "kv-repeat": "password=" * 116000,
        }
        for name, text in cases.items():
            t0 = time.monotonic()
            masking.mask_text(text)
            self.assertLess(time.monotonic() - t0, 3.0, name)

    def test_masking_still_masks_after_rewrite(self):
        out, n = masking.mask_text("my_api_key = 'abcdefgh12345' 그리고 db_password: hunter2hunter2"
                                   "\nhttps://bob:" + "p" * 12 + "@host/x")
        self.assertEqual(n, 3, out)
        self.assertIn("my_api_key = '[MASKED]'", out)
        self.assertIn("db_password: [MASKED]", out)
        self.assertIn("https://bob:[MASKED]@host", out)
        pem = "-----BEGIN PRIVATE KEY-----\nAAA\n-----END PRIVATE KEY-----"
        out, n = masking.mask_text("a\n%s\nb\n%s\nc" % (pem, pem))
        self.assertEqual((n, out), (2, "a\n[MASKED]\nb\n[MASKED]\nc"))

    # 2. BEGIN 실패 시 쓰기 잠금 새는 것
    def test_failed_begin_releases_write_lock(self):
        tmp = tempfile.TemporaryDirectory()
        db = pathlib.Path(tmp.name) / "x.sqlite3"
        st = Store(db)
        st.conn.execute("PRAGMA busy_timeout = 100")
        other = sqlite3.connect(str(db), isolation_level=None)
        other.execute("BEGIN IMMEDIATE")
        st.release()
        old_open = st._open

        def quick_open():
            c = old_open()
            c.execute("PRAGMA busy_timeout = 100")
            return c
        st._open = quick_open
        with self.assertRaises(sqlite3.OperationalError):
            st.post_letter({"from": "role:a", "to": ["role:b"]}, ADMIN)
        self.assertFalse(st._write_lock.locked())
        other.execute("ROLLBACK")
        other.close()
        done = []
        th = threading.Thread(target=lambda: done.append(
            st.post_letter({"from": "role:a", "to": ["role:b"]}, ADMIN)))
        th.start()
        th.join(5)
        self.assertTrue(done, "잠금이 새서 다음 쓰기가 멈췄다")
        st.close()
        tmp.cleanup()

    # 3. 일괄 올리기 도중 500 → 재시도 중복
    def test_deep_meta_is_400_and_batch_continues(self):
        s = LiveServer()
        try:
            tok = s.store.issue_token("role:a")["token"]
            deep = {}
            cur = deep
            for _ in range(900):
                cur["x"] = {}
                cur = cur["x"]
            st, r = s.req("POST", "/v0/letters", tok, {"to": ["role:b"], "meta": deep})
            self.assertEqual((st, r["error"]), (400, "bad_request"))
            items = [{"to": ["role:b"], "subject": "one"}, {"to": ["role:b"], "meta": deep},
                     {"to": ["role:b"], "subject": "three"}]
            st, r = s.req("POST", "/v0/letters/batch", tok, {"letters": items})
            self.assertEqual((st, r["created"], r["errors"]), (200, 2, 1))
            _, page = s.req("GET", "/v0/letters", s.store.issue_token(admin=True)["token"])
            self.assertEqual([x["subject"] for x in page["letters"]], ["one", "three"])
        finally:
            s.close()

    # 4. 다른 프로세스 쓰기 뒤 통계 캐시
    def test_stats_cache_expires_for_external_writes(self):
        tmp = tempfile.TemporaryDirectory()
        db = pathlib.Path(tmp.name) / "c.sqlite3"
        server_store = Store(db)
        a, _ = server_store.post_letter({"from": "role:a", "to": ["role:b"]}, ADMIN)
        self.assertEqual(server_store.board_stats("role:b")["unread"], 1)
        cli = Store(db)                                   # board-admin 로컬 같은 다른 연결
        cli.ack(a["id"], "role:b")
        cli.close()
        old = store_mod.STATS_TTL
        store_mod.STATS_TTL = 0.2
        try:
            time.sleep(0.25)
            self.assertEqual(server_store.board_stats("role:b")["unread"], 0)
        finally:
            store_mod.STATS_TTL = old
            server_store.close()
            tmp.cleanup()

    # 5. ack_many 가 본문을 읽지 않는다(큰 편지) — 결과가 맞는지
    def test_ack_many_with_big_letters(self):
        st = Store(":memory:")
        ids = [st.post_letter({"from": "role:a", "to": ["role:b"], "body_md": "z" * 300000}, ADMIN)[0]["id"]
               for _ in range(20)]
        bc = st.post_letter({"from": "role:a", "to": ["all"]}, ADMIN)[0]["id"]
        r = st.ack_many("role:b", "role:b", ids=ids[:5] + [bc, "nope"])
        self.assertEqual((r["acked"], r["not_found"]), (6, ["nope"]))
        r = st.ack_many("role:b", "role:b", until=10 ** 9)
        self.assertEqual(r["acked"], 15)
        self.assertEqual(st.board_stats("role:b")["unread"], 0)
        st.close()

    # 6. 쪽 바이트 상한이 JSON 이스케이프를 셈
    def test_page_cap_counts_json_escaping(self):
        st = Store(":memory:")
        body = '"' * 200000                            # JSON 으로 400KB
        for _ in range(6):
            st.post_letter({"from": "role:a", "to": ["role:b"], "body_md": body}, ADMIN)
        page = st.board_letters("role:b", max_bytes=1000000)
        size = len(json.dumps(page, ensure_ascii=False).encode("utf-8"))
        self.assertLessEqual(size, 1000000 + 4096)
        self.assertTrue(st.truncated())
        st.close()

    def test_restore_refuses_while_server_process_running(self):
        """다른 프로세스의 서버가 DB 를 열고 있으면 복원 거부, SIGTERM 으로 멈추면 된다(세션 G 훈련)."""
        import signal
        from server import backup
        from server.loadtest import ServerProc, free_port
        tmp = tempfile.TemporaryDirectory()
        db = pathlib.Path(tmp.name) / "live.sqlite3"
        st = Store(db)
        st.post_letter({"from": "role:a", "to": ["role:b"]}, ADMIN)
        st.close()
        bk, _ = backup.backup(db, pathlib.Path(tmp.name) / "bk")
        srv = ServerProc(db, free_port(), pathlib.Path(tmp.name) / "s.log")
        srv.start()
        try:
            with self.assertRaises(SystemExit):
                backup.restore(bk, db)                  # 서버가 돌고 있다 — 거부
        finally:
            srv.stop(signal.SIGTERM)
        self.assertEqual(srv.p.returncode, 0)          # 깨끗이 끝났다
        self.assertFalse(pathlib.Path(str(db) + "-shm").exists())
        backup.restore(bk, db)
        tmp.cleanup()

    def test_restore_ignores_stale_shm_after_kill(self):
        import signal
        from server import backup
        from server.loadtest import ServerProc, free_port
        tmp = tempfile.TemporaryDirectory()
        db = pathlib.Path(tmp.name) / "live.sqlite3"
        Store(db).close()
        bk, _ = backup.backup(db, pathlib.Path(tmp.name) / "bk")
        srv = ServerProc(db, free_port(), pathlib.Path(tmp.name) / "s.log")
        srv.start()
        srv.stop(signal.SIGKILL)
        self.assertTrue(pathlib.Path(str(db) + "-shm").exists())   # 죽은 서버의 찌꺼기
        backup.restore(bk, db)                          # 아무도 안 쥐었으니 막지 않는다
        tmp.cleanup()

    # 7. 줄 끝이 섞인 파일·BOM 왕복
    def test_mixed_line_endings_and_bom_round_trip(self):
        base = ("---\nfrom: role:a\r\nto: role:b\ntype: handoff\r\n---\n\n# 제목\r\n본문\n끝\r\n")
        st = Store(":memory:")
        for text, with_id in ((base, False), ("﻿" + base, False),
                              (base.replace("type: handoff\r\n", "type: handoff\r\nid: q-1\n"), True)):
            d = letterfmt.parse_markdown(text)
            d.setdefault("id", "m-%d" % len(text))
            s, _ = st.post_letter(d, ADMIN)
            md = letterfmt.to_markdown(st.get_letter(s["id"]))
            if with_id:
                self.assertEqual(md, text)
            else:
                bom = "﻿" if text.startswith("﻿") else ""
                body = text[len(bom):]
                i = body.index("---\n\n#")
                self.assertEqual(md, bom + body[:i] + "id: %s\n" % s["id"] + body[i:])
        st.close()


if __name__ == "__main__":
    unittest.main()
