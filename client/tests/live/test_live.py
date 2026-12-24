# -*- coding: utf-8 -*-
"""실제 서버(server/, 세션 A wp1 · PR #3)로 board_watch/send/inbox 를 돌린다. 서버 코드가 없으면 건너뛴다.

서버 위치: $BOARD_WP1_DIR (wp1-server 체크아웃) > 이 저장소 루트(server/app.py 가 있으면).
    git worktree add ../wp1 origin/wp1-server
    BOARD_WP1_DIR=../wp1 python3 -m unittest discover -s client/tests -t . -v
    BOARD_WP1_DIR=../wp1 python3 -m unittest client.tests.live.test_live -v

서버를 시험이 직접 띄우고(임시 DB·토큰 JSON) 죽인다. 운영 DB 는 건드리지 않는다.
"""
import json
import os
import signal
import subprocess
import sys
import time
import unittest
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TESTS = os.path.dirname(HERE)
CLIENT = os.path.dirname(TESTS)
sys.path.insert(0, TESTS)
sys.path.insert(0, CLIENT)

import board_common as bc  # noqa: E402
import board_inbox  # noqa: E402
import board_send  # noqa: E402
import board_reply  # noqa: E402
import board_status  # noqa: E402
import board_watch  # noqa: E402
from test_client import ME, OTHER, Base, call, free_port, read  # noqa: E402


def wp1_dir():
    for d in (os.environ.get("BOARD_WP1_DIR"), os.path.dirname(CLIENT)):
        if d and os.path.exists(os.path.join(d, "server", "app.py")):
            return os.path.abspath(d)
    return None


WP1 = wp1_dir()
SAMPLE = os.path.join(os.path.dirname(CLIENT), "reference", "sample_letter.md")
TOKENS = {"admin": "bmt_test_admin", "boards": {ME: "bmt_test_meta", OTHER: "bmt_test_infra"}}


class RealServer:
    def __init__(self, tmp, port=None):
        self.tmp = tmp
        self.port = port or free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.db = os.path.join(tmp, "db.sqlite3")
        self.tokfile = os.path.join(tmp, "tokens.json")
        with open(self.tokfile, "w") as fh:
            json.dump(TOKENS, fh)
        self.p = None

    def start(self):
        self.log = open(os.path.join(self.tmp, "server.log"), "ab")
        self.p = subprocess.Popen([sys.executable, "-m", "server.app", "--port", str(self.port), "--db", self.db,
                                   "--tokens", self.tokfile, "--quiet"], cwd=WP1,
                                  stdout=self.log, stderr=subprocess.STDOUT)
        for _ in range(100):
            try:
                urllib.request.urlopen(self.url + "/v0/health", timeout=1).read()
                return self
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("서버가 안 떴다")

    def kill(self, sig=None):
        """기본은 강제 종료(SIGKILL / Windows TerminateProcess)."""
        if self.p and self.p.poll() is None:
            if sig is None:
                self.p.kill()
            else:
                self.p.send_signal(sig)
            self.p.wait(10)
        self.log.close()

    def admin(self, method, path, body=None):
        return bc.Client(self.url, TOKENS["admin"]).request(method, path, body=body)


