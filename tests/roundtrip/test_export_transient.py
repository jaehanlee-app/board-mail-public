"""vault_export: iCloud 일시 오류(EDEADLK 등)가 한 편지 때문에 실행 전체를 실패시키지 않는다."""
import contextlib
import errno
import io
import json
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import vault_export  # noqa: E402
import vault_import  # noqa: E402


def _letter(i):
    return ("---\nid: %s\ntype: handoff\nfrom: role:coordinator\nto: role:lead\ncreated: 261108\nupdated: 261108\n"
            "status: open\nimpact: low\n---\n\n# %s\n\n본문.\n" % (i, i))


class ExportTransient(unittest.TestCase):
    def setUp(self):
        from server.tests.helpers import LiveServer
        self.tmp = tempfile.TemporaryDirectory()
        self.src = pathlib.Path(self.tmp.name) / "src"
        self.out = pathlib.Path(self.tmp.name) / "out"
        self.src.mkdir()
        for i in ("a", "b", "c"):
            (self.src / ("261108_%s.md" % i)).write_text(_letter("261108_" + i), encoding="utf-8")
        self.srv = LiveServer()
        self.admin = self.srv.store.issue_token(admin=True)["token"]
        with contextlib.redirect_stdout(io.StringIO()):
            vault_import.main([str(self.src), "--server", self.srv.base, "--token", self.admin, "--quiet"])

    def tearDown(self):
        self.srv.close()
        self.tmp.cleanup()

    def _export(self, extra=()):
        state = pathlib.Path(self.tmp.name) / "st.json"
        buf = io.StringIO()
        with mock.patch("time.sleep"), contextlib.redirect_stdout(buf):
            rc = vault_export.main([str(self.out), "--server", self.srv.base, "--token", self.admin,
                                    "--state", str(state)] + list(extra))
        return rc, buf.getvalue(), state

    def _flaky_write(self, bad_name, fail_times):
        real = vault_export.write_atomic
        n = {"c": 0}

        def fake(path, text):
            if str(path).endswith(bad_name) and n["c"] < fail_times:
                n["c"] += 1
                raise OSError(errno.EDEADLK, "Resource deadlock avoided")
            return real(path, text)
        return fake

    def test_retry_then_ok(self):
        with mock.patch.object(vault_export, "write_atomic", self._flaky_write("261108_a.md", 2)):
            rc, out, _ = self._export()
        self.assertEqual(rc, 0)
        self.assertNotIn("일시 오류", out)
        self.assertTrue((self.out / "261108_a.md").is_file())

    def test_persistent_skips_only_that_letter_and_exit_zero(self):
        with mock.patch.object(vault_export, "write_atomic", self._flaky_write("261108_a.md", 99)):
            rc, out, state = self._export()
        self.assertEqual(rc, 0)
        self.assertIn("일시 오류 1건 건너뜀", out)
        self.assertFalse((self.out / "261108_a.md").exists())
        self.assertTrue((self.out / "261108_b.md").is_file() and (self.out / "261108_c.md").is_file())
        st = json.loads(state.read_text(encoding="utf-8"))
        self.assertEqual(st["fails"], {})                     # 일시 오류는 실패 횟수에 안 센다
        rc, out, _ = self._export()                           # 다음 틱 — 이번엔 된다
        self.assertEqual(rc, 0)
        self.assertTrue((self.out / "261108_a.md").is_file())

    def test_slow_io_times_out(self):
        gate = threading.Event()

        def slow():
            gate.wait(30)
        with self.assertRaises(vault_export.IOTimeout):
            vault_export.retry_io(slow, timeout=0.2)
        gate.set()

    def test_real_difference_still_exit_one(self):
        self._export()
        (self.out / "261108_b.md").write_text("다른 내용", encoding="utf-8")
        (pathlib.Path(self.tmp.name) / "st.json").unlink()    # 처음부터 다시 대조
        rc, out, _ = self._export()
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
