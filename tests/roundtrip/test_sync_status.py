"""vault_import --sync-status: 볼트 닫힘 → 게시판 반영(한 방향), by=vault-sync."""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def _letter(i, status):
    return ("---\nid: %s\ntype: handoff\nfrom: role:coordinator\nto: role:lead\ncreated: 261108\nupdated: 261108\n"
            "status: %s\nimpact: low\n---\n\n# %s\n\n본문.\n" % (i, status, i))


class SyncStatus(unittest.TestCase):
    def test_one_way(self):
        from server.tests.helpers import LiveServer
        srv = LiveServer()
        tmp = tempfile.TemporaryDirectory()
        try:
            vault = pathlib.Path(tmp.name)
            admin = srv.store.issue_token(admin=True)["token"]
            env = dict(os.environ, BOARD_MAIL_URL=srv.base, BOARD_MAIL_ADMIN_TOKEN=admin, PYTHONIOENCODING="utf-8")

            def imp(*extra):
                return subprocess.run([sys.executable, str(ROOT / "tools" / "vault_import.py"), str(vault),
                                       "--ack", "closed", "--quiet"] + list(extra),
                                      env=env, cwd=str(ROOT), capture_output=True, text=True, timeout=60)

            def write(i, st):
                (vault / ("261108_%s.md" % i)).write_text(_letter("261108_" + i, st), encoding="utf-8")

            def status(i):
                import tools.boardhttp as bh
                _, o = bh.Client(srv.base, admin).req("GET", "/v0/letters/261108_" + i)
                return o["status"]

            def setst(i, st):
                import tools.boardhttp as bh
                bh.Client(srv.base, admin).req("POST", "/v0/letters/261108_%s/status" % i, {"status": st, "by": "x"})

            for i in ("a", "b", "c"):
                write(i, "open")
            self.assertEqual(imp().returncode, 0)
            # a: 볼트에서 done 으로 닫음 / b: 게시판에서만 닫음 / c: 그대로 open
            write("a", "done")
            setst("b", "replied")
            r = imp("--sync-status")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("status 반영 1 · 오류 0", r.stdout)
            self.assertEqual(status("a"), "done")
            self.assertEqual(status("b"), "replied")   # 게시판에서만 닫힌 건 그대로
            self.assertEqual(status("c"), "open")
            # 볼트가 open 으로 되돌아와도(또는 게시판이 닫힌 뒤) 거꾸로 되살리지 않는다
            write("a", "open")
            r = imp("--sync-status")
            self.assertEqual(status("a"), "done")
            self.assertIn("status 반영 0 · 오류 0", r.stdout)
            # 플래그 없으면 안 바뀐다
            write("c", "done")
            imp()
            self.assertEqual(status("c"), "open")
        finally:
            srv.close() if hasattr(srv, "close") else None
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
