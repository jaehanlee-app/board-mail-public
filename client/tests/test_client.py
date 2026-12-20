# -*- coding: utf-8 -*-
"""WP2 클라이언트 시험 — 가짜 서버로 돌린다.

    python -m unittest discover -s client/tests -v      # 저장소 루트에서
    cd client && python -m unittest -v                   # client/ 에서
"""
import contextlib
import io
import os
import re
import shutil
import socket
import sys
import tempfile
import textwrap
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import board_common as bc  # noqa: E402
import board_inbox  # noqa: E402
import board_send  # noqa: E402
import board_watch  # noqa: E402
from fake_server import ADMIN, FakeServer  # noqa: E402

ME, OTHER = "role:coordinator", "role:lead"
TOK = {"tok-meta": ME, "tok-infra": OTHER}

SAMPLE = textwrap.dedent("""\
    ---
    type: handoff
    from: role:lead
    to: role:coordinator
    cc: [proj:p29]
    for_program: teams
    status: open
    impact: high
    ---

    # team-infra → meta: 시험 편지

    본문 한 줄.
    """)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def read(p):
    with open(p, encoding="utf-8") as fh:
        return fh.read()


def call(fn, argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = fn(argv)
    return code, out.getvalue(), err.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = {k: os.environ.get(k) for k in ("BOARD_MAIL_HOME", "BOARD_TOKEN", "BOARD_URL",
                                                   "BOARD_INBOX_PY", "XDG_CONFIG_HOME")}
        for k in self.env:
            os.environ.pop(k, None)
        os.environ["BOARD_MAIL_HOME"] = os.path.join(self.tmp, "cfg")

    def tearDown(self):
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel, text):
        p = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text)
        return p


# ── 공통 ────────────────────────────────────────────────────────────────────
class CommonTest(Base):
    def test_url_addr(self):
        self.assertEqual(bc.url_addr("proj:server-tools"), "proj__server-tools")

    def test_letter_id_format(self):
        lid = bc.new_letter_id("role:coordinator")
        self.assertRegex(lid, r"^\d{6}-\d{6}_role__coordinator_\d{6}$")

    def test_frontmatter(self):
        fm, body = bc.parse_frontmatter(SAMPLE)
        self.assertEqual(fm["from"], "role:lead")
        self.assertEqual(fm["cc"], ["proj:p29"])
        self.assertTrue(body.lstrip().startswith("# team-infra"))
        self.assertEqual(bc.parse_frontmatter("본문만")[0], {})

    def test_as_list(self):
        self.assertEqual(bc.as_list("[a, 'b' c]"), ["a", "b", "c"])
        self.assertEqual(bc.as_list(""), [])
        self.assertEqual(bc.as_list(["x", " "]), ["x"])

    def test_token_order(self):
        self.assertEqual(bc.token_for(ME), "")
        self.write("cfg/token", "common\n")
        self.assertEqual(bc.token_for(ME), "common")
        self.write("cfg/tokens/role__coordinator", "per-addr\n")
        self.assertEqual(bc.token_for(ME), "per-addr")
        self.assertEqual(bc.token_for(OTHER), "common")
        os.environ["BOARD_TOKEN"] = "env"
        self.assertEqual(bc.token_for(ME), "env")
        self.assertEqual(bc.token_for(ME, "cli"), "cli")

    def test_server_order(self):
        self.assertEqual(bc.server_url(), bc.DEFAULT_SERVER)
        self.write("cfg/server", "http://file:1/\n")
        self.assertEqual(bc.server_url(), "http://file:1")
        os.environ["BOARD_URL"] = "http://env:2"
        self.assertEqual(bc.server_url(), "http://env:2")
        self.assertEqual(bc.server_url("http://cli:3/"), "http://cli:3")

    def test_unreachable(self):
        c = bc.Client(f"http://127.0.0.1:{free_port()}", "t", timeout=2)
        with self.assertRaises(bc.Unreachable):
            c.health()


