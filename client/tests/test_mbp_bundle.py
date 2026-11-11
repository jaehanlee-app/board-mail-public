# -*- coding: utf-8 -*-
"""dev3 적용 묶음 만들기 시험 — 묶음에 토큰이 없고, 클라이언트가 묶음 안에서 돈다."""
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
TOOL = os.path.join(ROOT, "tools", "make_mbp_bundle.py")


class BundleTest(unittest.TestCase):
    def test_bundle_contents_and_standalone_client(self):
        out = os.path.join(tempfile.mkdtemp(), "dev3-bundle")
        r = subprocess.run([sys.executable, TOOL, out, "--server", "https://board.example.invalid/board/",
                            "--addrs", "proj:p91,proj:p97"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        for f in ("README.md", "curl_examples.md", "setup_server.sh", "place_token.sh", "check.sh", "addresses.txt",
                  "client/board_watch.py", "client/board_common.py", "client/board_send.py"):
            self.assertTrue(os.path.exists(os.path.join(out, f)), f)
        text = open(os.path.join(out, "README.md"), encoding="utf-8").read()
        self.assertIn("https://board.example.invalid/board", text)
        self.assertNotIn("board/ ", text)                          # 끝 슬래시 정리
        self.assertIn("--wait 0 --interval 10", text)
        self.assertIn("proj:p91", text)
        # 토큰 값이 들어갈 자리가 없다
        for dp, _, fs in os.walk(out):
            for f in fs:
                self.assertNotIn("Bearer tok", open(os.path.join(dp, f), encoding="utf-8").read())
        # 묶음 안 클라이언트가 단독으로 돈다(도움말)
        h = subprocess.run([sys.executable, os.path.join(out, "client", "board_watch.py"), "--help"],
                           capture_output=True, text=True)
        self.assertEqual(h.returncode, 0, h.stderr)
        self.assertIn("--wait", h.stdout)
        # 토큰 도우미: 표준입력으로 받아 파일 권한 600, 출력에 값이 없다
        home = tempfile.mkdtemp()
        env = dict(os.environ, BOARD_MAIL_HOME=home)
        subprocess.run(["sh", os.path.join(out, "setup_server.sh"), "https://board.example.invalid/board"], env=env,
                       capture_output=True, check=True)
        p = subprocess.run(["sh", os.path.join(out, "place_token.sh"), "proj:p91"], env=env, input="SECRET-VALUE-123\n",
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("SECRET-VALUE-123", p.stdout + p.stderr)
        tf = os.path.join(home, "tokens", "proj__p91")
        self.assertEqual(oct(os.stat(tf).st_mode & 0o777), "0o600")
        self.assertEqual(open(tf).read(), "SECRET-VALUE-123")
        self.assertEqual(open(os.path.join(home, "server")).read().strip(), "https://board.example.invalid/board")


if __name__ == "__main__":
    unittest.main()
