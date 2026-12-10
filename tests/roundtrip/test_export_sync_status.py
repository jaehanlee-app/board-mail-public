"""vault_export --sync-status: 서버가 닫은 편지를 볼트 파일의 `status: open` 한 줄만 고쳐 맞춘다 (261211 묵은 high 허위 🔴)."""
import contextlib
import io
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import boardhttp  # noqa: E402
import vault_export  # noqa: E402
import vault_import  # noqa: E402

LID = "261108_a"


def _letter(i):
    return ("---\nid: %s\ntype: handoff\nfrom: role:coordinator\nto: role:lead\ncreated: 261108\nupdated: 261108\n"
            "status: open\nimpact: high\n---\n\n# %s\n\nstatus: open 라는 본문 줄은 건드리지 않는다.\n" % (i, i))


class SyncStatus(unittest.TestCase):
    def setUp(self):
        from server.tests.helpers import LiveServer
        self.tmp = tempfile.TemporaryDirectory()
        t = pathlib.Path(self.tmp.name)
        self.src, self.out = t / "src", t / "out"
        self.src.mkdir()
        for i in ("a", "b"):
            (self.src / ("261108_%s.md" % i)).write_text(_letter("261108_" + i), encoding="utf-8")
        self.srv = LiveServer()
        self.admin = self.srv.store.issue_token(admin=True)["token"]
        with contextlib.redirect_stdout(io.StringIO()):
            vault_import.main([str(self.src), "--server", self.srv.base, "--token", self.admin, "--quiet"])
            self._export()

    def tearDown(self):
        self.srv.close()
        self.tmp.cleanup()

    def _export(self, extra=()):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = vault_export.main([str(self.out), "--server", self.srv.base, "--token", self.admin] + list(extra))
        return rc, buf.getvalue()

    def _close(self, lid, status="done"):
        boardhttp.Client(self.srv.base, self.admin).req("POST", "/v0/letters/%s/status" % lid, {"status": status})

    def test_unit(self):
        f = vault_export._status_synced
        txt = _letter("x")
        new = f(txt, "done")
        self.assertIn("\nstatus: done\n", new)
        self.assertIn("status: open 라는 본문 줄", new)          # 본문은 그대로
        self.assertEqual(new.replace("status: done", "status: open", 1), txt)
        self.assertIsNone(f(txt, "open"))
        self.assertIsNone(f(txt, None))
        self.assertIsNone(f(new, "done"))                         # 이미 닫힘 — 다시 열지도 덮지도 않음
        self.assertIsNone(f("본문만\nstatus: open\n", "done"))     # frontmatter 없음

    def test_without_flag_leaves_file(self):
        self._close(LID)
        rc, out = self._export()
        self.assertIn("status: open", (self.out / (LID + ".md")).read_text(encoding="utf-8").split("---")[1])

    def test_sync_flag_fixes_only_closed_letter(self):
        self._close(LID)
        rc, out = self._export(["--sync-status"])
        self.assertEqual(rc, 0, out)
        a = (self.out / (LID + ".md")).read_text(encoding="utf-8")
        b = (self.out / "261108_b.md").read_text(encoding="utf-8")
        self.assertIn("\nstatus: done\n", a.split("\n---")[0])
        self.assertIn("\nstatus: open\n", b.split("\n---")[0])
        self.assertIn("status 맞춤 1건", out)
        rc, out = self._export(["--sync-status"])                  # 멱등
        self.assertNotIn("status 맞춤", out)

    def test_check_counts_without_writing(self):
        self._close(LID)
        before = (self.out / (LID + ".md")).read_text(encoding="utf-8")
        rc, out = self._export(["--check", "--sync-status"])
        self.assertIn("status 맞출 편지 1건", out)
        self.assertEqual((self.out / (LID + ".md")).read_text(encoding="utf-8"), before)

    def test_multi_recipient_letters_are_not_synced(self):
        """to 여럿·cc·방송은 건드리지 않는다 — 한 수신자의 done 이 가져오기 ack 연쇄로 다른 수신자 편지를 지우지 않게."""
        import vault_export as ve
        for lt in ({"to": ["a", "b"]}, {"to": ["a"], "cc": ["b"]}, {"to": ["all"]}, {"to": "all"}):
            self.assertIsNone(ve._status_synced(_letter("x"), "done", lt), lt)
        self.assertIsNotNone(ve._status_synced(_letter("x"), "done", {"to": ["a"]}))
        self.assertIsNotNone(ve._status_synced(_letter("x"), "done", {"to": ["a"], "cc": []}))

    def test_other_name_in_vault(self):
        """board_send 가 다른 이름으로 쓴 원본도 맞춘다(「다른 이름으로 있음」 경로)."""
        f = self.out / (LID + ".md")
        f.rename(self.out / "renamed_original.md")
        self._close(LID)
        self._export(["--sync-status"])
        text = (self.out / "renamed_original.md").read_text(encoding="utf-8")
        self.assertIn("\nstatus: done\n", text.split("\n---")[0])
        self.assertFalse(f.exists())


if __name__ == "__main__":
    unittest.main()
