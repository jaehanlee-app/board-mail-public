"""클라이언트(client/, PR #1)와 함께 — client/ 가 없으면 건너뛴다(합쳐진 뒤 돈다).

1) 볼트 편지 가져오기 → 받는 게시판 감시(board_watch --once)가 깬다
2) board_send.py 로 볼트 파일을 올림(파일에 id 기록) → vault_export 가 <id>.md 사본을 또 만들지 않는다
3) 같은 폴더를 다시 가져오면 중복만
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
CLIENT = ROOT / "client"


@unittest.skipUnless((CLIENT / "board_send.py").is_file() and (CLIENT / "board_watch.py").is_file(),
                     "client/ 없음 (PR #1 합쳐진 뒤)")
class WithClient(unittest.TestCase):
    def test_flow(self):
        from server.tests.helpers import LiveServer
        srv = LiveServer()
        tmp = tempfile.TemporaryDirectory()
        try:
            d = pathlib.Path(tmp.name)
            cfg, vault = d / "cfg", d / "vault"
            (cfg / "tokens").mkdir(parents=True)
            vault.mkdir()
            (cfg / "server").write_text(srv.base + "\n")
            for a in ("role:coordinator", "role:lead"):
                (cfg / "tokens" / a.replace(":", "__")).write_text(srv.store.issue_token(a)["token"] + "\n")
            admin = srv.store.issue_token(admin=True)["token"]
            env = dict(os.environ, BOARD_MAIL_HOME=str(cfg), BOARD_MAIL_URL=srv.base,
                       BOARD_MAIL_ADMIN_TOKEN=admin, PYTHONIOENCODING="utf-8")
            for k in ("BOARD_URL", "BOARD_TOKEN", "BOARD_MAIL_TOKEN"):
                env.pop(k, None)

            def run(*args, timeout=40):
                return subprocess.run([sys.executable] + [str(x) for x in args], env=env, cwd=str(ROOT),
                                      capture_output=True, text=True, timeout=timeout)

            src = (ROOT / "reference" / "sample_letter.md").read_text(encoding="utf-8")
            (vault / "261104_meta-to-infra_approve.md").write_text(src.replace("status: done", "status: open"),
                                                                    encoding="utf-8")
            r = run(ROOT / "tools" / "vault_import.py", vault, "--quiet")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            r = run(CLIENT / "board_watch.py", "role:lead", "--once", "--latency-log", "-")
            self.assertIn("261104_meta-to-infra_approve", r.stdout, r.stdout + r.stderr)

            letter = vault / "261105_infra-to-meta_reply.md"
            letter.write_text("---\ntype: reply\nfrom: role:lead\nto: role:coordinator\ncreated: 261105\n"
                              "updated: 261105\nstatus: open\nimpact: low\n---\n\n# 받았다\n\n확인.\n",
                              encoding="utf-8")
            r = run(CLIENT / "board_send.py", letter, "--no-ring")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertRegex(letter.read_text(encoding="utf-8"), r"\nid: \S+\n")
            rep = d / "exp.json"
            r = run(ROOT / "tools" / "vault_export.py", vault, "--report", rep)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            c = json.loads(rep.read_text(encoding="utf-8"))["counts"]
            self.assertEqual((c["new"], c["same"], c["in_vault"]), (0, 2, 0), r.stdout)  # id = 파일 이름 → <id>.md 와 같다
            self.assertEqual(sorted(p.name for p in vault.iterdir()),
                             ["261104_meta-to-infra_approve.md", "261105_infra-to-meta_reply.md"])
            rep = d / "imp.json"
            r = run(ROOT / "tools" / "vault_import.py", vault, "--report", rep)
            c = json.loads(rep.read_text(encoding="utf-8"))["counts"]
            self.assertEqual((c["new"], c["duplicate"]), (0, 2), r.stdout)
        finally:
            srv.close()
            tmp.cleanup()

    def test_no_id_import_send_import_one_copy(self):
        """id 없는 파일: 가져오기 → board_send → 가져오기 해도 게시판엔 한 통 (id 를 파일 이름으로 맞춘다)."""
        from server.tests.helpers import LiveServer
        srv = LiveServer()
        tmp = tempfile.TemporaryDirectory()
        try:
            d = pathlib.Path(tmp.name)
            cfg, vault = d / "cfg", d / "vault"
            (cfg / "tokens").mkdir(parents=True)
            vault.mkdir()
            (cfg / "server").write_text(srv.base + "\n")
            for a in ("role:coordinator", "role:lead"):
                (cfg / "tokens" / a.replace(":", "__")).write_text(srv.store.issue_token(a)["token"] + "\n")
            env = dict(os.environ, BOARD_MAIL_HOME=str(cfg), BOARD_MAIL_URL=srv.base,
                       BOARD_MAIL_ADMIN_TOKEN=srv.store.issue_token(admin=True)["token"],
                       PYTHONIOENCODING="utf-8")
            for k in ("BOARD_URL", "BOARD_TOKEN", "BOARD_MAIL_TOKEN"):
                env.pop(k, None)

            def run(*args):
                return subprocess.run([sys.executable] + [str(x) for x in args], env=env, cwd=str(ROOT),
                                      capture_output=True, text=True, timeout=40)

            letter = vault / "261106_infra-to-meta_dedupe.md"
            letter.write_text("---\ntype: reply\nfrom: role:lead\nto: role:coordinator\ncreated: 261106\n"
                              "updated: 261106\nstatus: open\nimpact: low\n---\n\n# 한 통만\n\n확인.\n",
                              encoding="utf-8")
            r = run(ROOT / "tools" / "vault_import.py", vault, "--quiet")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            r = run(CLIENT / "board_send.py", letter, "--no-ring")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            r = run(ROOT / "tools" / "vault_import.py", vault, "--quiet")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            ids = [row[0] for row in srv.store.conn.execute("SELECT id FROM letters").fetchall()]
            self.assertEqual(ids, ["261106_infra-to-meta_dedupe"])
            from client import board_common
            from server.store import ID_RE
            self.assertEqual(board_common.ID_RE.pattern, ID_RE.pattern)
        finally:
            srv.close()
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
