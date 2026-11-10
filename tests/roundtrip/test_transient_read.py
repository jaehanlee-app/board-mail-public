"""vault_import: 읽기 일시 오류(EDEADLK 등)가 한 파일 때문에 실행 전체를 죽이지 않는다."""
import builtins
import errno
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import vault_import  # noqa: E402


def _letter(i):
    return ("---\\nid: %s\\ntype: handoff\\nfrom: role:coordinator\\nto: role:lead\\ncreated: 261108\\nupdated: 261108\\n"
            "status: open\\nimpact: low\\n---\\n\\n# %s\\n\\n본문.\\n" % (i, i)).replace("\\n", "\n")


class TransientRead(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)
        for i in ("a", "b"):
            (self.d / ("261108_%s.md" % i)).write_text(_letter("261108_" + i), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def _patched_open(self, bad_name, fail_times):
        real = builtins.open
        n = {"c": 0}

        def fake(file, *a, **kw):
            if str(file).endswith(bad_name) and n["c"] < fail_times:
                n["c"] += 1
                raise OSError(errno.EDEADLK, "Resource deadlock avoided")
            return real(file, *a, **kw)
        return fake

    def test_retry_then_ok(self):
        with mock.patch("time.sleep"), mock.patch("builtins.open", self._patched_open("261108_a.md", 2)):
            items, skipped = vault_import.plan(self.d)
        self.assertEqual(len(items), 2)
        self.assertEqual(skipped, [])

    def test_persistent_error_skips_only_that_file(self):
        with mock.patch("time.sleep"), mock.patch("builtins.open", self._patched_open("261108_a.md", 99)):
            items, skipped = vault_import.plan(self.d)
        self.assertEqual([i["rel"] for i in items], ["261108_b.md"])
        self.assertEqual(len(skipped), 1)
        self.assertTrue(skipped[0].get("transient"))
        self.assertIn("261108_a.md", skipped[0]["rel"])

    def test_main_exit_zero_and_log_line(self):
        import io
        import contextlib
        from server.tests.helpers import LiveServer
        srv = LiveServer()
        try:
            admin = srv.store.issue_token(admin=True)["token"]
            buf = io.StringIO()
            with mock.patch("time.sleep"), mock.patch("builtins.open", self._patched_open("261108_a.md", 99)), \
                    contextlib.redirect_stdout(buf):
                rc = vault_import.main([str(self.d), "--server", srv.base, "--token", admin, "--quiet"])
            self.assertEqual(rc, 0)
            self.assertIn("일시 오류 1건 건너뜀", buf.getvalue())
            st, o = srv.req("GET", "/v0/letters/261108_b", admin)
            self.assertEqual(st, 200)
        finally:
            srv.close()


if __name__ == "__main__":
    unittest.main()


class SlowRead(unittest.TestCase):
    def test_timeout_skips_file_and_continues(self):
        import threading
        with tempfile.TemporaryDirectory() as t:
            d = pathlib.Path(t)
            for i in ("a", "b"):
                (d / ("261108_%s.md" % i)).write_text(_letter("261108_" + i), encoding="utf-8")
            gate = threading.Event()
            orig = vault_import._read_once

            def slow(p):
                if str(p).endswith("261108_a.md"):
                    gate.wait(30)           # iCloud 내려받기 멈춤 흉내
                return orig(p)
            real = vault_import.read_text
            with mock.patch.object(vault_import, "_read_once", slow), \
                    mock.patch.object(vault_import, "read_text", lambda p: real(p, timeout=0.3)):
                items, skipped = vault_import.plan(d)
            gate.set()
            self.assertEqual([i["rel"] for i in items], ["261108_b.md"])
            self.assertTrue(skipped and skipped[0].get("transient"))


class AutoDownload(unittest.TestCase):
    def test_transient_read_requests_brctl_once(self):
        import icloud
        icloud._asked.clear()
        tmp = tempfile.TemporaryDirectory()
        d = pathlib.Path(tmp.name)
        (d / "261108_a.md").write_text(_letter("261108_a"), encoding="utf-8")
        real = builtins.open

        def fake(file, *a, **kw):
            if str(file).endswith("261108_a.md"):
                raise OSError(errno.EDEADLK, "Resource deadlock avoided")
            return real(file, *a, **kw)
        calls = []
        with mock.patch("builtins.open", fake), mock.patch("time.sleep"), \
                mock.patch("icloud.subprocess.run", lambda cmd, **kw: calls.append(cmd)), \
                mock.patch("icloud.shutil.which", lambda n: "/usr/bin/brctl"), \
                mock.patch.dict("os.environ", {"BOARD_MAIL_NO_BRCTL": ""}):
            items, skipped = vault_import.plan(d)
            vault_import.plan(d)   # 두 번째 틱 — 같은 파일은 다시 안 부른다
        tmp.cleanup()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:2], ["/usr/bin/brctl", "download"])
        self.assertTrue(skipped[0]["transient"])

    def test_off_switch(self):
        import icloud
        icloud._asked.clear()
        with mock.patch.dict("os.environ", {"BOARD_MAIL_NO_BRCTL": "1"}):
            self.assertFalse(icloud.request_download("/x"))

class SkipDotDirs(unittest.TestCase):
    def test_scan_and_export_index_skip_dot_folders(self):
        import vault_export
        with tempfile.TemporaryDirectory() as t:
            d = pathlib.Path(t)
            (d / "_archive" / ".orig").mkdir(parents=True)
            (d / "261108_a.md").write_text(_letter("261108_a"), encoding="utf-8")
            (d / "_archive" / "261108_b.md").write_text(_letter("261108_b"), encoding="utf-8")
            (d / "_archive" / ".orig" / "261108_a.md").write_text(_letter("261108_a"), encoding="utf-8")
            rels = [p.relative_to(d).as_posix() for p in vault_import.scan(d, True)]
            self.assertEqual(rels, ["261108_a.md", "_archive/261108_b.md"])
            self.assertEqual(sorted(vault_export.index_ids(d)), ["261108_a", "261108_b"])
