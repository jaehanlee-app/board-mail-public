# -*- coding: utf-8 -*-
"""도구 시험 — latency_report.py · board_watch_loop.sh · board_bell.py · 플랫폼 공통점."""
import ast
import json
import os
import shutil
import subprocess
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CLIENT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, CLIENT)

import board_bell  # noqa: E402
import board_common as bc  # noqa: E402
import latency_report  # noqa: E402
from fake_server import FakeServer  # noqa: E402
from test_client import ME, OTHER, TOK, Base, call  # noqa: E402
from test_edges import Bg, setup_env  # noqa: E402

SH = shutil.which("sh")


def rows(*lat, source="게시판", addr=ME, day="2026-11-05"):
    return [{"id": f"x{i}", "addr": addr, "from": OTHER, "source": source, "created_at": None,
             "woke_at": f"{day}T12:00:{i % 60:02d}.000+09:00", "latency_ms": v, "mode": "wait=25"}
            for i, v in enumerate(lat)]


class LatencyReportTest(Base):
    def log(self, rs, path=None):
        path = path or bc.latency_log_path()
        bc.append_jsonl(path, rs)
        return path

    def test_summary_table(self):
        self.log(rows(10, 20, 30, 40, 1000) + rows(None, source="초인종 — 서버 불통"))
        code, out, _ = call(latency_report.main, [])
        self.assertEqual(code, 0)
        self.assertIn("6통 (측정 5 · 생성 시각 모름 1)", out)
        self.assertIn("| 게시판 | 5 | 30 | 1,000 | 1,000 | 1,000 | 10 |", out)
        self.assertIn("| 초인종 | 1 | — |", out)

    def test_percentiles_nearest_rank(self):
        s = latency_report.stats(rows(*range(1, 101)))
        self.assertEqual((s["median"], s["p90"], s["p95"], s["max"], s["min"]), (50, 90, 95, 100, 1))

    def test_json_group_filter_and_limit(self):
        self.log(rows(5, 6, source="게시판", addr=ME) + rows(9000, addr=OTHER, day="2026-11-06"))
        code, out, _ = call(latency_report.main, ["--json", "--by", "addr"])
        d = json.loads(out)
        self.assertEqual(d["groups"][ME]["n"], 2)
        self.assertEqual(d["groups"][OTHER]["max"], 9000)
        code, out, _ = call(latency_report.main, ["--limit-ms", "5000"])
        self.assertEqual(code, 1)
        self.assertIn("5,000ms 넘은 편지 1통", out)
        code, out, _ = call(latency_report.main, ["--since", "2026-11-06", "--json"])
        self.assertEqual(json.loads(out)["total"]["n"], 1)
        code, out, _ = call(latency_report.main, ["--addr", ME, "--limit-ms", "5000"])
        self.assertEqual(code, 0)

    def test_many_files_bad_lines_and_empty(self):
        a = self.log(rows(1), os.path.join(self.tmp, "a.jsonl"))
        b = os.path.join(self.tmp, "b.jsonl")
        with open(b, "w", encoding="utf-8") as fh:
            fh.write('{"latency_ms": 3, "source": "게시판"}\n깨진 줄\n\n')
        code, out, _ = call(latency_report.main, [a, b, "--by", "day"])
        self.assertIn("2통", out)
        self.assertIn("깨진 줄 1개", out)
        self.assertEqual(call(latency_report.main, [os.path.join(self.tmp, "없음.jsonl")])[0], 2)

    def test_end_to_end_with_watch(self):
        with FakeServer(TOK) as srv:
            setup_env(srv)
            call(board_watch_main(), [ME, "--once"])
            for i in range(3):
                w = Bg([ME])
                time.sleep(0.3)
                srv.store.add(**{"from": OTHER, "to": [ME], "subject": f"e2e{i}"})
                w.result(self)
        code, out, _ = call(latency_report.main, ["--json"])
        d = json.loads(out)
        self.assertEqual(d["total"]["measured"], 3)
        self.assertLess(d["total"]["max"], 2000)


def board_watch_main():
    import board_watch
    return board_watch.main