# ── 보내기 ──────────────────────────────────────────────────────────────────
class SendTest(Base):
    def test_build(self):
        letter, _, _ = board_send.build(SAMPLE)
        self.assertEqual(letter["to"], ["role:coordinator"])
        self.assertEqual(letter["subject"], "team-infra → meta: 시험 편지")
        self.assertEqual(letter["impact"], "high")
        self.assertEqual({k: v for k, v in letter["meta"].items() if k != "_fm"}, {"type": "handoff", "status": "open"})
        self.assertTrue(letter["meta"]["_fm"]["text"].startswith("type: handoff\nfrom: role:lead\n"))
        self.assertEqual(letter["meta"]["_fm"]["sep"], "\n")
        self.assertTrue(letter["body_md"].startswith("# team-infra"))
        self.assertIn("본문 한 줄", letter["body_md"])
        self.assertNotIn("meta", board_send.build(SAMPLE, with_meta=False)[0])

    def test_build_errors(self):
        for bad in ("본문만", "---\nto: x\n---\n", "---\nfrom: x\n---\n"):
            with self.assertRaises(ValueError):
                board_send.build(bad)

    def test_send_writes_id_and_is_idempotent(self):
        p = self.write("letter.md", SAMPLE)
        with FakeServer(TOK) as srv:
            os.environ["BOARD_URL"] = srv.url
            os.environ["BOARD_TOKEN"] = "tok-infra"
            code, out, err = call(board_send.main, [p])
            self.assertEqual(code, 0, err)
            text = read(p)
            lid = re.search(r"^id: (\S+)$", text, re.M).group(1)
            self.assertEqual(lid, "letter")   # id 없음 → 파일 이름
            self.assertTrue(text.startswith("---\ntype: handoff\n"))
            self.assertTrue(text.endswith(SAMPLE.split("---\n", 2)[2]))   # 본문은 그대로
            code, out, _ = call(board_send.main, [p])                      # 재전송
            self.assertEqual(code, 0)
            self.assertIn("중복", out)
            self.assertEqual(len(srv.store.letters), 1)
            self.assertEqual(srv.store.letters[0]["id"], lid)
            self.assertEqual(srv.store.letters[0]["cc"], ["proj:p29"])

    def test_unknown_recipient_is_refused_with_candidates_only_when_roster_exists(self):
        p = self.write("l.md", SAMPLE.replace("to: role:coordinator", "to: role:metta"))
        with FakeServer(TOK) as srv:
            os.environ["BOARD_URL"] = srv.url
            os.environ["BOARD_TOKEN"] = "tok-infra"
            code, _, _ = call(board_send.main, [p])                       # 명단 없음(맥미니 밖) → 검사 안 함, 서버 몫
            self.assertEqual(code, 0)
            self.write("cfg/roster.csv", "address,team,device\nrole:coordinator,infra,dev1\nrole:lead,infra,dev1\nproj:p29,x,dev1\n")
            p2 = self.write("l2.md", SAMPLE.replace("to: role:coordinator", "to: role:metta"))
            code, _, err = call(board_send.main, [p2])
            self.assertEqual(code, 2)
            self.assertIn("role:metta", err)
            self.assertIn("role:coordinator", err)                                # 후보
            self.assertEqual(len([l for l in srv.store.letters]), 1)       # 두 번째는 안 올라갔다
            p3 = self.write("l3.md", SAMPLE)
            code, _, _ = call(board_send.main, [p3])                       # 정상 주소는 통과
            self.assertEqual(code, 0)

    def test_reply_marker_fills_in_reply_to_and_retries_without_on_mismatch(self):
        letter, _, _ = board_send.build(SAMPLE.replace("\n---\n", "\n---\n", 1))
        self.assertNotIn("in_reply_to", letter)
        body = SAMPLE + "\n회신 대상: [[261220-orig_letter]]\n\n본문\n"
        letter, _, _ = board_send.build(body)
        self.assertEqual(letter["in_reply_to"], "261220-orig_letter")
        self.assertTrue(letter["_auto_irt"])
        fm = SAMPLE.replace("for_program:", "in_reply_to: 261220-explicit\nfor_program:", 1)
        letter, _, _ = board_send.build(fm)
        self.assertEqual(letter["in_reply_to"], "261220-explicit")
        self.assertNotIn("_auto_irt", letter)

    def test_auto_in_reply_to_is_dropped_when_server_says_reply_target_mismatch(self):
        p = self.write("r.md", SAMPLE + "\n회신 대상: [[261220-orig_letter]]\n\n본문\n")
        os.environ["BOARD_TOKEN"] = "tok-infra"
        sent = []

        def fake_post(self_, letter):
            sent.append(dict(letter))
            if letter.get("in_reply_to"):
                raise bc.ApiError(409, '{"error":"reply_target_mismatch"}')
            return {"id": letter["id"], "created_at": "x"}
        orig = bc.Client.post
        bc.Client.post = fake_post
        try:
            code, _, _ = call(board_send.main, [p, "--no-ring"])
        finally:
            bc.Client.post = orig
        self.assertEqual(code, 0)
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0]["in_reply_to"], "261220-orig_letter")
        self.assertNotIn("in_reply_to", sent[1])
        self.assertNotIn("_auto_irt", sent[0])

    def test_dry_run_does_not_touch_file(self):
        p = self.write("letter.md", SAMPLE)
        code, out, _ = call(board_send.main, [p, "--dry-run"])
        self.assertEqual(code, 0)
        self.assertIn('"from": "role:lead"', out)
        self.assertEqual(read(p), SAMPLE)

    def test_send_unreachable(self):
        p = self.write("letter.md", SAMPLE)
        os.environ["BOARD_TOKEN"] = "t"
        code, _, err = call(board_send.main, [p, "--server", f"http://127.0.0.1:{free_port()}"])
        self.assertEqual(code, 1)
        self.assertIn("폴백", err)

    def test_no_token(self):
        p = self.write("letter.md", SAMPLE)
        code, _, err = call(board_send.main, [p])
        self.assertEqual(code, 2)


