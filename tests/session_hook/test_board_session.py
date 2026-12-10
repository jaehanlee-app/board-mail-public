"""tools/session_hook/board_session.py — 감시 하나만·재장전 강제(Stop 훅)·SessionStart 안내.

board_watch 는 가짜($BOARD_WATCH)로 바꿔 끼운다: 파일 `go` 가 생기면 「새 편지」를 찍고 0 으로 끝난다.
client/ 가 있으면 실제 board_watch 로도 한 번 돈다(test_real_client).
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
WRAP = ROOT / "tools" / "session_hook" / "board_session.py"

FAKE = r'''
import os, sys, time, pathlib
go = pathlib.Path(os.environ["FAKE_GO"])
code = int(os.environ.get("FAKE_RC", "0"))
while not go.exists():
    time.sleep(0.05)
print("📬 %s 앞 새 편지 1통 (게시판)" % sys.argv[1])
sys.exit(code)
'''


class Wrapper(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)
        fake = self.d / "fake_watch.py"
        fake.write_text(FAKE)
        self.go = self.d / "go"
        self.env = dict(os.environ, BOARD_MAIL_HOME=str(self.d / "cfg"), BOARD_WATCH=str(fake),
                        FAKE_GO=str(self.go), PYTHONIOENCODING="utf-8")
        self.env.pop("BOARD_MAIL_ADDR", None)
        self.procs = []

    def tearDown(self):
        self.go.touch()
        for p in self.procs:
            try:
                p.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.communicate()
            except ValueError:            # 이미 communicate 한 것
                pass
        self.tmp.cleanup()

    def run_(self, *args, inp=None, env=None, cwd=None):
        return subprocess.run([sys.executable, str(WRAP)] + list(args), input=inp, capture_output=True,
                              text=True, env=env or self.env, cwd=cwd, timeout=30)

    def start(self, addr):
        p = subprocess.Popen([sys.executable, str(WRAP), "watch", addr], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=self.env)
        self.procs.append(p)
        for _ in range(100):
            if self.run_("status", addr).returncode == 0:
                return p
            time.sleep(0.05)
        self.fail("감시가 안 섰다")

    def test_single_watcher_and_reload_line(self):
        p = self.start("role:zz-hooktest")
        r = self.run_("watch", "role:zz-hooktest")                    # 두 번째는 바로 끝난다
        self.assertEqual(r.returncode, 0)
        self.assertIn("이미 돈다", r.stdout)
        self.assertEqual(self.run_("status", "role:x").returncode, 1)   # 다른 주소는 따로
        self.go.touch()
        out, _ = p.communicate(timeout=20)
        self.assertEqual(p.returncode, 0)
        self.assertIn("새 편지 1통", out)
        self.assertIn("재장전", out)
        self.assertIn("board_session.py watch role:zz-hooktest", out)
        self.assertEqual(self.run_("status", "role:zz-hooktest").returncode, 1)
        st = json.loads((self.d / "cfg" / "session" / "role__zz-hooktest.json").read_text())
        self.assertEqual((st["state"], st["wakes"]), ("woke", 1))
        self.assertFalse((self.d / "cfg" / "session" / "role__zz-hooktest.pid").exists())

    def test_stop_hook_blocks_until_reloaded(self):
        proj = self.d / "proj"
        proj.mkdir()
        (proj / ".board-mail-address").write_text("role:zz-hooktest\n")
        inp = json.dumps({"cwd": str(proj), "stop_hook_active": False})
        r = self.run_("hook-stop", inp=inp)
        out = json.loads(r.stdout)
        self.assertEqual(out["decision"], "block")
        self.assertIn("board_session.py watch role:zz-hooktest", out["reason"])
        # 이미 한 번 막았으면 통과(무한 반복 방지)
        r = self.run_("hook-stop", inp=json.dumps({"cwd": str(proj), "stop_hook_active": True}))
        self.assertEqual(r.stdout.strip(), "")
        # 감시가 돌면 통과
        p = self.start("role:zz-hooktest")
        self.assertEqual(self.run_("hook-stop", inp=inp).stdout.strip(), "")
        # 깨고 나서 재장전 안 했으면 막고, 「새 편지로 깬 뒤」라고 알려 준다
        self.go.touch()
        p.communicate(timeout=20)
        out = json.loads(self.run_("hook-stop", inp=inp).stdout)
        self.assertEqual(out["decision"], "block")
        self.assertIn("깬 뒤 아직 재장전", out["reason"])
        # 주소 없는 세션은 아무것도 안 한다
        other = self.d / "other"
        other.mkdir()
        self.assertEqual(self.run_("hook-stop", inp=json.dumps({"cwd": str(other)})).stdout.strip(), "")

    def test_stop_hook_ignores_config_error(self):
        env = dict(self.env, FAKE_RC="2", BOARD_MAIL_ADDR="role:zz-hooktest")
        self.go.touch()
        r = self.run_("watch", "role:zz-hooktest", env=env)
        self.assertEqual(r.returncode, 2)
        self.assertIn("설정 문제", r.stdout)
        self.assertEqual(self.run_("hook-stop", inp="{}", env=env).stdout.strip(), "")

    def test_session_start_hook(self):
        env = dict(self.env, BOARD_MAIL_ADDR="proj:client-tools")
        out = json.loads(self.run_("hook-start", inp="{}", env=env).stdout)
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertIn("run_in_background", ctx)
        self.assertIn("watch proj:client-tools", ctx)
        self.assertIn("inbox_watch.py 는 같이 걸지 않는다", ctx)
        self.env["BOARD_MAIL_ADDR"] = "proj:client-tools"
        self.start("proj:client-tools")
        out = json.loads(self.run_("hook-start", inp="{}", env=env).stdout)
        self.assertIn("이미 돈다", out["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.run_("hook-start", inp="{}", env=dict(self.env, BOARD_MAIL_ADDR="")).stdout, "")

    def test_stale_pid_file_taken_over(self):
        sd = self.d / "cfg" / "session"
        sd.mkdir(parents=True)
        (sd / "role__zz-hooktest.pid").write_text("999999\n")               # 죽은 감시가 남긴 파일
        p = self.start("role:zz-hooktest")
        self.go.touch()
        p.communicate(timeout=20)
        self.assertEqual(p.returncode, 0)

    @unittest.skipIf(os.name == "nt", "ps 없음")
    def test_reused_pid_is_not_a_watcher(self):
        """(검토) pid 파일의 pid 가 살아 있어도 그게 래퍼가 아니면(재사용된 pid) 감시 중으로 보지 않는다."""
        sd = self.d / "cfg" / "session"
        sd.mkdir(parents=True)
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            (sd / "role__zz-hooktest.pid").write_text("%d\n" % other.pid)
            self.assertEqual(self.run_("status", "role:zz-hooktest").returncode, 1)
            p = self.start("role:zz-hooktest")                       # 넘겨받아 감시가 선다
            self.go.touch()
            p.communicate(timeout=20)
            self.assertEqual(p.returncode, 0)
        finally:
            other.kill()
            other.wait()

    @unittest.skipIf(os.name == "nt", "fcntl 없음")
    def test_client_lock_counts_as_watching(self):
        """client/board_watch.py 의 OS 잠금(state/<주소>.json.lock)이 잡혀 있으면 감시 중 — 래퍼 없이 건 감시도.
        board_watch 가 코드 3(이미 감시 중)으로 끝나면 래퍼도 「이미 돈다」로 끝나고 상태를 woke 로 바꾸지 않는다."""
        import fcntl
        lp = self.d / "cfg" / "state" / "role__zz-hooktest.json.lock"
        lp.parent.mkdir(parents=True)
        fh = open(lp, "a+")
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            self.assertEqual(self.run_("status", "role:zz-hooktest").returncode, 0)
            self.assertEqual(self.run_("hook-stop", inp="{}", env=dict(self.env, BOARD_MAIL_ADDR="role:zz-hooktest")).stdout, "")
        finally:
            fh.close()
        self.assertEqual(self.run_("status", "role:zz-hooktest").returncode, 1)
        self.go.touch()
        r = self.run_("watch", "role:zz-hooktest", env=dict(self.env, FAKE_RC="3"))
        self.assertEqual(r.returncode, 0)
        self.assertIn("이미 돈다", r.stdout)

    @unittest.skipUnless((ROOT / "client" / "board_watch.py").is_file(), "client/ 없음 (PR #1 합쳐진 뒤)")
    def test_real_client(self):
        sys.path.insert(0, str(ROOT))
        from server.tests.helpers import LiveServer
        srv = LiveServer()
        try:
            cfg = self.d / "cfg"
            (cfg / "tokens").mkdir(parents=True)
            (cfg / "server").write_text(srv.base + "\n")
            (cfg / "tokens" / "role__zz-hooktest").write_text(srv.store.issue_token("role:zz-hooktest")["token"] + "\n")
            a = srv.store.issue_token("role:a")["token"]
            env = dict(self.env)
            env.pop("BOARD_WATCH")
            p = subprocess.Popen([sys.executable, str(WRAP), "watch", "role:zz-hooktest", "--latency-log", "-"],
                                 stdout=subprocess.PIPE, text=True, env=env)
            time.sleep(1.5)
            srv.req("POST", "/v0/letters", token=a, body={"to": ["role:zz-hooktest"], "subject": "깨워", "body_md": "x"})
            out, _ = p.communicate(timeout=30)
            self.assertEqual(p.returncode, 0, out)
            self.assertIn("깨워", out)
            self.assertIn("board_session.py watch role:zz-hooktest --latency-log -", out)
        finally:
            srv.close()


if __name__ == "__main__":
    unittest.main()
