# -*- coding: utf-8 -*-
"""계약 시험 — 실제 서버 × 클라이언트(board_send·board_inbox·board_watch) × API.md v1.

실행:  python3 -m unittest discover -s tests/contract -t . -v
폰 웹은 test_web.py (Playwright 가 있을 때).
"""
import json
import pathlib
import re
import tempfile
import time
import unittest
import urllib.parse

from client import board_common  # noqa: E402
from tests.contract.harness import TOKENS, LiveServer, run_client, spawn_client, tok

ADMIN = TOKENS["admin"]


def letter(**kw):
    d = {"from": "role:lead", "to": ["role:coordinator"], "subject": "시험", "body_md": "# 시험\n\n본문",
         "impact": "medium", "for_program": "teams"}
    d.update(kw)
    return d


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = LiveServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="bm-home-")
        self.home = pathlib.Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def client(self, script, *args, token=None, **kw):
        return run_client(script, *args, server=self.srv.url, token=token, home=self.home, **kw)

    def write_letter(self, name, fm, body="# 제목\n\n본문\n"):
        p = self.home / name
        lines = ["---"] + ["%s: %s" % kv for kv in fm.items()] + ["---", "", body]
        p.write_text("\n".join(lines), encoding="utf-8")
        return p

    def unread(self, addr, token=None):
        st, r = self.srv.call("GET", "/v0/boards/%s/letters?state=unread&limit=500"
                              % addr.replace(":", "__"), token=token or ADMIN)
        self.assertEqual(st, 200, r)
        return r["letters"]


# ── 1. 편지 목록 응답 {letters, next_cursor} ────────────────────────────────
class ListShape(Base):
    def test_shape_and_cursor(self):
        ids = []
        for i in range(5):
            st, r = self.srv.post(letter(subject="목록 %d" % i, to=["proj:client-tools"]),
                                  token=tok("role:lead"))
            self.assertEqual(st, 201, r)
            ids.append(r["id"])
        st, r = self.srv.call("GET", "/v0/boards/proj__client-tools/letters?limit=2",
                              token=tok("proj:client-tools"))
        self.assertEqual(st, 200)
        self.assertIsInstance(r["letters"], list)
        self.assertIsInstance(r["next_cursor"], str)          # 커서는 문자열
        self.assertTrue(r["has_more"])
        self.assertEqual([l["id"] for l in r["letters"]], ids[:2])   # 오래된 순
        for k in ("id", "from", "to", "cc", "subject", "body_md", "impact", "for_program",
                  "created_at", "why", "acked_at", "acks"):
            self.assertIn(k, r["letters"][0])
        self.assertIsInstance(r["letters"][0]["to"], list)
        # 커서를 이어 받으면 나머지 — 겹침·빠짐 없음
        got, cur = [l["id"] for l in r["letters"]], r["next_cursor"]
        while True:
            st, r = self.srv.call("GET", "/v0/boards/proj__client-tools/letters?limit=2&since=" + cur,
                                  token=tok("proj:client-tools"))
            got += [l["id"] for l in r["letters"]]
            if not r["letters"]:
                self.assertEqual(r["next_cursor"], cur)        # 빈 쪽이면 since 그대로
                break
            cur = r["next_cursor"]
        self.assertEqual(got, ids)

    def test_client_reads_all_pages(self):
        for i in range(3):
            self.srv.post(letter(subject="쪽 %d" % i, to=["role:coordinator"], impact="low"))
        p = self.client("board_inbox", "role:coordinator", "--json", token=tok("role:coordinator"))
        self.assertEqual(p.returncode, 0, p.stderr)
        subjects = [l["subject"] for l in json.loads(p.stdout)]
        for i in range(3):
            self.assertIn("쪽 %d" % i, subjects)