# ── 편지함 ──────────────────────────────────────────────────────────────────
class InboxTest(Base):
    def test_list_show_ack(self):
        with FakeServer(TOK) as srv:
            os.environ["BOARD_URL"] = srv.url
            os.environ["BOARD_TOKEN"] = "tok-meta"
            srv.store.page_max = 2                        # 쪽 나눔(2통/쪽) 넘기기
            for i in range(3):
                srv.store.add(**{"from": OTHER, "to": [ME], "subject": f"편지{i}", "impact": "high" if i == 0 else "low"})
            srv.store.add(**{"from": OTHER, "to": ["all"], "subject": "방송"})
            srv.store.add(**{"from": OTHER, "to": ["role:x"], "subject": "남의 편지"})
            code, out, _ = call(board_inbox.main, [ME])
            self.assertEqual(code, 0)                     # 오늘 온 high 는 묵지 않았다
            self.assertIn("열린 핸드오프 4통", out)
            self.assertIn("[방송", out)
            self.assertIn("🟠", out)
            code, out, _ = call(board_inbox.main, [ME, "-l"])
            self.assertIn("↳ role:lead · 편지1", out)
            self.assertNotIn("남의 편지", out)
            code, out, _ = call(board_inbox.main, [ME, "--direct"])
            self.assertIn("열린 핸드오프 3통", out)      # 방송 제외
            self.assertIn("1통은 뺐다", out)
            lid = srv.store.letters[0]["id"]
            code, out, _ = call(board_inbox.main, [ME, "--show", lid])
            self.assertEqual(code, 0)
            self.assertIn("편지0", out)
            code, out, _ = call(board_inbox.main, [ME, "--ack", lid])
            self.assertEqual(code, 0)
            code, out, _ = call(board_inbox.main, [ME])
            self.assertEqual(code, 0)
            self.assertIn("열린 핸드오프 3통", out)
            code, out, _ = call(board_inbox.main, [ME, "--ack-all"])
            code, out, _ = call(board_inbox.main, [ME, "--json"])
            self.assertEqual(out.strip(), "[]")

    def test_unreachable_and_auth(self):
        os.environ["BOARD_TOKEN"] = "bad"
        code, _, _ = call(board_inbox.main, [ME, "--server", f"http://127.0.0.1:{free_port()}"])
        self.assertEqual(code, 3)
        with FakeServer(TOK) as srv:
            code, _, err = call(board_inbox.main, [ME, "--server", srv.url])
            self.assertEqual(code, 2)