def watch_proc(addr, url, token, *extra):
    env = dict(os.environ, BOARD_URL=url, BOARD_TOKEN=token)
    return subprocess.Popen([sys.executable, os.path.join(CLIENT, "board_watch.py"), addr] + list(extra),
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


@unittest.skipUnless(WP1, "실제 서버 코드(server/app.py) 없음 — BOARD_WP1_DIR 로 지정")
class RealServerTest(Base):
    def setUp(self):
        super().setUp()
        self.srv = RealServer(self.tmp).start()
        os.environ["BOARD_URL"] = self.srv.url

    def tearDown(self):
        self.srv.kill()
        super().tearDown()

    def send_as(self, token, path, *extra):
        os.environ["BOARD_TOKEN"] = token
        return call(board_send.main, [path] + list(extra))

    def letter(self, name="l.md", to=OTHER, frm=ME, subject="시험", impact="low"):
        return self.write(name, f"---\ntype: handoff\nfrom: {frm}\nto: {to}\nstatus: open\nimpact: {impact}\n---\n\n"
                                f"# {subject}\n\n본문\n")

    @unittest.skipUnless(os.path.exists(SAMPLE), "sample_letter.md 없음")
    def test_vault_letter_roundtrip_is_byte_identical(self):
        p = self.write("sample.md", read(SAMPLE))
        code, out, err = self.send_as(TOKENS["boards"]["role:coordinator"], p)
        self.assertEqual(code, 0, err)
        lid = [l.split(": ", 1)[1] for l in read(p).splitlines() if l.startswith("id: ")][0]
        self.assertEqual(lid, "sample")   # id 없음 → 파일 이름
        req = urllib.request.Request(f"{self.srv.url}/v0/letters/{lid}/md",
                                     headers={"Authorization": "Bearer " + TOKENS["admin"]})
        md = urllib.request.urlopen(req).read().decode("utf-8")
        self.assertEqual(md, read(p))                        # 볼트 원문 + id: 한 줄 == export
        code, out, _ = self.send_as(TOKENS["boards"]["role:coordinator"], p)   # 재전송 멱등
        self.assertIn("중복 무시", out)
        self.assertEqual(self.srv.admin("GET", "/health")["letters"], 1)

    def test_watch_wakes_via_long_poll(self):
        tok = TOKENS["boards"][OTHER]
        os.environ["BOARD_TOKEN"] = tok
        call(board_watch.main, [OTHER, "--once"])
        w = watch_proc(OTHER, self.srv.url, tok)
        time.sleep(1.0)
        self.assertIsNone(w.poll())
        code, _, err = self.send_as(TOKENS["boards"][ME], self.letter(subject="긴 폴링 실서버"))
        self.assertEqual(code, 0, err)
        out, err = w.communicate(timeout=10)
        out = out.decode("utf-8")
        self.assertEqual(w.returncode, 0, err)
        self.assertIn("긴 폴링 실서버", out)
        with open(bc.latency_log_path(), encoding="utf-8") as fh:
            row = json.loads(fh.readlines()[-1])
        self.assertLess(row["latency_ms"], 1000, row)

    def test_inbox_list_ack_and_watch_no_duplicate(self):
        for i in range(3):
            self.send_as(TOKENS["boards"][ME], self.letter(f"l{i}.md", subject=f"편지{i}"))
        os.environ["BOARD_TOKEN"] = TOKENS["boards"][OTHER]
        code, out, _ = call(board_inbox.main, [OTHER, "-l"])
        self.assertIn("열린 핸드오프 3통", out)
        self.assertIn("↳ role:coordinator · 편지2", out)
        code, out, _ = call(board_watch.main, [OTHER])
        self.assertIn("새 편지 3통", out)
        code, out, _ = call(board_watch.main, [OTHER, "--once"])
        self.assertIn("새 편지 없음", out)
        call(board_inbox.main, [OTHER, "--ack-all"])
        code, out, _ = call(board_inbox.main, [OTHER, "--json"])
        self.assertEqual(json.loads(out), [])

    def test_own_broadcast_not_in_my_board(self):
        self.send_as(TOKENS["boards"][ME], self.letter(to="all", subject="방송"))
        os.environ["BOARD_TOKEN"] = TOKENS["boards"][ME]
        self.assertIn("새 편지 없음", call(board_watch.main, [ME, "--once"])[1])
        os.environ["BOARD_TOKEN"] = TOKENS["boards"][OTHER]
        _, out, _ = call(board_inbox.main, [OTHER])
        self.assertIn("[방송", out)

    def test_server_restart_watch_recovers(self):
        tok = TOKENS["boards"][OTHER]
        os.environ["BOARD_TOKEN"] = tok
        call(board_watch.main, [OTHER, "--once"])
        w = watch_proc(OTHER, self.srv.url, tok, "--interval", "0.3", "--fail-limit", "99")
        time.sleep(1.0)
        self.srv.kill()                                       # SIGKILL — 긴 폴링 도중
        time.sleep(1.0)
        self.srv = RealServer(self.tmp, port=self.srv.port).start()
        time.sleep(0.5)
        self.send_as(TOKENS["boards"][ME], self.letter(subject="재시작 뒤 실서버"))
        out, err = w.communicate(timeout=15)
        self.assertEqual(w.returncode, 0, err)
        self.assertIn("재시작 뒤 실서버", out.decode("utf-8"))
        self.assertIn("서버 불통", err.decode("utf-8"))

    def test_wrong_and_foreign_token(self):
        os.environ["BOARD_TOKEN"] = "bmt_nope"
        self.assertEqual(call(board_watch.main, [OTHER, "--once"])[0], 2)
        os.environ["BOARD_TOKEN"] = TOKENS["boards"][ME]      # 남의 게시판 → 403
        code, _, err = call(board_watch.main, [OTHER, "--once"])
        self.assertEqual(code, 2)
        self.assertIn("403", err)
        code, _, err = self.send_as(TOKENS["boards"][OTHER], self.letter(frm=ME))   # from 위조 → 403
        self.assertEqual(code, 2)

    def test_id_conflict_is_error(self):
        p = self.letter()
        self.send_as(TOKENS["boards"][ME], p)
        text = read(p).replace(f"from: {ME}", f"from: {OTHER}").replace(f"to: {OTHER}", f"to: {ME}")
        q = self.write("conflict.md", text)
        code, _, err = self.send_as(TOKENS["boards"][OTHER], q)
        self.assertEqual(code, 2)
        self.assertIn("409", err)

    def test_1000_letters_paging(self):
        c = bc.Client(self.srv.url, TOKENS["admin"])
        for i in range(1000):
            c.post({"from": ME, "to": [OTHER] if i % 3 else ["all"], "subject": f"대량{i}", "body_md": "x",
                    "impact": "low"})
        os.environ["BOARD_TOKEN"] = TOKENS["boards"][OTHER]
        t0 = time.monotonic()
        code, out, _ = call(board_watch.main, [OTHER, "--wake", "all"])
        self.assertIn("새 편지 1000통", out)
        self.assertLess(time.monotonic() - t0, 15)
        # 커서는 단조 증가일 뿐 연속은 아니다(API.md v1 변경점 13, 통합 F) — 서버가 아는 마지막 커서와 같아야 한다
        self.assertEqual(bc.load_json(bc.state_path(OTHER), {})["cursor"], self.srv.admin("GET", "/health")["cursor"])
        code, out, _ = call(board_inbox.main, [OTHER])
        self.assertIn("열린 핸드오프 1000통", out)
        call(board_inbox.main, [OTHER, "--ack-all"])
        self.assertIn("열린 핸드오프 0통", call(board_inbox.main, [OTHER])[1])

    def test_two_boards_concurrent_watch(self):
        procs = []
        for addr in (ME, OTHER):
            tok = TOKENS["boards"][addr]
            os.environ["BOARD_TOKEN"] = tok
            call(board_watch.main, [addr, "--once"])
            procs.append(watch_proc(addr, self.srv.url, tok, "--wake", "all"))
        time.sleep(1.0)
        bc.Client(self.srv.url, TOKENS["admin"]).post({"from": "role:x", "to": ["all"], "subject": "전원",
                                                       "body_md": "x"})
        for p in procs:
            out, err = p.communicate(timeout=10)
            self.assertEqual(p.returncode, 0, err)
            self.assertIn("전원", out.decode("utf-8"))


    # ── 추가: 원문 모양·긴 폴링 상태·편지함 대조 ─────────────────────────────
    def test_odd_shaped_vault_letter_roundtrip(self):
        """키 순서 뒤섞임·주석·cc: []·CRLF·빈 줄 둘·끝 줄바꿈 없음 — meta._fm 으로 export == 원문 + id."""
        raw = ("---\r\nimpact: low\r\n# 주석 줄\r\nto: [role:lead]\r\ncc: []\r\nfrom: role:coordinator\r\n"
               "status: open\r\n---\r\n\r\n\r\n# 이상한 모양\r\n\r\n본문 끝 줄바꿈 없음")
        p = os.path.join(self.tmp, "odd.md")
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write(raw)
        code, out, err = self.send_as(TOKENS["boards"][ME], p)
        self.assertEqual(code, 0, err)
        with open(p, encoding="utf-8", newline="") as fh:
            sent = fh.read()
        lid = [l for l in sent.split("\r\n") if l.startswith("id: ")][0][4:]
        req = urllib.request.Request(f"{self.srv.url}/v0/letters/{lid}/md",
                                     headers={"Authorization": "Bearer " + TOKENS["admin"]})
        md = urllib.request.urlopen(req).read().decode("utf-8")
        self.assertEqual(md, sent)

    def test_health_shows_waiting_long_poll(self):
        tok = TOKENS["boards"][OTHER]
        os.environ["BOARD_TOKEN"] = tok
        call(board_watch.main, [OTHER, "--once"])
        w = watch_proc(OTHER, self.srv.url, tok)
        try:
            for _ in range(40):
                h = self.srv.admin("GET", "/health")
                if h.get("waiting"):
                    break
                time.sleep(0.1)
            self.assertEqual(h.get("waiting"), 1)                   # 감시가 긴 폴링으로 붙어 있다
        finally:
            w.kill()
            w.communicate()

    def test_inbox_matches_inbox_py_on_real_server(self):
        ref = os.path.join(os.path.dirname(CLIENT), "reference", "inbox.py")
        if not os.path.exists(ref):
            self.skipTest("reference/inbox.py 없음")
        vault = os.path.join(self.tmp, "vault")
        os.makedirs(os.path.join(vault, "_meta", "handoffs"))
        os.makedirs(os.path.join(vault, "_meta", "tools"))
        import shutil
        shutil.copy(ref, os.path.join(vault, "_meta", "tools", "inbox.py"))
        for i, (to, cc, imp, created) in enumerate([(OTHER, "", "high", "261101"), ("all", "", "low", "261105"),
                                                     ("role:z", OTHER, "medium", "261104")]):
            text = (f"---\ntype: handoff\nfrom: {ME}\nto: {to}\n" + (f"cc: [{cc}]\n" if cc else "")
                    + f"created: {created}\nstatus: open\nimpact: {imp}\n---\n\n# 대조 {i}\n")
            p = self.write(f"c{i}.md", text)
            self.send_as(TOKENS["boards"][ME], p)
            lid = [l for l in read(p).splitlines() if l.startswith("id: ")][0][4:]
            shutil.copy(p, os.path.join(vault, "_meta", "handoffs", bc.vault_name(lid)))
        os.environ["BOARD_TOKEN"] = TOKENS["boards"][OTHER]
        for extra in ([], ["--direct"]):
            want = subprocess.run([sys.executable, os.path.join(vault, "_meta", "tools", "inbox.py"), OTHER] + extra,
                                  capture_output=True, text=True, encoding="utf-8")
            code, out, _ = call(board_inbox.main, [OTHER] + extra)
            with self.subTest(extra=extra):
                self.assertEqual(out, want.stdout)
                self.assertEqual(code, want.returncode)

    def test_bell_and_board_same_device_single_wake(self):
        tok = TOKENS["boards"][OTHER]
        os.environ["BOARD_TOKEN"] = tok
        call(board_watch.main, [OTHER, "--once"])
        w = watch_proc(OTHER, self.srv.url, tok)
        time.sleep(1.0)
        code, _, err = self.send_as(TOKENS["boards"][ME], self.letter(subject="초인종 실서버"))
        self.assertIn("초인종", err)
        out, err = w.communicate(timeout=10)
        out = out.decode("utf-8")
        self.assertIn("새 편지 1통 (게시판", out)
        self.assertEqual(out.count("확인하라"), 1)

    def test_backup_restore_cursor_regression(self):
        """서버 DB 를 옛 사본으로 바꿔 끼워도(복원) 감시가 새 편지를 본다 — 커서 역행 감지."""
        import shutil
        os.environ["BOARD_TOKEN"] = TOKENS["boards"][OTHER]
        self.srv.kill(getattr(signal, "SIGTERM", None))
        shutil.copy(self.srv.db, self.srv.db + ".bak")              # 빈 DB 사본(복원본)
        self.srv = RealServer(self.tmp, port=self.srv.port).start()
        for i in range(3):
            self.send_as(TOKENS["boards"][ME], self.letter(f"b{i}.md", subject=f"복원 전 {i}"))
        os.environ["BOARD_TOKEN"] = TOKENS["boards"][OTHER]
        call(board_watch.main, [OTHER])                              # 커서 3
        self.srv.kill(getattr(signal, "SIGTERM", None))
        shutil.copy(self.srv.db + ".bak", self.srv.db)               # 복원
        for ext in ("-wal", "-shm"):
            if os.path.exists(self.srv.db + ext):
                os.remove(self.srv.db + ext)
        self.srv = RealServer(self.tmp, port=self.srv.port).start()
        self.send_as(TOKENS["boards"][ME], self.letter("after.md", subject="복원 뒤 실서버"))
        os.environ["BOARD_TOKEN"] = TOKENS["boards"][OTHER]
        code, out, err = call(board_watch.main, [OTHER, "--once"])
        self.assertIn("복원 뒤 실서버", out)
        self.assertIn("복원된 듯", err)


    # ── v1 기능: 상태·일괄 확인·답장·여러 주소 ─────────────────────────────────
    def per_addr_tokens(self):
        for addr, tok in TOKENS["boards"].items():
            p = os.path.join(bc.config_dir(), "tokens", bc.url_addr(addr))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as fh:
                fh.write(tok)
        os.environ.pop("BOARD_TOKEN", None)

    def test_status_change_reflects_in_inbox_and_export(self):
        p = self.letter(subject="상태 시험")
        self.send_as(TOKENS["boards"][ME], p)
        lid = [l for l in read(p).splitlines() if l.startswith("id: ")][0][4:]
        os.environ["BOARD_TOKEN"] = TOKENS["boards"][OTHER]
        code, out, err = call(board_status.main, [OTHER, lid])
        self.assertEqual(code, 0, err)
        self.assertIn("open → done", out)
        self.assertIn("열린 핸드오프 0통", call(board_inbox.main, [OTHER])[1])
        self.assertIn("열린 핸드오프 1통", call(board_inbox.main, [OTHER, "--status", "done"])[1])
        req = urllib.request.Request(f"{self.srv.url}/v0/letters/{lid}/md",
                                     headers={"Authorization": "Bearer " + TOKENS["admin"]})
        self.assertIn("status: done", urllib.request.urlopen(req).read().decode("utf-8"))
        code, out, _ = call(board_inbox.main, [OTHER, "--set-status", "open", lid])
        self.assertIn("done → open", out)

    def test_bulk_ack_on_real_server(self):
        c = bc.Client(self.srv.url, TOKENS["admin"])
        for i in range(50):
            c.post({"from": ME, "to": [OTHER], "subject": f"일괄{i}", "body_md": "x"})
        os.environ["BOARD_TOKEN"] = TOKENS["boards"][OTHER]
        _, out, _ = call(board_inbox.main, [OTHER, "--ack-all"])
        self.assertIn("50통 수신 확인", out)
        self.assertIn("열린 핸드오프 0통", call(board_inbox.main, [OTHER])[1])

    def test_reply_round_trip(self):
        self.per_addr_tokens()
        p = self.letter(subject="질문 실서버")
        self.send_as(TOKENS["boards"][ME], p)
        os.environ.pop("BOARD_TOKEN", None)
        lid = [l for l in read(p).splitlines() if l.startswith("id: ")][0][4:]
        code, out, err = call(board_reply.main, [OTHER, lid, "-m", "답 실서버", "--ack", "--done"])
        self.assertEqual(code, 0, err)
        code, out, _ = call(board_watch.main, [ME, "--once"])
        self.assertIn("lead → coordinator: 회신 — 질문 실서버", out)
        r = bc.Client(self.srv.url, TOKENS["admin"]).letter(lid)
        self.assertEqual(r["status"], "done")
        self.assertTrue(any(a["board"] == OTHER for a in r["acks"]))

    def test_multi_watch_real_server(self):
        self.per_addr_tokens()
        call(board_watch.main, [ME, OTHER, "--once"])
        env = dict(os.environ, BOARD_URL=self.srv.url)
        env.pop("BOARD_TOKEN", None)
        w = subprocess.Popen([sys.executable, os.path.join(CLIENT, "board_watch.py"), ME, OTHER], env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        time.sleep(1.0)
        bc.Client(self.srv.url, TOKENS["admin"]).post({"from": "role:x", "to": [OTHER], "subject": "여럿 감시",
                                                       "body_md": "x"})
        out, err = w.communicate(timeout=10)
        self.assertEqual(w.returncode, 0, err)
        self.assertIn("📬 role:lead 앞 새 편지 1통", out.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