# ── 2. 같은 id 재전송 → 200 + duplicate ────────────────────────────────────
class Idempotent(Base):
    def test_raw_duplicate(self):
        lid = "261105-120000_role__lead_000001"
        st1, r1 = self.srv.post(letter(id=lid), token=tok("role:lead"))
        st2, r2 = self.srv.post(letter(id=lid, body_md="다른 본문"), token=tok("role:lead"))
        self.assertEqual((st1, r1["duplicate"]), (201, False))
        self.assertEqual((st2, r2["duplicate"]), (200, True))
        self.assertEqual(r1["created_at"], r2["created_at"])
        st, l = self.srv.call("GET", "/v0/letters/" + lid, token=ADMIN)
        self.assertEqual(l["body_md"], "# 시험\n\n본문")         # 처음 것이 정본
        st, r = self.srv.post(letter(id=lid, **{"from": "role:coordinator"}), token=tok("role:coordinator"))
        self.assertEqual((st, r["error"]), (409, "id_conflict"))

    def test_board_send_twice(self):
        p = self.write_letter("편지.md", {"type": "handoff", "from": "role:lead",
                                          "to": "role:coordinator", "impact": "high", "status": "open"})
        r1 = self.client("board_send", str(p), token=tok("role:lead"))
        self.assertEqual(r1.returncode, 0, r1.stderr)
        m = re.search(r"(?m)^id: (\S+)$", p.read_text(encoding="utf-8"))
        self.assertTrue(m, "보내기 전에 id 를 파일에 적어야 한다")
        lid = m.group(1)
        self.assertEqual(lid, board_common.derive_id("편지.md"))   # id 없음 → 파일 이름(가져오기와 같음)
        r2 = self.client("board_send", str(p), token=tok("role:lead"))
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn("중복 무시", r2.stdout)
        st, l = self.srv.call("GET", "/v0/letters/" + lid, token=ADMIN)
        self.assertEqual(st, 200)
        self.assertEqual(l["subject"], "제목")
        n = sum(1 for x in self.unread("role:coordinator") if x["id"] == lid)
        self.assertEqual(n, 1)


# ── 3. 게시판 목록 GET /v0/boards ──────────────────────────────────────────
class Boards(Base):
    def test_boards(self):
        st, r = self.srv.call("GET", "/v0/boards", token=ADMIN)
        self.assertEqual(st, 200)
        addrs = {b["address"]: b["url"] for b in r["boards"]}
        for a in TOKENS["boards"]:
            self.assertEqual(addrs.get(a), a.replace(":", "__"))
        st, r = self.srv.call("GET", "/v0/boards", token=tok("role:coordinator"))
        self.assertEqual([(b["address"], b["url"]) for b in r["boards"]], [("role:coordinator", "role__coordinator")])
        for k in ("unread", "letters", "open", "last_activity"):                # API v1 #14
            self.assertIn(k, r["boards"][0])
        st, r = self.srv.call("GET", "/v0/boards")
        self.assertEqual(st, 401)

    def test_board_url_forms(self):
        self.srv.post(letter(subject="주소꼴"))
        for path in ("role__coordinator", "role%3Ameta"):
            st, r = self.srv.call("GET", "/v0/boards/%s/letters" % path, token=tok("role:coordinator"))
            self.assertEqual(st, 200, path)
            self.assertEqual(r["board"], "role:coordinator")


