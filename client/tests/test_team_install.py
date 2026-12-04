# -*- coding: utf-8 -*-
"""설치기·중계기·탐지기 통합 시험 — 설치기가 만든 plist 의 명령을 그대로 띄워 실제로 돈다(서버·중계기·탐지기는 하위 프로세스)."""
import json
import os
import plistlib
import stat
import subprocess
import sys
import threading
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import board_common as bc  # noqa: E402
import install_team_board as itb  # noqa: E402
from server.tests.helpers import LiveServer  # noqa: E402

A, B, X = "proj:tfm-a", "proj:tfm-b", "proj:outside-x"


class InstallTest(unittest.TestCase):
    def setUp(self):
        self.main = LiveServer()
        self.addCleanup(self.main.close)
        self.tmp = tempfile.mkdtemp()
        self.mtoks = {}
        self.tokdir = os.path.join(self.tmp, "maintokens")
        os.makedirs(self.tokdir)
        for ad in (A, B, X):
            self.mtoks[ad] = self.main.store.issue_token(ad)["token"]
        for ad in (A, B):
            with open(os.path.join(self.tokdir, bc.url_addr(ad)), "w") as f:
                f.write(self.mtoks[ad])
        self.members = os.path.join(self.tmp, "addresses.txt")
        with open(self.members, "w") as f:
            f.write(f"# 팀원\n{A}\n{B}\n")
        self.data = os.path.join(self.tmp, "data")
        self.th = os.path.join(self.tmp, "home")
        self.ld = os.path.join(self.tmp, "LaunchAgents")
        self.procs = []
        self.addCleanup(self.kill)

    def kill(self):
        for p in self.procs:
            p.terminate()
        for p in self.procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()

    def args(self, *extra):
        return ["--team", "tfm", "--members", self.members, "--main-url", self.main.base, "--lead", A,
                "--data", self.data, "--team-home", self.th, "--main-tokens", self.tokdir, "--prefix", self.ld, *extra]

    def run_itb(self, *extra):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = itb.main(self.args(*extra))
        return code, out.getvalue()

    def plists(self):
        out = {}
        for lab in itb.labels("tfm"):
            with open(os.path.join(self.ld, lab + ".plist"), "rb") as f:
                out[lab.rsplit(".", 1)[1]] = plistlib.load(f)
        return out

    def spawn(self, pl):
        env = dict(os.environ, **pl["EnvironmentVariables"])
        p = subprocess.Popen(pl["ProgramArguments"], env=env, cwd=pl["WorkingDirectory"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        return p

    # --- 설치 ---
    def test_dry_run_creates_nothing(self):
        code, out = self.run_itb("--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("설치 계획", out)
        self.assertFalse(os.path.exists(self.data))
        self.assertFalse(os.path.exists(self.ld))

    def test_install_files_idempotent_and_uninstall_keeps_data(self):
        code, out = self.run_itb("--no-start")
        self.assertEqual(code, 0, out)
        pl = self.plists()
        self.assertEqual(set(pl), {"server", "relay", "guard"})
        self.assertTrue(pl["server"]["KeepAlive"])
        self.assertTrue(pl["relay"]["KeepAlive"])
        self.assertEqual(pl["guard"]["StartInterval"], 600)
        self.assertNotIn("--token", pl["guard"]["ProgramArguments"])         # 토큰은 명령줄에 안 둔다
        self.assertNotIn(self.mtoks[A], json.dumps(pl))
        for f in ("admin_token", os.path.join("tokens", bc.url_addr(A))):
            mode = stat.S_IMODE(os.stat(os.path.join(self.th, f)).st_mode)
            self.assertEqual(mode, 0o600, f)
        with open(os.path.join(self.th, "team_env.sh")) as f:
            env = f.read()
        self.assertIn("BOARD_MAIL_HOME", env)
        cfg = json.load(open(os.path.join(self.data, "team.json")))
        tok = open(os.path.join(self.th, "tokens", bc.url_addr(A))).read()
        code, _ = self.run_itb("--no-start")                                  # 다시 돌려도 포트·토큰 그대로
        self.assertEqual(code, 0)
        self.assertEqual(json.load(open(os.path.join(self.data, "team.json")))["port"], cfg["port"])
        self.assertEqual(open(os.path.join(self.th, "tokens", bc.url_addr(A))).read(), tok)
        code, _ = self.run_itb("--uninstall")
        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(os.path.join(self.ld, itb.labels("tfm")[0] + ".plist")))
        self.assertTrue(os.path.exists(os.path.join(self.data, "board-mail.sqlite3")))   # 데이터 보존
        self.assertTrue(os.path.exists(os.path.join(self.th, "admin_token")))

    def test_lead_must_be_a_member(self):
        code, out = self.run_itb("--no-start", "--lead", "proj:nobody")
        self.assertEqual(code, 2)

    # --- 실제로 띄워 중계·감시까지 ---
    def test_installed_stack_runs_relays_and_check_passes(self):
        self.assertEqual(self.run_itb("--no-start")[0], 0)
        pl = self.plists()
        self.spawn(pl["server"])
        cfg = json.load(open(os.path.join(self.data, "team.json")))
        self.assertTrue(itb.wait_health(cfg["url"], 20), "팀 서버가 안 떴다")
        code, out = self.run_itb("--check")                                    # 중계기 전: 대기 항목만 ❌
        self.assertEqual(code, 1)
        self.assertIn("❌ 중계기가 팀 게시판에서 대기 중", out)
        self.assertIn("✅ 팀 안 왕복", out)
        self.assertIn("✅ 본 게시판 토큰", out)
        self.spawn(pl["relay"])
        ok = False
        for _ in range(60):
            code, out = self.run_itb("--check")
            if code == 0:
                ok = True
                break
            time.sleep(0.5)
        self.assertTrue(ok, out)
        self.assertIn("모두 정상", out)
        # 나가기: 팀원 A 가 팀 게시판에서 팀 밖 X 에게 → 본 게시판 X 의 편지함
        ta = open(os.path.join(self.th, "tokens", bc.url_addr(A))).read().strip()
        tc = bc.Client(cfg["url"], ta)
        lid = tc.post({"from": A, "to": [X], "subject": "통합 시험", "body_md": "본문", "impact": "low"})["id"]
        got = False
        for _ in range(40):
            ids = [l["id"] for l in bc.Client(self.main.base, self.mtoks[X]).all_letters(X, state="all")[0]]
            if lid in ids:
                got = True
                break
            time.sleep(0.5)
        self.assertTrue(got, "나가기 중계가 안 됐다")
        # 감시: 탐지기 plist 명령을 한 번 실행 — 정상 종료, 상태 파일 생성
        g = pl["guard"]
        r = subprocess.run(g["ProgramArguments"], env=dict(os.environ, **g["EnvironmentVariables"]),
                           cwd=g["WorkingDirectory"], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("훑음", r.stdout)
        self.assertTrue(os.path.exists(os.path.join(self.th, "state", "watch_guard.json")))


class ProbeTokenTest(unittest.TestCase):
    """공개 관문 429 — Retry-After 만큼 쉬고 1번 다시, 끝내 429 면 실패."""

    def serve(self, codes):
        import http.server
        calls = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                calls.append(1)
                code = codes[min(len(calls) - 1, len(codes) - 1)]
                body = b'{"letters": [], "next_cursor": "0", "has_more": false}' if code == 200 else b'{"error":"rate"}'
                self.send_response(code)
                if code == 429:
                    self.send_header("Retry-After", "7")
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        return "http://127.0.0.1:%d" % srv.server_address[1], calls

    def test_429_waits_retry_after_then_retries_once(self):
        url, calls = self.serve([429, 200])
        waits = []
        itb.probe_token(url, "tok", "proj:x", sleep=waits.append)
        self.assertEqual(waits, [7.0])
        self.assertEqual(len(calls), 2)

    def test_persistent_429_fails_after_single_retry(self):
        url, calls = self.serve([429])
        with self.assertRaises(bc.ApiError):
            itb.probe_token(url, "tok", "proj:x", sleep=lambda s: None)
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
