import datetime
import threading
import time
import unittest

from server.tests.helpers import LiveServer


def letter(frm, to, cc=(), **kw):
    d = {"from": frm, "to": list(to), "cc": list(cc), "subject": kw.pop("subject", "제목"),
         "body_md": kw.pop("body_md", "본문"), "impact": kw.pop("impact", "low"),
         "for_program": kw.pop("for_program", "")}
    d.update(kw)
    return d


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.s = LiveServer()
        st = self.s.store
        self.admin = st.issue_token(admin=True, label="phone")["token"]
        self.meta = st.issue_token("role:coordinator")["token"]
        self.infra = st.issue_token("role:lead")["token"]
        self.console = st.issue_token("proj:p29")["token"]
        self.other = st.issue_token("proj:other")["token"]

    def tearDown(self):
        self.s.close()

    def post(self, token, body):
        return self.s.req("POST", "/v0/letters", token, body)

    def inbox(self, token, board, q=""):
        return self.s.req("GET", "/v0/boards/%s/letters%s" % (board.replace(":", "__"), q), token)

    # --- 기본 ---------------------------------------------------------------
    def test_health_without_auth(self):
        st, b = self.s.req("GET", "/v0/health")
        self.assertEqual(st, 200)
        self.assertTrue(b["ok"])
        self.assertEqual(b["api"], "v0")

    def test_auth_required(self):
        self.assertEqual(self.post(None, letter("role:coordinator", ["all"]))[0], 401)
        self.assertEqual(self.post("bmt_wrong", letter("role:coordinator", ["all"]))[0], 401)
        self.assertEqual(self.inbox(None, "role:coordinator")[0], 401)
        self.assertEqual(self.s.req("GET", "/v0/export")[0], 401)

    def test_post_and_id_format(self):
        st, b = self.post(self.meta, letter("role:coordinator", ["role:lead"]))
        self.assertEqual(st, 201)
        self.assertRegex(b["id"], r"^\d{6}-\d{6}_role__coordinator_\d{6}$")
        created = datetime.datetime.fromisoformat(b["created_at"])
        self.assertEqual(created.utcoffset(), datetime.timedelta(hours=9))
        self.assertEqual(b["masked_count"], 0)
        self.assertFalse(b["duplicate"])

    def test_from_defaults_to_token_board(self):
        d = letter("role:coordinator", ["role:lead"])
        del d["from"]
        st, b = self.post(self.meta, d)
        self.assertEqual(st, 201)
        self.assertEqual(self.s.req("GET", "/v0/letters/" + b["id"], self.meta)[1]["from"],
                         "role:coordinator")

    # --- 권한 분리 -----------------------------------------------------------
    def test_board_token_cannot_impersonate(self):
        st, b = self.post(self.infra, letter("role:coordinator", ["role:lead"]))
        self.assertEqual(st, 403)
        self.assertEqual(b["error"], "forbidden")

    def test_board_token_cannot_read_other_board(self):
        self.assertEqual(self.inbox(self.infra, "role:coordinator")[0], 403)
        self.assertEqual(self.inbox(self.admin, "role:coordinator")[0], 200)

    def test_letter_read_permissions(self):
        _, b = self.post(self.meta, letter("role:coordinator", ["role:lead"]))
        path = "/v0/letters/" + b["id"]
        self.assertEqual(self.s.req("GET", path, self.meta)[0], 200)      # 발신
        self.assertEqual(self.s.req("GET", path, self.infra)[0], 200)     # 수신
        self.assertEqual(self.s.req("GET", path, self.admin)[0], 200)     # 관리자
        self.assertEqual(self.s.req("GET", path, self.other)[0], 403)     # 남
        self.assertEqual(self.s.req("GET", "/v0/letters/nope", self.admin)[0], 404)

    def test_export_admin_only(self):
        self.assertEqual(self.s.req("GET", "/v0/export", self.meta)[0], 403)
        self.assertEqual(self.s.req("GET", "/v0/letters", self.meta)[0], 403)

    def test_revoked_token(self):
        t = self.s.store.issue_token("proj:tmp")
        self.assertEqual(self.inbox(t["token"], "proj:tmp")[0], 200)
        self.s.store.revoke_token(t["id"])
        self.assertEqual(self.inbox(t["token"], "proj:tmp")[0], 401)

    # --- 멱등 ---------------------------------------------------------------
    def test_same_id_is_idempotent(self):
        d = letter("role:coordinator", ["role:lead"], id="261105-120000_role__coordinator_123456")
        st1, b1 = self.post(self.meta, d)
        st2, b2 = self.post(self.meta, dict(d, body_md="바뀐 본문"))
        self.assertEqual((st1, st2), (201, 200))
        self.assertTrue(b2["duplicate"])
        self.assertEqual(b1["created_at"], b2["created_at"])
        _, ib = self.inbox(self.infra, "role:lead")
        self.assertEqual(len(ib["letters"]), 1)
        self.assertEqual(ib["letters"][0]["body_md"], "본문")

    def test_same_id_other_sender_conflicts(self):
        d = letter("role:coordinator", ["role:lead"], id="x-1")
        self.post(self.meta, d)
        st, b = self.post(self.infra, dict(d, **{"from": "role:lead"}))
        self.assertEqual(st, 409)

    def test_concurrent_same_id(self):
        d = letter("role:coordinator", ["role:lead"], id="race-1")
        results = []

        def go():
            results.append(self.post(self.meta, d)[0])
        ths = [threading.Thread(target=go) for _ in range(8)]
        [t.start() for t in ths]
        [t.join() for t in ths]
        self.assertEqual(sorted(results), [200] * 7 + [201])
        self.assertEqual(len(self.inbox(self.infra, "role:lead")[1]["letters"]), 1)

    def test_bad_id_rejected(self):
        self.assertEqual(self.post(self.meta, letter("role:coordinator", ["all"], id="a/b"))[0], 400)
        self.assertEqual(self.post(self.meta, letter("role:coordinator", ["all"], id="a b"))[0], 400)

    def test_client_style_id_with_colon(self):
        """세션 B 클라이언트는 `<from>` 을 `role:coordinator` 그대로 쓴다 — 받아 준다."""
        lid = "261105-123321_role:coordinator_714346"
        st, b = self.post(self.meta, letter("role:coordinator", ["role:lead"], id=lid))
        self.assertEqual((st, b["id"]), (201, lid))
        self.assertEqual(self.s.req("GET", "/v0/letters/" + lid, self.infra)[0], 200)
        self.assertEqual(self.s.req("GET", "/v0/letters/261105-123321_role%3Ameta_714346",
                                    self.infra)[0], 200)
        self.assertEqual(self.s.req("POST", "/v0/letters/%s/ack" % lid, self.infra)[0], 200)
        _, ex = self.s.req("GET", "/v0/export", self.admin)
        self.assertEqual(ex["letters"][0]["filename"], "261105-123321_role__coordinator_714346.md")

    # --- 수신 갈래 -----------------------------------------------------------
    def test_to_cc_all(self):
        _, a = self.post(self.meta, letter("role:coordinator", ["role:lead"], ["proj:p29"]))
        _, b = self.post(self.meta, letter("role:coordinator", ["all"], subject="방송"))
        _, c = self.post(self.meta, letter("role:coordinator", ["proj:other"]))
        _, ib = self.inbox(self.infra, "role:lead")
        self.assertEqual([x["id"] for x in ib["letters"]], [a["id"], b["id"]])
        self.assertEqual([x["why"] for x in ib["letters"]], [["to"], ["all"]])
        _, cb = self.inbox(self.console, "proj:p29")
        self.assertEqual([x["id"] for x in cb["letters"]], [a["id"], b["id"]])
        self.assertEqual(cb["letters"][0]["why"], ["cc"])
        _, ob = self.inbox(self.other, "proj:other")
        self.assertEqual([x["id"] for x in ob["letters"]], [b["id"], c["id"]])
        # 자기가 보낸 방송은 자기 게시판에 안 뜬다
        _, mb = self.inbox(self.meta, "role:coordinator")
        self.assertEqual(mb["letters"], [])

    def test_stem_recipient_matches(self):
        """현행 볼트처럼 `to: team-infra` 로 써도 role:lead 가 받는다."""
        _, a = self.post(self.meta, letter("role:coordinator", ["team-infra"]))
        _, ib = self.inbox(self.infra, "role:lead")
        self.assertEqual([x["id"] for x in ib["letters"]], [a["id"]])

    def test_self_addressed_shows(self):
        _, a = self.post(self.meta, letter("role:coordinator", ["role:coordinator"]))
        _, mb = self.inbox(self.meta, "role:coordinator")
        self.assertEqual([x["id"] for x in mb["letters"]], [a["id"]])

    def test_validation(self):
        self.assertEqual(self.post(self.meta, letter("role:coordinator", []))[0], 400)
        self.assertEqual(self.post(self.meta, letter("role:coordinator", ["all", "role:x"]))[0], 400)
        self.assertEqual(self.post(self.meta, letter("role:coordinator", ["role:x"], impact="huge"))[0], 400)
        self.assertEqual(self.post(self.meta, letter("role:coordinator", ["bad addr"]))[0], 400)
        st, raw = self.s.req("POST", "/v0/letters", self.meta, raw=True)
        self.assertEqual(st, 400)

    # --- 커서·읽음 ------------------------------------------------------------
    def test_cursor_and_unread(self):
        ids = [self.post(self.meta, letter("role:coordinator", ["role:lead"], subject=str(i)))[1]["id"]
               for i in range(5)]
        _, p1 = self.inbox(self.infra, "role:lead", "?limit=2")
        self.assertEqual([x["id"] for x in p1["letters"]], ids[:2])
        self.assertTrue(p1["has_more"])
        _, p2 = self.inbox(self.infra, "role:lead", "?since=%s" % p1["next_cursor"])
        self.assertEqual([x["id"] for x in p2["letters"]], ids[2:])
        _, p3 = self.inbox(self.infra, "role:lead", "?since=%s" % p2["next_cursor"])
        self.assertEqual(p3["letters"], [])
        self.assertEqual(p3["next_cursor"], p2["next_cursor"])

        st, ak = self.s.req("POST", "/v0/letters/%s/ack" % ids[1], self.infra)
        self.assertEqual(st, 200)
        self.assertFalse(ak["already"])
        st, ak2 = self.s.req("POST", "/v0/letters/%s/ack" % ids[1], self.infra)
        self.assertTrue(ak2["already"])
        self.assertEqual(ak["acked_at"], ak2["acked_at"])
        self.assertGreaterEqual(datetime.datetime.fromisoformat(ak["acked_at"]),
                                datetime.datetime.fromisoformat(ak["created_at"]))
        _, ur = self.inbox(self.infra, "role:lead", "?state=unread")
        self.assertEqual([x["id"] for x in ur["letters"]], [ids[0]] + ids[2:])
        _, al = self.inbox(self.infra, "role:lead")
        self.assertEqual(al["letters"][1]["acked_at"], ak["acked_at"])
        _, one = self.s.req("GET", "/v0/letters/" + ids[1], self.admin)
        self.assertEqual(one["acks"], [{"board": "role:lead", "acked_at": ak["acked_at"]}])

    def test_ack_is_per_board(self):
        _, a = self.post(self.meta, letter("role:coordinator", ["all"]))
        self.s.req("POST", "/v0/letters/%s/ack" % a["id"], self.infra)
        _, ob = self.inbox(self.other, "proj:other", "?state=unread")
        self.assertEqual(len(ob["letters"]), 1)

    def test_ack_permissions(self):
        _, a = self.post(self.meta, letter("role:coordinator", ["role:lead"]))
        path = "/v0/letters/%s/ack" % a["id"]
        self.assertEqual(self.s.req("POST", path, self.other)[0], 403)
        self.assertEqual(self.s.req("POST", path, self.infra, {"board": "proj:other"})[0], 403)
        self.assertEqual(self.s.req("POST", "/v0/letters/nope/ack", self.infra)[0], 404)
        st, b = self.s.req("POST", path, self.admin, {"board": "role:lead"})
        self.assertEqual((st, b["board"]), (200, "role:lead"))
        _, ur = self.inbox(self.infra, "role:lead", "?state=unread")
        self.assertEqual(ur["letters"], [])

    def test_admin_waiting_per_board(self):
        st, b = self.s.req("GET", "/v0/admin/waiting", self.admin)
        self.assertEqual(st, 200)
        self.assertNotIn("role:lead", b["boards"])           # 한 번도 안 붙은 주소는 없다
        self.assertEqual(self.s.req("GET", "/v0/admin/waiting", self.infra)[0], 403)
        _, first = self.inbox(self.infra, "role:lead")
        th = threading.Thread(target=lambda: self.inbox(self.infra, "role:lead",
                                                        "?since=%s&wait=3" % first["next_cursor"]))
        th.start()
        deadline = time.monotonic() + 3
        while self.s.store.notifier.waiting < 1 and time.monotonic() < deadline:
            time.sleep(0.05)
        _, b = self.s.req("GET", "/v0/admin/waiting", self.admin)
        self.assertEqual(b["boards"]["role:lead"]["waiting"], 1)
        t_on = b["boards"]["role:lead"]["last_wait_at"]
        self.post(self.meta, letter("role:coordinator", ["role:lead"]))
        th.join(10)
        _, b = self.s.req("GET", "/v0/admin/waiting", self.admin)
        e = b["boards"]["role:lead"]
        self.assertEqual(e["waiting"], 0)                           # 빠져나오면 0, 시각은 남는다
        self.assertGreaterEqual(e["last_wait_at"], t_on)
        self.assertIn("now", b)

    def test_long_poll_wakes(self):
        _, first = self.inbox(self.infra, "role:lead")
        got = {}

        def waiter():
            t0 = time.monotonic()
            got["r"] = self.inbox(self.infra, "role:lead",
                                  "?since=%s&wait=10" % first["next_cursor"])
            got["dt"] = time.monotonic() - t0
        th = threading.Thread(target=waiter)
        th.start()
        time.sleep(0.3)
        self.post(self.meta, letter("role:coordinator", ["proj:other"]))      # 남의 편지 — 계속 기다림
        time.sleep(0.3)
        self.post(self.meta, letter("role:coordinator", ["role:lead"]))
        th.join(15)
        self.assertEqual(len(got["r"][1]["letters"]), 1)
        self.assertLess(got["dt"], 5)

    def test_long_poll_80_boards_only_target_wakes(self):
        """80 게시판이 wait 로 붙어 있어도 편지 한 통에 그 게시판만 깨고, DB 조회도 그만큼만."""
        st = self.s.store
        toks = {("proj:w%02d" % i): st.issue_token("proj:w%02d" % i)["token"] for i in range(80)}
        calls = []
        orig = st.board_letters

        def counting(board, *a, **kw):
            calls.append(board)
            return orig(board, *a, **kw)
        st.board_letters = counting
        done = {}

        def waiter(addr, tok):
            t0 = time.monotonic()
            _, r = self.inbox(tok, addr, "?wait=4")
            done[addr] = (time.monotonic() - t0, len(r["letters"]))
        ths = [threading.Thread(target=waiter, args=kv) for kv in toks.items()]
        [t.start() for t in ths]
        deadline = time.monotonic() + 10
        while st.notifier.waiting < 80 and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(st.notifier.waiting, 80)
        before = len(calls)
        self.post(self.meta, letter("role:coordinator", ["proj:w07"]))
        for _ in range(5):                                   # 남의 편지 5통 — 아무도 안 깬다
            self.post(self.meta, letter("role:coordinator", ["proj:nobody"]))
        time.sleep(0.5)
        self.assertIn("proj:w07", done)
        self.assertLess(done["proj:w07"][0], 2)
        self.assertEqual(done["proj:w07"][1], 1)
        self.assertEqual(len(done), 1)                       # 나머지 79 는 아직 기다림
        self.assertEqual(calls[before:], ["proj:w07"])       # DB 조회는 깬 1건뿐
        [t.join(10) for t in ths]
        self.assertEqual(len(done), 80)
        self.assertEqual(sum(n for _, n in done.values()), 1)

    def test_long_poll_broadcast_wakes_all_but_sender(self):
        st = self.s.store
        got = {}

        def waiter(name, tok, addr):
            _, r = self.inbox(tok, addr, "?wait=5")
            got[name] = len(r["letters"])
        ths = [threading.Thread(target=waiter, args=a) for a in
               (("infra", self.infra, "role:lead"), ("other", self.other, "proj:other"),
                ("meta", self.meta, "role:coordinator"))]
        [t.start() for t in ths]
        while st.notifier.waiting < 3:
            time.sleep(0.05)
        t0 = time.monotonic()
        self.post(self.meta, letter("role:coordinator", ["all"]))
        ths[0].join(5)
        ths[1].join(5)
        self.assertLess(time.monotonic() - t0, 2)
        self.assertEqual((got["infra"], got["other"]), (1, 1))
        self.assertNotIn("meta", got)                        # 보낸 쪽은 계속 기다림
        ths[2].join(10)
        self.assertEqual(got["meta"], 0)

    def test_long_poll_timeout(self):
        t0 = time.monotonic()
        st, b = self.inbox(self.infra, "role:lead", "?wait=1")
        self.assertEqual((st, b["letters"]), (200, []))
        self.assertGreaterEqual(time.monotonic() - t0, 0.9)

    # --- 마스킹·내보내기 ------------------------------------------------------
    def test_masking_on_post(self):
        secret = "ghp_" + "Z" * 36
        st, b = self.post(self.meta, letter("role:coordinator", ["role:lead"],
                                            subject="토큰 " + secret,
                                            body_md="token: %s\n그리고 %s" % ("y" * 20, secret),
                                            meta={"note": secret}))
        self.assertEqual(b["masked_count"], 4)
        _, one = self.s.req("GET", "/v0/letters/" + b["id"], self.infra)
        self.assertNotIn(secret, str(one))
        self.assertEqual(one["masked_count"], 4)
        _, ex = self.s.req("GET", "/v0/export", self.admin)
        self.assertNotIn(secret, ex["letters"][0]["markdown"])

    def test_export_cursor_and_markdown(self):
        ids = [self.post(self.meta, letter("role:coordinator", ["role:lead"], ["proj:p29"],
                                           impact="high", for_program="teams",
                                           meta={"type": "handoff", "status": "open"}))[1]["id"]
               for _ in range(3)]
        _, ex = self.s.req("GET", "/v0/export?limit=2", self.admin)
        self.assertEqual([x["id"] for x in ex["letters"]], ids[:2])
        _, ex2 = self.s.req("GET", "/v0/export?since=" + ex["next_cursor"], self.admin)
        self.assertEqual([x["id"] for x in ex2["letters"]], ids[2:])
        md = ex["letters"][0]["markdown"]
        self.assertTrue(md.startswith("---\ntype: handoff\nfrom: role:coordinator\nto: role:lead\n"
                                      "cc: [proj:p29]\nfor_program: teams\n"))
        self.assertIn("\nid: %s\n---\n\n# 제목\n" % ids[0], md)
        self.assertEqual(ex["letters"][0]["filename"], ids[0] + ".md")
        st, raw = self.s.req("GET", "/v0/letters/%s/md" % ids[0], self.infra, raw=True)
        self.assertEqual((st, raw), (200, md))

    def test_boards_listing(self):
        self.post(self.meta, letter("role:coordinator", ["proj:new-one"]))
        _, b = self.s.req("GET", "/v0/boards", self.admin)
        addrs = [x["address"] for x in b["boards"]]
        self.assertIn("proj:new-one", addrs)
        self.assertIn("role:lead", addrs)
        self.assertNotIn("all", addrs)
        _, mine = self.s.req("GET", "/v0/boards", self.infra)
        self.assertEqual([(x["address"], x["url"]) for x in mine["boards"]],
                         [("role:lead", "role__lead")])
        self.assertNotIn("user", addrs)                       # user 앞 편지가 없으면 안 보인다
        _, b = self.s.req("GET", "/v0/boards?user=1", self.admin)
        self.assertEqual(b["boards"][0]["address"], "user")   # ?user=1 이면 맨 위

    # --- 재시작 --------------------------------------------------------------
    def test_restart_keeps_letters_and_acks(self):
        _, a = self.post(self.meta, letter("role:coordinator", ["role:lead"]))
        self.s.req("POST", "/v0/letters/%s/ack" % a["id"], self.infra)
        _, b = self.post(self.meta, letter("role:coordinator", ["role:lead"]))
        self.s.stop()
        self.s.start()
        _, ur = self.inbox(self.infra, "role:lead", "?state=unread")
        self.assertEqual([x["id"] for x in ur["letters"]], [b["id"]])
        # 재시작 뒤 같은 id 재전송도 중복
        st, _ = self.post(self.meta, letter("role:coordinator", ["role:lead"], id=a["id"]))
        self.assertEqual(st, 200)

    def test_phone_user(self):
        """폰 웹: 관리자 토큰으로 from=user 로 보내고, user 앞 편지를 받고, user 로 확인한다."""
        st, b = self.post(self.admin, letter("user", ["role:coordinator"]))
        self.assertEqual(st, 201)
        self.assertIn(self.post(self.meta, letter("user", ["role:coordinator"]))[0], (400, 403))
        _, r = self.post(self.meta, letter("role:coordinator", ["user"]))
        _, ub = self.inbox(self.admin, "user")
        self.assertEqual([x["id"] for x in ub["letters"]], [r["id"]])
        st, ak = self.s.req("POST", "/v0/letters/%s/ack" % r["id"], self.admin)
        self.assertEqual(ak["board"], "user")

    def test_reader_param_for_phone(self):
        """폰은 관리자 토큰으로 ack(=user) 하고, reader=user 로 자기 기준 안 읽음을 본다."""
        _, a = self.post(self.meta, letter("role:coordinator", ["role:lead"]))
        self.s.req("POST", "/v0/letters/%s/ack" % a["id"], self.admin)
        _, ur = self.inbox(self.admin, "role:lead", "?state=unread")
        self.assertEqual(len(ur["letters"]), 1)                 # 직원은 아직 안 읽음
        _, ur = self.inbox(self.admin, "role:lead", "?state=unread&reader=user")
        self.assertEqual(ur["letters"], [])
        _, al = self.inbox(self.admin, "role:lead", "?reader=user")
        self.assertIsNotNone(al["letters"][0]["acked_at"])
        self.assertEqual(self.inbox(self.infra, "role:lead", "?reader=user")[0], 403)

    def test_static_web(self):
        import pathlib, tempfile
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        pathlib.Path(d.name, "index.html").write_text("<h1>폰</h1>", encoding="utf-8")
        pathlib.Path(d.name, "app.js").write_text("1", encoding="utf-8")
        self.s.srv.web_dir = pathlib.Path(d.name).resolve()
        for path in ("/", "/web/", "/index.html"):
            st, body = self.s.req("GET", path, raw=True)
            self.assertEqual((st, body), (200, "<h1>폰</h1>"), path)
        self.assertEqual(self.s.req("GET", "/web/app.js", raw=True), (200, "1"))
        self.assertEqual(self.s.req("GET", "/../../etc/passwd", raw=True)[0], 404)
        self.assertEqual(self.s.req("GET", "/web/%2e%2e/%2e%2e/etc/passwd", raw=True)[0], 404)

    def test_unknown_route(self):
        self.assertEqual(self.s.req("GET", "/v0/nothing", self.admin)[0], 404)
        self.assertEqual(self.s.req("GET", "/", self.admin, raw=True)[0], 404)


if __name__ == "__main__":
    unittest.main()
