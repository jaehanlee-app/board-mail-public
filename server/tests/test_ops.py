"""운영 도구: macOS 설치 스크립트(plist 생성)·부하 시험 축소판."""
import contextlib
import io
import os
import pathlib
import plistlib
import shutil
import subprocess
import tempfile
import unittest

from server import loadtest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "server" / "install_macos.sh"


@unittest.skipIf(shutil.which("bash") is None, "bash 없음")
class InstallScriptTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def run_sh(self, *args):
        return subprocess.run(["bash", str(SCRIPT)] + list(args), capture_output=True,
                              text=True, cwd=str(ROOT), timeout=60)

    def test_writes_valid_plists(self):
        la, data = self.d / "LaunchAgents", self.d / "data dir & 공백"
        r = self.run_sh("--prefix", str(la), "--data", str(data), "--host", "203.0.113.7",
                        "--port", "8799", "--keep", "24")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        srv = plistlib.loads((la / "com.board-mail.server.plist").read_bytes())
        bk = plistlib.loads((la / "com.board-mail.backup.plist").read_bytes())
        self.assertEqual(srv["Label"], "com.board-mail.server")
        self.assertTrue(srv["KeepAlive"] and srv["RunAtLoad"])
        self.assertEqual(srv["WorkingDirectory"], str(ROOT))
        args = srv["ProgramArguments"]
        self.assertEqual(args[1:3], ["-m", "server.app"])
        self.assertEqual(args[args.index("--host") + 1], "203.0.113.7")
        self.assertEqual(args[args.index("--db") + 1], str(data / "board-mail.sqlite3"))
        self.assertNotIn("--ntfy-config", args)
        self.assertEqual(args[args.index("--log-file") + 1], str(data / "logs" / "server.log"))
        self.assertEqual(srv["StandardOutPath"], str(data / "logs" / "launchd.log"))
        self.assertEqual(bk["StartCalendarInterval"], {"Minute": 0})
        self.assertEqual(bk["ProgramArguments"][-2:], ["--keep", "24"])
        self.assertTrue((data / "board-mail.sqlite3").exists())   # DB 를 만들었다
        self.assertEqual(oct(os.stat(data).st_mode & 0o777), "0o700")
        # 토큰·비밀이 plist 에 없다
        for p in la.glob("*.plist"):
            self.assertNotIn("bmt_", p.read_text())

    def test_system_and_ntfy_flags(self):
        la, data = self.d / "LD", self.d / "d"
        data.mkdir()
        (data / "ntfy.json").write_text('{"topic": "t"}')
        r = self.run_sh("--prefix", str(la), "--data", str(data), "--host", "127.0.0.1",
                        "--system", "--ntfy", "--user", "boardmail")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        srv = plistlib.loads((la / "com.board-mail.server.plist").read_bytes())
        self.assertEqual(srv["UserName"], "boardmail")
        args = srv["ProgramArguments"]
        self.assertEqual(args[args.index("--ntfy-config") + 1], str(data / "ntfy.json"))

    def test_ntfy_requires_config(self):
        r = self.run_sh("--prefix", str(self.d / "x"), "--data", str(self.d / "nd"),
                        "--host", "127.0.0.1", "--ntfy")
        self.assertEqual(r.returncode, 2)

    def test_uninstall_keeps_data(self):
        la, data = self.d / "LA", self.d / "data"
        self.run_sh("--prefix", str(la), "--data", str(data), "--host", "127.0.0.1")
        r = self.run_sh("--prefix", str(la), "--data", str(data), "--host", "127.0.0.1",
                        "--uninstall")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(list(la.glob("*.plist")), [])
        self.assertTrue((data / "board-mail.sqlite3").exists())


class LoadTestSmokeTest(unittest.TestCase):
    def test_small_run_passes(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = loadtest.main(["--boards", "12", "--seed", "300", "--live", "60",
                                "--rate", "40", "--wait", "5", "--conc", "6"])
        self.assertEqual(rc, 0, out.getvalue()[-3000:])
        self.assertIn("🟢 합격", out.getvalue())


if __name__ == "__main__":
    unittest.main()


class LogRotationTest(unittest.TestCase):
    def test_access_log_rotates(self):
        import logging
        from server import app
        from server.tests.helpers import LiveServer
        tmp = tempfile.TemporaryDirectory()
        logf = pathlib.Path(tmp.name) / "logs" / "server.log"
        access = app.setup_logging(str(logf), max_mb=0.002, backups=2)   # 약 2KB
        s = LiveServer()
        s.srv.access_log = access
        try:
            tok = s.store.issue_token("role:a")["token"]
            for i in range(60):
                s.req("GET", "/v0/boards/role__a/letters?since=%d" % i, tok)
            for h in logging.getLogger("board-mail").handlers:
                h.flush()
            files = sorted(p.name for p in logf.parent.iterdir())
            self.assertEqual(files, ["server.log", "server.log.1", "server.log.2"])
            text = logf.read_text(encoding="utf-8")
            self.assertIn("GET /v0/boards/role__a/letters", text)
            self.assertNotIn(tok, "".join(p.read_text() for p in logf.parent.iterdir()))
            self.assertLess(sum(p.stat().st_size for p in logf.parent.iterdir()), 10000)
        finally:
            s.close()
            app.setup_logging(None, quiet=True)
            tmp.cleanup()
