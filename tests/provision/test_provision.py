"""tools/provision.py — 명단 80명 → 게시판 80개·토큰·배포 파일, 실제 서버로 로그인 확인.

    python3 -m unittest discover -s tests/provision -t . -v
"""
import contextlib
import csv
import io
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT))

from server.tests.helpers import LiveServer  # noqa: E402
import provision  # noqa: E402

SAMPLE = ROOT / "tools" / "roster.sample.csv"


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = provision.main(argv)
    return rc, out.getvalue() + err.getvalue()


class Provision(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)
        self.srv = LiveServer(str(self.d / "db.sqlite3"))
        self.db = self.srv.db

    def tearDown(self):
        self.srv.close()
        self.tmp.cleanup()

    def test_sample_is_committed_and_valid(self):
        self.assertEqual(SAMPLE.read_text(encoding="utf-8"), provision.sample_roster(),
                         "tools/roster.sample.csv 는 `provision.py sample` 결과와 같아야 한다")
        rows = provision.read_roster(SAMPLE)
        self.assertEqual(len(rows), 80)
        self.assertEqual(len({r["address"] for r in rows}), 80)
        self.assertGreaterEqual(len({r["team"] for r in rows}), 6)
        self.assertEqual({r["device"] for r in rows}, {"dev1", "dev2", "dev3", "win"})

    def test_run_80_boards_tokens_and_files(self):
        out = self.d / "dist"
        rc, log = run(["--db", self.db, "run", str(SAMPLE), "--out", str(out), "--url", self.srv.base,
                       "--admin", "phone", "--verify", self.srv.base])
        self.assertEqual(rc, 0, log)
        self.assertIn("새로 80", log)
        self.assertIn("로그인 성공, 실패 0", log)
        self.assertIn("토큰 80개", log)
        rows = provision.read_roster(SAMPLE)

        # 게시판 80개 — 관리자 /v0/boards
        admin = (out / "admin_token").read_text().strip()
        st, b = self.srv.req("GET", "/v0/boards", token=admin)
        self.assertEqual(st, 200)
        self.assertEqual({x["address"] for x in b["boards"]} - {"user"}, {r["address"] for r in rows})  # 폰 user 는 늘 있다(v1)

        # 직원별 파일: staff/<url>/.config/board-mail/tokens/<url>, 권한 0600, 서버 주소
        for r in rows:
            u = r["address"].replace(":", "__", 1)
            home = out / "staff" / u / ".config" / "board-mail"
            tok = home / "tokens" / u
            self.assertTrue(tok.is_file(), u)
            self.assertEqual(stat.S_IMODE(tok.stat().st_mode), 0o600)
            self.assertEqual((home / "server").read_text().strip(), self.srv.base)
            self.assertEqual(sorted(p.name for p in (home / "tokens").iterdir()), [u])
        # 기기별 꾸러미: 그 기기 직원 수만큼
        for dev in ("dev1", "dev2", "dev3", "win"):
            want = sorted(r["address"].replace(":", "__", 1) for r in rows if r["device"] == dev)
            got = sorted(p.name for p in (out / "devices" / dev / ".config" / "board-mail" / "tokens").iterdir())
            self.assertEqual(got, want, dev)
        # 토큰은 서로 다르고, 남의 게시판은 403
        toks = {r["address"]: (out / "staff" / r["address"].replace(":", "__", 1) / ".config" / "board-mail"
                               / "tokens" / r["address"].replace(":", "__", 1)).read_text().strip() for r in rows}
        self.assertEqual(len(set(toks.values())), 80)
        st, _ = self.srv.req("GET", "/v0/boards/role__coordinator/letters", token=toks["role:lead"])
        self.assertEqual(st, 403)
        # manifest 에 토큰 원문이 없다
        man = (out / "manifest.csv").read_text(encoding="utf-8")
        self.assertFalse(any(t in man for t in toks.values()))
        self.assertEqual(len(list(csv.DictReader(io.StringIO(man)))), 80)

        # 기기 꾸러미 install.sh 로 실제 깔기
        home = self.d / "home-dev2"
        r = subprocess.run(["sh", str(out / "devices" / "dev2" / "install.sh")],
                           env=dict(os.environ, HOME=str(home)), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        n_mba = sum(1 for x in rows if x["device"] == "dev2")
        self.assertEqual(len(list((home / ".config" / "board-mail" / "tokens").iterdir())), n_mba)

        # 다시 돌리면 그대로(kept), --rotate 면 교체·옛 토큰 401
        rc, log = run(["--db", self.db, "run", str(SAMPLE), "--out", str(self.d / "dist2"), "--url", self.srv.base])
        self.assertIn("새로 0 · 그대로 80", log)
        rc, log = run(["--db", self.db, "run", str(SAMPLE), "--out", str(self.d / "dist3"), "--url", self.srv.base,
                       "--rotate", "--verify", self.srv.base])
        self.assertEqual(rc, 0, log)
        self.assertIn("교체 80", log)
        st, _ = self.srv.req("GET", "/v0/boards/role__coordinator/letters", token=toks["role:coordinator"])
        self.assertEqual(st, 401)

    def test_bad_roster(self):
        bad = self.d / "bad.csv"
        bad.write_text("address,team,device\nrole:a,t,dev2\nrole:a,t,dev3\nmeta,t,dev2\nrole:b,t,\n", encoding="utf-8")
        rc, log = run(["check", str(bad)])
        self.assertEqual(rc, 2)
        self.assertIn("3행: role:a 가 2행과 겹친다", log)
        self.assertIn("4행: 주소 형식", log)
        self.assertIn("5행: role:b 의 device 가 비었다", log)
        nohdr = self.d / "nohdr.csv"
        nohdr.write_text("addr,dev\n", encoding="utf-8")
        self.assertEqual(run(["check", str(nohdr)])[0], 2)


class GuardRoster(unittest.TestCase):
    def test_add_guard_roster_appends_once(self):
        with tempfile.TemporaryDirectory() as t:
            g = pathlib.Path(t) / "sub" / "roster.csv"
            rows = [{"address": "proj:a", "device": "dev1"}, {"address": "proj:b", "device": "dev2"}]
            self.assertEqual(provision.add_guard_roster(g, rows), 2)
            self.assertEqual(g.read_text(encoding="utf-8").splitlines(), ["address,device", "proj:a,dev1", "proj:b,dev2"])
            self.assertEqual(provision.add_guard_roster(g, rows + [{"address": "proj:c", "device": "dev1"}]), 1)
            self.assertEqual(g.read_text(encoding="utf-8").splitlines()[-1], "proj:c,dev1")
            self.assertEqual(provision.add_guard_roster(g, rows), 0)


if __name__ == "__main__":
    unittest.main()