@unittest.skipUnless(SH, "sh 없음(Windows 기본 셸) — Git Bash·WSL 에서 돈다")
class LoopTest(Base):
    def loop(self, srv, *args, env=None, timeout=20):
        e = dict(os.environ, BOARD_URL=srv.url if srv else "http://127.0.0.1:9", BOARD_TOKEN="tok-meta",
                 BOARD_PYTHON=sys.executable)
        e.update(env or {})
        return subprocess.Popen([SH, os.path.join(CLIENT, "board_watch_loop.sh"), ME] + list(args), env=e,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def test_rearms_until_max(self):
        with FakeServer(TOK) as srv:
            setup_env(srv)
            call(board_watch_main(), [ME, "--once"])
            hook = os.path.join(self.tmp, "hook.txt")
            p = self.loop(srv, env={"BOARD_LOOP_MAX": "3", "BOARD_LOOP_ON_WAKE": f"cat >> '{hook}'"})
            for i in range(3):
                time.sleep(0.8)
                srv.store.add(**{"from": OTHER, "to": [ME], "subject": f"루프{i}"})
            out, err = p.communicate(timeout=20)
        out, err = out.decode("utf-8"), err.decode("utf-8")
        self.assertEqual(p.returncode, 0, err)
        for i in range(3):
            self.assertIn(f"루프{i}", out)
        self.assertEqual(out.count("확인하라"), 3)                   # 편지마다 한 번
        self.assertIn("깨움 #3", err)
        with open(hook, encoding="utf-8") as fh:
            self.assertEqual(fh.read().count("📬"), 3)

    def test_stops_on_auth_error(self):
        with FakeServer(TOK) as srv:
            p = self.loop(srv, env={"BOARD_TOKEN": "nope"})
            out, err = p.communicate(timeout=20)
        self.assertEqual(p.returncode, 2)
        self.assertIn("루프를 멈춘다", err.decode("utf-8"))

    def test_once_passthrough(self):
        with FakeServer(TOK) as srv:
            p = self.loop(srv, "--once")
            out, _ = p.communicate(timeout=20)
        self.assertEqual(p.returncode, 0)
        self.assertIn("새 편지 없음", out.decode("utf-8"))

    def test_usage(self):
        p = subprocess.run([SH, os.path.join(CLIENT, "board_watch_loop.sh")], capture_output=True)
        self.assertEqual(p.returncode, 2)
        self.assertIn("board_watch_loop.sh", p.stdout.decode("utf-8"))


class BellCliTest(Base):
    def test_ring_list_and_missing(self):
        self.assertEqual(call(board_bell.main, [ME, "x.md"])[0], 1)          # 감시 없음
        for b in (ME, OTHER):
            os.makedirs(bc.bell_dir(b))
        code, out, _ = call(board_bell.main, [ME, "/vault/_meta/handoffs/261105_a-to-b.md"])
        self.assertEqual(code, 0)
        self.assertIn("확인하라 — 261105_a-to-b.md", out)
        code, out, _ = call(board_bell.main, ["all", "y.md", "--from", OTHER])
        self.assertIn(ME, out)
        self.assertNotIn(f"{OTHER} ←", out)
        code, out, _ = call(board_bell.main, ["--list"])
        self.assertIn("쌓인 초인종 2", out)
        self.assertEqual(call(board_bell.main, [])[0], 2)

    def test_manual_bell_wakes_watch(self):
        with FakeServer(TOK) as srv:
            setup_env(srv)
            call(board_watch_main(), [ME, "--once"])
            w = Bg([ME, "--bell-grace", "0.2"])
            time.sleep(0.4)
            call(board_bell.main, [ME, "261105_hand.md"])
            code, out, _ = w.result(self)
        self.assertIn("확인하라 — 261105_hand.md", out)


class PlatformTest(unittest.TestCase):
    FILES = [f for f in os.listdir(CLIENT) if f.endswith(".py")]

    def test_python38_syntax(self):
        """macOS 기본 python3(3.9)·옛 3.8 에서도 문법 오류가 없다."""
        for f in self.FILES:
            with open(os.path.join(CLIENT, f), encoding="utf-8") as fh:
                ast.parse(fh.read(), filename=f, feature_version=(3, 8))

    def test_stdlib_only(self):
        """표준 라이브러리 + 같은 폴더 모듈만 import 한다."""
        allowed = set(getattr(sys, "stdlib_module_names", ())) or {
            "argparse", "datetime", "json", "os", "random", "re", "socket", "threading", "urllib", "subprocess",
            "sys", "time", "statistics", "shutil", "tempfile", "shlex", "fcntl", "msvcrt", "signal", "copy", "ast",
            "http", "io", "contextlib", "textwrap", "unittest", "hashlib", "csv", "concurrent", "types", "pathlib", "queue", "sqlite3", "uuid", "difflib"}
        local = {f[:-3] for f in self.FILES}
        for f in self.FILES:
            with open(os.path.join(CLIENT, f), encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name.split(".")[0] for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module.split(".")[0]]
                for n in names:
                    with self.subTest(file=f, module=n):
                        self.assertTrue(n in allowed or n in local, n)

    def test_no_posix_only_calls_at_import(self):
        """fcntl·shlex 는 함수 안에서만 import — Windows 에서 모듈을 불러도 안 죽는다."""
        for f in self.FILES:
            with open(os.path.join(CLIENT, f), encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            top = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
            mods = {a.name for n in top if isinstance(n, ast.Import) for a in n.names}
            self.assertFalse(mods & {"fcntl", "msvcrt", "termios", "pwd", "grp"}, f)

    def test_utf8_output_survives_cp949(self):
        """UTF-8 아닌 콘솔(Windows cp949·C 로캘)로 파이프돼도 이모지 출력에 죽지 않는다."""
        env = dict(os.environ, PYTHONIOENCODING="", PYTHONUTF8="0", LC_ALL="C", BOARD_MAIL_HOME="/nonexistent-x")
        env.pop("PYTHONIOENCODING")
        p = subprocess.run([sys.executable, "-X", "utf8=0", os.path.join(CLIENT, "board_bell.py"), "--list"],
                           env=env, capture_output=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("🔔", p.stdout.decode("utf-8"))

    def test_config_paths_use_home_and_env(self):
        old = {k: os.environ.get(k) for k in ("BOARD_MAIL_HOME", "XDG_CONFIG_HOME")}
        try:
            os.environ.pop("BOARD_MAIL_HOME", None)
            os.environ["XDG_CONFIG_HOME"] = os.path.join("C:", "x") if os.name == "nt" else "/x"
            self.assertTrue(bc.config_dir().endswith("board-mail"))
            os.environ.pop("XDG_CONFIG_HOME")
            self.assertEqual(bc.config_dir(), os.path.join(os.path.expanduser("~"), ".config", "board-mail"))
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