# ── 감시 ────────────────────────────────────────────────────────────────────
class WatchTest(Base):
    def run_watch(self, argv, timeout=10):
        """감시를 스레드로 돌려 끝날 때까지 기다린다(안 끝나면 실패)."""
        box = {}

        def go():
            box["r"] = call(board_watch.main, argv)
        t = threading.Thread(target=go, daemon=True)
        t.start()
        return t, box, timeout

    def wait(self, handle):
        t, box, timeout = handle
        t.join(timeout)
        self.assertFalse(t.is_alive(), "감시가 끝나지 않았다")
        return box["r"]

    def test_once_empty(self):
        with FakeServer(TOK) as srv:
            os.environ["BOARD_TOKEN"] = "tok-meta"
            code, out, _ = call(board_watch.main, [ME, "--server", srv.url, "--once"])
            self.assertEqual(code, 0)
            self.assertIn("새 편지 없음", out)

    def test_wakes_on_new_letter_then_no_duplicate(self):
        with FakeServer(TOK) as srv:
            os.environ["BOARD_URL"] = srv.url
            os.environ["BOARD_TOKEN"] = "tok-meta"
            h = self.run_watch([ME, "--interval", "0.05"])
            time.sleep(0.3)
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "급한 편지", "impact": "high"})
            code, out, _ = self.wait(h)
            self.assertEqual(code, 0)
            self.assertIn("새 편지 1통", out)
            self.assertIn("급한 편지", out)
            self.assertIn("재장전", out)
            self.assertIn("board_watch.py role:coordinator --interval 0.05", out)
            st = bc.load_json(bc.state_path(ME), {})
            self.assertEqual(st["seen"], [srv.store.letters[0]["id"]])
            # 재장전(아직 ack 안 함) — 같은 편지로 다시 깨면 안 된다
            code, out, _ = call(board_watch.main, [ME, "--once"])
            self.assertIn("새 편지 없음", out)
            # 다음 편지에는 다시 깬다
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "둘째"})
            code, out, _ = call(board_watch.main, [ME, "--once"])
            self.assertIn("둘째", out)
            self.assertNotIn("급한 편지", out)

    def test_seen_guard_even_if_server_ignores_cursor(self):
        with FakeServer(TOK) as srv:
            os.environ["BOARD_URL"] = srv.url
            os.environ["BOARD_TOKEN"] = "tok-meta"
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "하나"})
            call(board_watch.main, [ME, "--once"])
            st = bc.load_json(bc.state_path(ME), {})
            st["cursor"] = None                            # 커서를 잃어도 id 로 막는다
            bc.save_json(bc.state_path(ME), st)
            code, out, _ = call(board_watch.main, [ME, "--once"])
            self.assertIn("새 편지 없음", out)

    def test_first_run_recovers_pending(self):
        with FakeServer(TOK) as srv:
            os.environ["BOARD_URL"] = srv.url
            os.environ["BOARD_TOKEN"] = "tok-meta"
            for i in range(3):
                srv.store.add(**{"from": OTHER, "to": [ME], "subject": f"밀린{i}"})
            code, out, _ = call(board_watch.main, [ME, "--interval", "0.05"])
            self.assertEqual(code, 0)
            self.assertIn("새 편지 3통", out)

    def test_baseline_ignores_existing(self):
        with FakeServer(TOK) as srv:
            os.environ["BOARD_URL"] = srv.url
            os.environ["BOARD_TOKEN"] = "tok-meta"
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "옛편지"})
            code, out, _ = call(board_watch.main, [ME, "--baseline", "--once"])
            self.assertIn("새 편지 없음", out)
            srv.store.add(**{"from": OTHER, "to": ["all"], "subject": "새방송"})
            code, out, _ = call(board_watch.main, [ME, "--once", "--wake", "all"])
            self.assertIn("새방송", out)
            self.assertNotIn("옛편지", out)

    def test_own_broadcast_does_not_wake(self):
        with FakeServer(TOK) as srv:
            os.environ["BOARD_URL"] = srv.url
            os.environ["BOARD_TOKEN"] = "tok-meta"
            srv.store.add(**{"from": ME, "to": ["all"], "subject": "내 방송"})
            code, out, _ = call(board_watch.main, [ME, "--once"])
            self.assertIn("새 편지 없음", out)

    def test_auth_rejected(self):
        with FakeServer(TOK) as srv:
            os.environ["BOARD_TOKEN"] = "tok-infra"     # 남의 게시판 토큰
            code, _, err = call(board_watch.main, [ME, "--server", srv.url, "--once"])
            self.assertEqual(code, 2)
            self.assertIn("인증 거절", err)

    def test_no_token(self):
        code, _, err = call(board_watch.main, [ME, "--once"])
        self.assertEqual(code, 2)

    def test_transient_500_does_not_wake(self):
        with FakeServer(TOK) as srv:
            os.environ["BOARD_URL"] = srv.url
            os.environ["BOARD_TOKEN"] = "tok-meta"
            srv.store.fail_next = 2
            h = self.run_watch([ME, "--interval", "0.05", "--fail-limit", "5"])
            time.sleep(0.4)
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "복구 뒤 편지"})
            code, out, err = self.wait(h)
            self.assertIn("복구 뒤 편지", out)
            self.assertIn("서버 불통 1/5", err)

    def fake_inbox_py(self):
        """현행 inbox.py 흉내 — 폴더의 .md 파일명을 inbox.py 출력 모양으로 찍는다."""
        box = os.path.join(self.tmp, "vault")
        os.makedirs(box, exist_ok=True)
        script = self.write("tools/inbox.py", textwrap.dedent(f"""\
            import os, sys
            box = {box!r}
            for n in sorted(os.listdir(box)):
                print(f"    0일  high   [to              ] {{n}}")
            """))
        return box, script

    def test_fallback_to_vault_when_server_down(self):
        box, script = self.fake_inbox_py()
        open(os.path.join(box, "261105_old.md"), "w").close()        # 이미 있던 편지 — 헛깨움 없어야
        os.environ["BOARD_TOKEN"] = "tok-meta"
        os.environ["BOARD_INBOX_PY"] = script
        h = self.run_watch([ME, "--server", f"http://127.0.0.1:{free_port()}", "--interval", "0.05",
                            "--fail-limit", "2", "--fallback-interval", "0.1", "--timeout", "1"])
        time.sleep(0.8)
        open(os.path.join(box, "261105_new.md"), "w").close()
        code, out, err = self.wait(h)
        self.assertEqual(code, 0)
        self.assertIn("폴백", err)
        self.assertIn("볼트 폴백", out)
        self.assertIn("261105_new.md", out)
        self.assertNotIn("261105_old.md", out)
        self.assertIn("재장전", out)

    def test_fallback_returns_to_board_when_server_recovers(self):
        box, script = self.fake_inbox_py()
        port = free_port()
        os.environ["BOARD_TOKEN"] = "tok-meta"
        h = self.run_watch([ME, "--server", f"http://127.0.0.1:{port}", "--interval", "0.05",
                            "--fail-limit", "1", "--fallback-interval", "0.1", "--timeout", "1",
                            "--inbox-py", script])
        time.sleep(0.5)
        with FakeServer(TOK, port=port) as srv:
            time.sleep(0.4)
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "복구 편지"})
            code, out, err = self.wait(h)
        self.assertIn("서버 복구", err)
        self.assertIn("복구 편지", out)
        self.assertNotIn("볼트 폴백", out)

    def test_server_down_once_without_fallback(self):
        os.environ["BOARD_TOKEN"] = "tok-meta"
        code, out, _ = call(board_watch.main, [ME, "--server", f"http://127.0.0.1:{free_port()}",
                                               "--once", "--timeout", "1"])
        self.assertEqual(code, 0)
        self.assertIn("서버 불통", out)


# ── 실제 프로세스 (Claude Code 백그라운드 명령과 같은 방식) ─────────────────────
class ProcessTest(Base):
    def test_subprocess_exits_on_letter(self):
        import subprocess
        with FakeServer(TOK) as srv:
            env = dict(os.environ, BOARD_URL=srv.url, BOARD_TOKEN="tok-meta", PYTHONIOENCODING="")
            env.pop("PYTHONIOENCODING")
            p = subprocess.Popen([sys.executable, os.path.join(os.path.dirname(HERE), "board_watch.py"),
                                  ME, "--interval", "0.1"], env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            time.sleep(0.8)
            self.assertIsNone(p.poll(), "편지 없이 끝나면 안 된다")
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "깨워라"})
            out, err = p.communicate(timeout=10)
            self.assertEqual(p.returncode, 0, err)
            self.assertIn("깨워라", out.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
