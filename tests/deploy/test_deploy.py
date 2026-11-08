"""deploy/macos 시험 — macOS 가 아니어도 돈다 (launchctl 은 dry-run, tailscale 은 가짜).

    python3 -m unittest discover -s tests/deploy -t . -v

- install.sh --dry-run: 4개 plist 가 채워지고 plistlib 로 읽히며, 사용자/시스템 모드 키가 맞다.
- run_server.sh: 가짜 `tailscale ip -4` 가 준 주소로만 서버가 뜨고 /v0/health 가 답한다.
  Tailscale IP 가 없으면 기다리다 1 로 끝낸다(launchd 가 다시 부르는 경로).
- rotate_logs.sh: 큰 로그는 .1.gz 로 돌고 보관 개수를 넘지 않으며, 덧붙이기 중인 쓰기가 이어진다.
"""
import json
import os
import pathlib
import plistlib
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
MAC = ROOT / "deploy" / "macos"
BASH = shutil.which("bash")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@unittest.skipUnless(BASH, "bash 없음")
class Deploy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_install_dry_run_user(self):
        out = self.d / "agents"
        r = subprocess.run([BASH, str(MAC / "install.sh"), "--dry-run", "--out", str(out),
                            "--export-dir", str(self.d / "vault & 사본"), "--import-dir", str(self.d / "handoffs"),
                            "--port", "8790"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        names = sorted(p.name for p in out.glob("*.plist"))
        self.assertEqual(names, ["com.board-mail.backup.plist", "com.board-mail.export.plist",
                                 "com.board-mail.import.plist", "com.board-mail.logrotate.plist",
                                 "com.board-mail.server.plist"])
        imp = plistlib.loads((out / "com.board-mail.import.plist").read_bytes())
        self.assertEqual(imp["ProgramArguments"][-1], "import")
        self.assertEqual(imp["StartInterval"], 120)
        self.assertEqual(imp["EnvironmentVariables"]["BOARD_MAIL_IMPORT_DIR"], str(self.d / "handoffs"))
        srv = plistlib.loads((out / "com.board-mail.server.plist").read_bytes())
        self.assertEqual(srv["Label"], "com.board-mail.server")
        self.assertTrue(srv["KeepAlive"] and srv["RunAtLoad"])
        self.assertEqual(srv["ThrottleInterval"], 10)
        self.assertNotIn("UserName", srv)
        env = srv["EnvironmentVariables"]
        self.assertEqual(env["BOARD_MAIL_PORT"], "8790")
        self.assertEqual(env["BOARD_MAIL_BIND"], "tailscale")
        self.assertTrue(env["BOARD_MAIL_DB"].endswith("board-mail.sqlite3"))
        self.assertTrue(srv["ProgramArguments"][1].endswith("deploy/macos/run_server.sh"))
        exp = plistlib.loads((out / "com.board-mail.export.plist").read_bytes())
        self.assertEqual(exp["EnvironmentVariables"]["BOARD_MAIL_EXPORT_DIR"], str(self.d / "vault & 사본"))
        self.assertEqual(exp["StartInterval"], 300)
        bk = plistlib.loads((out / "com.board-mail.backup.plist").read_bytes())
        self.assertEqual(bk["StartCalendarInterval"], {"Minute": 0})
        for p in out.glob("*.plist"):
            self.assertNotIn("bmt_", p.read_text(encoding="utf-8"), "plist 에 토큰이 들어가면 안 된다")
        self.assertIn("launchctl bootstrap gui/", r.stdout)

    def test_install_dry_run_ntfy(self):
        """--ntfy: 푸시 설정(0600·무작위 주제·minimal·user 만)을 만들고 서버 plist 에 연결. 다시 돌려도 주제 유지. 안 주면 연결 없음."""
        import json
        out = self.d / "agents"
        cmd = [BASH, str(MAC / "install.sh"), "--dry-run", "--out", str(out), "--ntfy"]
        r = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        cfgp = out / "ntfy.json"
        self.assertEqual(oct(cfgp.stat().st_mode & 0o777), "0o600")
        cfg = json.loads(cfgp.read_text(encoding="utf-8"))
        self.assertEqual((cfg["server"], cfg["boards"], cfg["detail"]), ("https://ntfy.sh", ["user"], "minimal"))
        self.assertGreaterEqual(len(cfg["topic"]), 24)
        srv = plistlib.loads((out / "com.board-mail.server.plist").read_bytes())
        self.assertTrue(srv["EnvironmentVariables"]["BOARD_MAIL_NTFY_CONFIG"].endswith("/.config/board-mail/ntfy.json"))
        self.assertFalse((out / "com.board-mail.ntfy.plist").exists())
        r = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(json.loads(cfgp.read_text(encoding="utf-8"))["topic"], cfg["topic"])
        out2 = self.d / "plain"
        r = subprocess.run([BASH, str(MAC / "install.sh"), "--dry-run", "--out", str(out2)], capture_output=True, text=True)
        srv = plistlib.loads((out2 / "com.board-mail.server.plist").read_bytes())
        self.assertNotIn("BOARD_MAIL_NTFY_CONFIG", srv["EnvironmentVariables"])
        self.assertFalse((out2 / "ntfy.json").exists())

    def test_install_dry_run_system_and_refuse_any(self):
        out = self.d / "daemons"
        env = dict(os.environ, SUDO_USER=os.environ.get("USER", "root") or "root")
        r = subprocess.run([BASH, str(MAC / "install.sh"), "--dry-run", "--out", str(out), "--system",
                            "--bind", "serve"], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        srv = plistlib.loads((out / "com.board-mail.server.plist").read_bytes())
        self.assertIn("UserName", srv)
        self.assertEqual(srv["EnvironmentVariables"]["BOARD_MAIL_BIND"], "serve")
        self.assertIn("launchctl bootstrap system", r.stdout)
        self.assertIn("serve --bg --https=443 http://127.0.0.1:8787", r.stdout)
        self.assertFalse((out / "com.board-mail.export.plist").exists())
        r = subprocess.run([BASH, str(MAC / "install.sh"), "--dry-run", "--out", str(out), "--bind", "0.0.0.0"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)

    def _fake_tailscale(self, ip):
        f = self.d / "tailscale"
        f.write_text("#!/bin/sh\n[ \"$1 $2\" = 'ip -4' ] && %s\nexit 0\n" % (("echo " + ip) if ip else "exit 1"))
        f.chmod(0o755)
        return f

    def test_run_server_binds_tailscale_ip(self):
        port = free_port()
        log = self.d / "logs" / "server.log"
        env = dict(os.environ, TAILSCALE_BIN=str(self._fake_tailscale("127.0.0.1")),
                   BOARD_MAIL_PORT=str(port), BOARD_MAIL_LOG=str(log), BOARD_MAIL_PYTHON=sys.executable,
                   BOARD_MAIL_DB=str(self.d / "db.sqlite3"))
        # 가짜는 100.x 가 아니라 127.0.0.1 을 준다 → tailscale 모드는 거부해야 한다
        r = subprocess.run([BASH, str(MAC / "run_server.sh")], env=dict(env, BOARD_MAIL_WAIT_TS="0"),
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 1)
        self.assertIn("Tailscale IP 없음", log.read_text(encoding="utf-8"))
        # 직접 주소 모드로 같은 껍데기가 뜨는지(로그 덧붙이기·exec)
        p = subprocess.Popen([BASH, str(MAC / "run_server.sh")], env=dict(env, BOARD_MAIL_BIND="127.0.0.1"))
        try:
            h = None
            for _ in range(50):
                try:
                    with urllib.request.urlopen("http://127.0.0.1:%d/v0/health" % port, timeout=1) as resp:
                        h = json.loads(resp.read())
                        break
                except OSError:
                    time.sleep(0.2)
            self.assertTrue(h and h["ok"], "서버가 안 떴다")
        finally:
            p.terminate()
            p.wait(10)
        self.assertIn("[run_server] 시작 host=127.0.0.1", log.read_text(encoding="utf-8"))

    def test_run_server_accepts_100_x(self):
        """100.x 를 주면 그 주소로 서버를 띄우려 한다(이 기계엔 그 주소가 없어 bind 실패 → 비정상 종료 = launchd 재시작)."""
        log = self.d / "server.log"
        env = dict(os.environ, TAILSCALE_BIN=str(self._fake_tailscale("203.0.113.7")),
                   BOARD_MAIL_PORT=str(free_port()), BOARD_MAIL_LOG=str(log), BOARD_MAIL_PYTHON=sys.executable,
                   BOARD_MAIL_DB=str(self.d / "db.sqlite3"))
        r = subprocess.run([BASH, str(MAC / "run_server.sh")], env=env, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("host=203.0.113.7", log.read_text(encoding="utf-8"))

    def test_jobs_find_server_on_tailscale_ip(self):
        """tailscale 모드: plist 의 BOARD_MAIL_URL 은 비고, run_job.sh 가 `tailscale ip -4` 로 서버를 찾는다.
        (예전에는 127.0.0.1 로 가서 100.x 에만 열린 서버에 늘 못 닿았다 — 검토에서 찾음)"""
        out = self.d / "agents"
        r = subprocess.run([BASH, str(MAC / "install.sh"), "--dry-run", "--out", str(out),
                            "--export-dir", str(self.d / "x")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        env_ = plistlib.loads((out / "com.board-mail.export.plist").read_bytes())["EnvironmentVariables"]
        self.assertEqual(env_["BOARD_MAIL_URL"], "")
        sys.path.insert(0, str(ROOT))
        from server.tests.helpers import LiveServer
        srv = LiveServer()
        try:
            port = srv.base.rsplit(":", 1)[1]
            admin = srv.store.issue_token(admin=True)["token"]
            env = dict(os.environ, TAILSCALE_BIN=str(self._fake_tailscale("127.0.0.1")), BOARD_MAIL_BIND="tailscale",
                       BOARD_MAIL_URL="", BOARD_MAIL_PORT=port, BOARD_MAIL_ADMIN_TOKEN=admin,
                       BOARD_MAIL_PYTHON=sys.executable, BOARD_MAIL_LOG_DIR=str(self.d / "logs"),
                       BOARD_MAIL_EXPORT_DIR=str(self.d / "copy"), BOARD_MAIL_EXPORT_STATE=str(self.d / "es.json"))
            r = subprocess.run([BASH, str(MAC / "run_job.sh"), "export"], env=env, capture_output=True, text=True,
                               timeout=60)
            log = (self.d / "logs" / "export.log").read_text(encoding="utf-8")
            self.assertEqual(r.returncode, 0, log)
            self.assertIn("커서 0 → 0", log)
        finally:
            srv.close()

    def test_rotate_logs(self):
        logs = self.d / "logs"
        logs.mkdir()
        f = logs / "server.log"
        w = open(f, "a", encoding="utf-8")          # 서버처럼 덧붙이기로 열어 둔다
        for round_ in range(4):
            w.write(("%d " % round_) * 3000 + "\n")
            w.flush()
            r = subprocess.run([BASH, str(MAC / "rotate_logs.sh"), str(logs), "1000", "2"],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(f.stat().st_size, 0)
        w.write("이어서\n")
        w.flush()
        w.close()
        self.assertEqual(f.read_text(encoding="utf-8"), "이어서\n", "비운 뒤 처음부터 이어 쓴다")
        gz = sorted(p.name for p in logs.glob("server.log.*.gz"))
        self.assertEqual(gz, ["server.log.1.gz", "server.log.2.gz"])
        import gzip
        self.assertTrue(gzip.open(logs / "server.log.1.gz").read().startswith(b"3 "))
        # 작은 로그는 그대로
        small = logs / "backup.log"
        small.write_text("ok\n")
        subprocess.run([BASH, str(MAC / "rotate_logs.sh"), str(logs), "1000", "2"], check=True)
        self.assertEqual(small.read_text(), "ok\n")


if __name__ == "__main__":
    unittest.main()