# ── 4. 편지 id 안 콜론 ──────────────────────────────────────────────────────
class IdColon(Base):
    def test_server_generated_id_has_no_colon(self):
        st, r = self.srv.post(letter(), token=tok("role:lead"))
        self.assertRegex(r["id"], r"^\d{6}-\d{6}_role__lead_\d{6}$")

    def test_client_generated_id_has_no_colon(self):
        p = self.write_letter("새편지.md", {"from": "role:lead", "to": "role:coordinator"})
        r = self.client("board_send", str(p), token=tok("role:lead"))
        self.assertEqual(r.returncode, 0, r.stderr)
        lid = re.search(r"(?m)^id: (\S+)$", p.read_text(encoding="utf-8")).group(1)
        self.assertNotIn(":", lid)

    def test_legacy_colon_id_accepted_unchanged_and_idempotent(self):
        """옛 클라이언트가 `role:x` 꼴 id 를 이미 올렸을 수 있다 — 그 id 를 바꿔 다시 올리면 두 통이 된다.
        그래서 서버는 `:` id 를 받고, 클라이언트는 기존 id 를 **그대로** 보낸다."""
        old = "261105-120000_role:lead_000003"
        st, r = self.srv.post(letter(id=old), token=tok("role:lead"))     # 옛 클라이언트가 올림
        self.assertEqual((st, r["id"]), (201, old))
        p = self.write_letter("옛편지.md", {"from": "role:lead", "to": "role:coordinator", "id": old})
        r = self.client("board_send", str(p), token=tok("role:lead"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("중복", r.stdout)
        self.assertIn("id: " + old, p.read_text(encoding="utf-8"))           # 파일 id 그대로
        self.assertEqual(sum(1 for x in self.unread("role:coordinator") if x["id"] in (old, old.replace(":", "__"))), 1)
        # URL 왕복: %3A 로 읽기·ack, export 파일명은 Windows 안전(`__`), frontmatter id 는 원래 값
        st, l = self.srv.call("GET", "/v0/letters/" + urllib.parse.quote(old, safe=""), token=tok("role:coordinator"))
        self.assertEqual((st, l["id"]), (200, old))
        p = self.client("board_inbox", "role:coordinator", "--ack", old, token=tok("role:coordinator"))
        self.assertEqual(p.returncode, 0, p.stderr)
        st, r = self.srv.call("GET", "/v0/export?limit=500", token=ADMIN)
        item = [x for x in r["letters"] if x["id"] == old][0]
        self.assertEqual(item["filename"], old.replace(":", "__") + ".md")
        self.assertIn("\nid: %s\n" % old, item["markdown"])

    def test_client_ids_roundtrip_in_url(self):
        st, r = self.srv.post(letter(), token=tok("role:lead"))
        lid = r["id"]
        st, l = self.srv.call("GET", "/v0/letters/" + urllib.parse.quote(lid), token=tok("role:coordinator"))
        self.assertEqual((st, l["id"]), (200, lid))
        p = self.client("board_inbox", "role:coordinator", "--show", lid, "--ack", lid, token=tok("role:coordinator"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn(lid, [x["id"] for x in self.unread("role:coordinator", tok("role:coordinator"))])


# ── 5. 토큰 오류 ─────────────────────────────────────────────────────────
class TokenErrors(Base):
    def test_raw(self):
        self.assertEqual(self.srv.call("GET", "/v0/boards/role__coordinator/letters")[0], 401)
        st, r = self.srv.call("GET", "/v0/boards/role__coordinator/letters", token="wrong-token")
        self.assertEqual((st, r["error"]), (401, "unauthorized"))
        st, r = self.srv.call("GET", "/v0/boards/role__coordinator/letters", token=tok("role:lead"))
        self.assertEqual((st, r["error"]), (403, "forbidden"))
        st, r = self.srv.post(letter(**{"from": "role:coordinator"}), token=tok("role:lead"))
        self.assertEqual(st, 403)
        self.assertEqual(self.srv.call("GET", "/v0/health")[0], 200)   # health 만 토큰 없이

    def test_watch_exits_2(self):
        for t, word in (("틀린토큰", "401"), (tok("role:lead"), "403")):
            p = self.client("board_watch", "role:coordinator", "--interval", "0.2", token=t, timeout=20)
            self.assertEqual(p.returncode, 2, p.stderr)
            self.assertIn(word, p.stderr)

    def test_inbox_and_send_exit_2(self):
        p = self.client("board_inbox", "role:coordinator", token="틀린토큰")
        self.assertEqual(p.returncode, 2)
        f = self.write_letter("x.md", {"from": "role:coordinator", "to": "role:lead"})
        p = self.client("board_send", str(f), token=tok("role:lead"))
        self.assertEqual(p.returncode, 2)
        self.assertIn("403", p.stderr)

    def test_no_token(self):
        p = self.client("board_watch", "role:coordinator", "--once")
        self.assertEqual(p.returncode, 2)

    def test_server_down_is_not_token_error(self):
        p = run_client("board_inbox", "role:coordinator", server="http://127.0.0.1:9", token="x",
                       home=self.home)
        self.assertEqual(p.returncode, 3)                     # 불통 = 3 (폴백), 토큰 오류 아님


# ── 6. 장기 폴링 ──────────────────────────────────────────────────────────
class LongPoll(Base):
    def test_wait_returns_on_new_letter(self):
        st, r = self.srv.call("GET", "/v0/boards/proj__client-tools/letters", token=tok("proj:client-tools"))
        cur = r["next_cursor"]
        import threading
        threading.Timer(1.0, lambda: self.srv.post(letter(subject="깨워", to=["proj:client-tools"]))).start()
        t0 = time.monotonic()
        st, r = self.srv.call("GET", "/v0/boards/proj__client-tools/letters?wait=10&since=" + cur,
                              token=tok("proj:client-tools"))
        dt = time.monotonic() - t0
        self.assertEqual(st, 200)
        self.assertEqual([l["subject"] for l in r["letters"]], ["깨워"])
        self.assertGreater(dt, 0.8)
        self.assertLess(dt, 5)

    def test_wait_ignores_other_boards_then_times_out(self):
        st, r = self.srv.call("GET", "/v0/boards/proj__client-tools/letters", token=tok("proj:client-tools"))
        cur = r["next_cursor"]
        import threading
        threading.Timer(0.5, lambda: self.srv.post(letter(to=["role:coordinator"]))).start()   # 남의 편지
        t0 = time.monotonic()
        st, r = self.srv.call("GET", "/v0/boards/proj__client-tools/letters?wait=2&since=" + cur,
                              token=tok("proj:client-tools"))
        self.assertEqual(r["letters"], [])
        self.assertEqual(r["next_cursor"], cur)
        self.assertGreater(time.monotonic() - t0, 1.8)

    def test_watch_wakes_fast_with_long_poll(self):
        """간격 60초라도 장기 폴링이면 몇 초 안에 깬다 = 장기 폴링이 실제로 쓰인다."""
        w = spawn_client("board_watch", "proj:client-tools", "--baseline", "--interval", "60",
                         "--wait", "20", server=self.srv.url, token=tok("proj:client-tools"),
                         home=self.home)
        try:
            time.sleep(1.5)                                     # 기준 잡고 장기 폴링에 들어갈 시간
            t0 = time.monotonic()
            st, r = self.srv.post(letter(subject="장기 폴링 깨움", to=["proj:client-tools"], impact="high"))
            out, err = w.communicate(timeout=15)
            dt = time.monotonic() - t0
        finally:
            if w.poll() is None:
                w.kill()
        self.assertEqual(w.returncode, 0, err)
        self.assertIn("장기 폴링 깨움", out)
        self.assertIn(r["id"], out)
        self.assertLess(dt, 5)


# ── 7. 깨움·재장전·ack 흐름 ─────────────────────────────────────────────────
class WatchFlow(Base):
    def test_wake_rearm_no_duplicate_then_ack(self):
        st, r = self.srv.post(letter(subject="흐름", to=["role:lead"], **{"from": "role:coordinator"}),
                              token=tok("role:coordinator"))
        lid = r["id"]
        p = self.client("board_watch", "role:lead", "--interval", "0.2", "--wait", "1",
                        token=tok("role:lead"), timeout=20)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(lid, p.stdout)                           # 첫 실행: 남은 안 읽은 편지 회수
        self.assertIn("재장전", p.stdout)
        p = self.client("board_watch", "role:lead", "--once", token=tok("role:lead"))
        self.assertIn("새 편지 없음", p.stdout)                 # 재장전해도 같은 편지로 안 깬다
        p = self.client("board_inbox", "role:lead", "--json", token=tok("role:lead"))
        self.assertIn(lid, [l["id"] for l in json.loads(p.stdout)])   # ack 전이라 열려 있다
        p = self.client("board_inbox", "role:lead", "--ack-all", token=tok("role:lead"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.unread("role:lead", tok("role:lead")), [])
        st, l = self.srv.call("GET", "/v0/letters/" + lid, token=ADMIN)
        self.assertEqual([a["board"] for a in l["acks"]], ["role:lead"])

    def test_own_broadcast_does_not_wake(self):
        self.srv.post(letter(to=["all"], subject="방송", **{"from": "role:coordinator"}), token=tok("role:coordinator"))
        p = self.client("board_watch", "role:coordinator", "--once", token=tok("role:coordinator"))
        self.assertNotIn("방송", p.stdout)
        st, r = self.srv.call("GET", "/v0/boards/proj__client-tools/letters?state=unread",
                              token=tok("proj:client-tools"))
        self.assertIn("방송", [l["subject"] for l in r["letters"]])
        self.assertEqual([l["why"] for l in r["letters"] if l["subject"] == "방송"], [["all"]])

    def test_export_same_id(self):
        p = self.write_letter("사본.md", {"type": "handoff", "from": "role:coordinator", "to": "role:lead",
                                          "status": "open", "impact": "low"})
        r = self.client("board_send", str(p), token=tok("role:coordinator"))   # meta 기본 전송
        self.assertEqual(r.returncode, 0, r.stderr)
        lid = re.search(r"(?m)^id: (\S+)$", p.read_text(encoding="utf-8")).group(1)
        st, md = None, None
        st, r = self.srv.call("GET", "/v0/export?limit=500", token=ADMIN)
        item = [x for x in r["letters"] if x["id"] == lid][0]
        self.assertEqual(item["filename"], lid + ".md")
        self.assertIn("\nid: %s\n" % lid, item["markdown"])
        self.assertIn("type: handoff", item["markdown"])


if __name__ == "__main__":
    unittest.main()


# ── 8. 자체 검토 1라운드에서 고친 계약 (통합 F) ────────────────────────────────
class ReviewFixes(Base):
    def test_has_more_exact_on_full_last_page(self):
        st, r = self.srv.call("GET", "/v0/boards/proj__client-tools/letters", token=tok("proj:client-tools"))
        cur = r["next_cursor"]
        self.srv.post(letter(to=["proj:client-tools"], subject="딱 한 통"))
        st, r = self.srv.call("GET", "/v0/boards/proj__client-tools/letters?limit=1&since=" + cur,
                              token=tok("proj:client-tools"))
        self.assertEqual((len(r["letters"]), r["has_more"]), (1, False))   # 마지막 쪽이 꽉 차도 false
        st, r = self.srv.call("GET", "/v0/letters?limit=1&since=0", token=ADMIN)
        self.assertTrue(r["has_more"])

    def test_wait_accepts_fraction(self):
        t0 = time.monotonic()
        st, r = self.srv.call("GET", "/v0/boards/role__coordinator/letters?since=%s&wait=0.5"
                              % self.srv.call("GET", "/v0/health")[1]["cursor"], token=tok("role:coordinator"))
        self.assertEqual(st, 200)
        self.assertGreater(time.monotonic() - t0, 0.4)

    def test_cursor_ahead_is_409_and_watch_recovers(self):
        cur = int(self.srv.call("GET", "/v0/health")[1]["cursor"])
        st, r = self.srv.call("GET", "/v0/boards/role__coordinator/letters?since=%d" % (cur + 1000), token=tok("role:coordinator"))
        self.assertEqual((st, r["error"], r["cursor"]), (409, "cursor_ahead", str(cur)))
        # 감시의 상태 파일 커서가 서버보다 앞(새 DB·복원 뒤) → 처음부터 받아 깬다(조용히 놓치지 않음)
        st, l = self.srv.post(letter(subject="DB 바뀐 뒤 편지", to=["role:coordinator"]))
        sp = self.home / "state" / "role__coordinator.json"
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(json.dumps({"addr": "role:coordinator", "cursor": str(cur + 1000), "seen": []}), encoding="utf-8")
        p = self.client("board_watch", "role:coordinator", "--interval", "0.2", "--wait", "1", token=tok("role:coordinator"),
                        timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(l["id"], p.stdout)

    def test_boards_reader_unread_counts(self):
        self.srv.post(letter(to=["role:lead"], subject="세는 편지"))
        st, r = self.srv.call("GET", "/v0/boards?reader=user", token=ADMIN)
        b = {x["address"]: x for x in r["boards"]}
        st, ls = self.srv.call("GET", "/v0/boards/role__lead/letters?state=unread&reader=user&limit=500",
                               token=ADMIN)
        self.assertEqual(b["role:lead"]["unread"], len(ls["letters"]))
        st, r = self.srv.call("GET", "/v0/boards?reader=user&user=1", token=ADMIN)
        self.assertIn("user", [x["address"] for x in r["boards"]])     # 폰 자기 게시판도 함께

    def test_user_not_matched_by_stem(self):
        st, r = self.srv.post({"from": "role:coordinator", "to": ["user"], "subject": "폰 앞", "body_md": "x"},
                              token=tok("role:coordinator"))
        st, ls = self.srv.call("GET", "/v0/boards/user/letters", token=ADMIN)
        self.assertIn(r["id"], [x["id"] for x in ls["letters"]])
        st, ls = self.srv.call("GET", "/v0/boards/role__user/letters", token=ADMIN)
        self.assertNotIn(r["id"], [x["id"] for x in ls["letters"]])   # role:user 게시판엔 안 뜬다

    def test_restore_refused_while_server_runs(self):
        import subprocess, sys
        from tests.contract.harness import ROOT
        d = self.home / "bk"
        r = subprocess.run([sys.executable, "-m", "server.backup", "backup", "--db", str(self.srv.db), "--dir", str(d)],
                           cwd=str(ROOT), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        f = sorted(d.glob("*.sqlite3"))
        self.assertEqual(len(f), 1)
        self.assertEqual(sorted(x.name for x in d.iterdir()), [f[0].name])     # -wal/-shm 찌꺼기 없음
        r = subprocess.run([sys.executable, "-m", "server.backup", "restore", "--db", str(self.srv.db), str(f[0])],
                           cwd=str(ROOT), capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)                                   # 서버가 떠 있으면 거절
        self.assertIn("서버를 멈추고", r.stdout + r.stderr)


# ── 9. 자체 검토 2라운드에서 고친 계약 (통합 F) ────────────────────────────────
class Round2Fixes(Base):
    def test_reader_own_letters_not_unread(self):
        st, r = self.srv.post({"from": "user", "to": ["role:lead"], "subject": "폰 답장", "body_md": "x"})
        st, b = self.srv.call("GET", "/v0/boards?reader=user", token=ADMIN)
        before = {x["address"]: x["unread"] for x in b["boards"]}["role:lead"]
        st, ls = self.srv.call("GET", "/v0/boards/role__lead/letters?state=unread&reader=user&limit=500",
                               token=ADMIN)
        self.assertNotIn(r["id"], [x["id"] for x in ls["letters"]])
        self.assertEqual(before, len(ls["letters"]))
        st, ls = self.srv.call("GET", "/v0/boards/role__lead/letters?state=unread&limit=500",
                               token=tok("role:lead"))
        self.assertIn(r["id"], [x["id"] for x in ls["letters"]])          # 세션 자신에게는 안 읽음

    def test_stem_recipient_not_a_board(self):
        self.srv.post(letter(to=["team-infra"], subject="접두어 없이"))
        st, b = self.srv.call("GET", "/v0/boards", token=ADMIN)
        self.assertNotIn("team-infra", [x["address"] for x in b["boards"]])

    def test_cursor_ahead_on_all_and_export(self):
        cur = int(self.srv.call("GET", "/v0/health")[1]["cursor"])
        for path in ("/v0/letters", "/v0/export"):
            st, r = self.srv.call("GET", "%s?since=%d" % (path, cur + 99), token=ADMIN)
            self.assertEqual((st, r.get("error")), (409, "cursor_ahead"), path)

    def test_check_does_not_consume_backlog(self):
        st, l = self.srv.post(letter(to=["proj:client-tools"], subject="확인용"))
        p = self.client("board_watch", "proj:client-tools", "--check", token=tok("proj:client-tools"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("--check", p.stdout)
        p = self.client("board_watch", "proj:client-tools", "--interval", "0.2", "--wait", "1",
                        token=tok("proj:client-tools"), timeout=30)
        self.assertIn(l["id"], p.stdout)                                  # 진짜 감시가 그 편지로 깬다

    def test_send_missing_file_is_code_2(self):
        p = self.client("board_send", str(self.home / "없는.md"), token=tok("role:coordinator"))
        self.assertEqual(p.returncode, 2, p.stderr)
