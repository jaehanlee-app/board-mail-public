"""API v1 추가분: 게시판 관리·통계, 상태 변경, 일괄 ack, 일괄 올리기, 방송 시작점, 큰 본문, healthz·metrics."""
import json
import threading
import unittest

from server import letterfmt
from server.tests.helpers import LiveServer, ROOT

SAMPLE = (ROOT / "reference" / "sample_letter.md").read_text(encoding="utf-8")


def L(frm, to, cc=(), **kw):
    d = {"from": frm, "to": list(to), "cc": list(cc), "subject": kw.pop("subject", "s"),
         "body_md": kw.pop("body_md", "b")}
    d.update(kw)
    return d


class V1Test(unittest.TestCase):
    def setUp(self):
        self.s = LiveServer()
        st = self.s.store
        self.admin = st.issue_token(admin=True)["token"]
        self.meta = st.issue_token("role:coordinator")["token"]
        self.infra = st.issue_token("role:lead")["token"]
        self.other = st.issue_token("proj:other")["token"]

    def tearDown(self):
        self.s.close()

    def req(self, *a, **kw):
        return self.s.req(*a, **kw)

    def post(self, tok, body):
        return self.req("POST", "/v0/letters", tok, body)

    # --- 게시판 목록·통계 --------------------------------------------------------
    def test_boards_have_unread_and_user(self):
        for _ in range(3):
            self.post(self.meta, L("role:coordinator", ["role:lead"]))
        self.post(self.meta, L("role:coordinator", ["user"]))
        _, b = self.req("GET", "/v0/boards", self.admin)
        by = {x["address"]: x for x in b["boards"]}
        self.assertIn("user", by)                              # user 앞 편지가 있어서 보인다
        _, b0 = self.req("GET", "/v0/boards?user=1", self.admin)
        self.assertEqual(b0["boards"][0]["address"], "user")
        self.assertEqual((by["role:lead"]["unread"], by["role:lead"]["letters"]), (3, 3))
        self.assertEqual(by["user"]["unread"], 1)
        self.assertIsNotNone(by["role:lead"]["last_activity"])
        _, mine = self.req("GET", "/v0/boards", self.infra)
        self.assertEqual(mine["boards"][0]["unread"], 3)
        _, lite = self.req("GET", "/v0/boards?stats=0", self.admin)
        self.assertNotIn("unread", lite["boards"][0])
        _, one = self.req("GET", "/v0/boards/role__lead", self.infra)
        self.assertEqual((one["unread"], one["open"], one["tokens"]), (3, 3, 1))
        self.assertEqual(self.req("GET", "/v0/boards/role__lead", self.other)[0], 403)

    def test_board_stats_cache_invalidates_on_write(self):
        ids = [self.post(self.meta, L("role:coordinator", ["role:lead"]))[1]["id"] for _ in range(3)]
        un = lambda: {x["address"]: x for x in self.req("GET", "/v0/boards", self.admin)[1]["boards"]}[
            "role:lead"]["unread"]
        self.assertEqual((un(), un()), (3, 3))                 # 두 번째는 캐시
        self.req("POST", "/v0/letters/%s/ack" % ids[0], self.infra)
        self.assertEqual(un(), 2)
        self.post(self.meta, L("role:coordinator", ["role:lead"]))
        self.assertEqual(un(), 3)
        self.req("POST", "/v0/letters/%s/status" % ids[1], self.infra, {"status": "done"})
        _, one = self.req("GET", "/v0/boards/role__lead", self.infra)
        self.assertEqual(one["open"], 3)

    def test_reader_unread_in_boards(self):
        _, a = self.post(self.meta, L("role:coordinator", ["role:lead"]))
        self.req("POST", "/v0/letters/%s/ack" % a["id"], self.admin)       # 폰(user)이 읽음
        _, b = self.req("GET", "/v0/boards?reader=user", self.admin)
        by = {x["address"]: x for x in b["boards"]}
        self.assertEqual(by["role:lead"]["unread"], 0)
        _, b = self.req("GET", "/v0/boards", self.admin)
        self.assertEqual({x["address"]: x for x in b["boards"]}["role:lead"]["unread"], 1)

    # --- 관리 API ---------------------------------------------------------------
    def test_admin_board_lifecycle(self):
        self.assertEqual(self.req("GET", "/v0/admin/boards", self.meta)[0], 403)
        st, b = self.req("POST", "/v0/admin/boards", self.admin,
                         {"address": "proj:new", "label": "새 자리", "token": True})
        self.assertEqual((st, b["created"], b["label"]), (201, True, "새 자리"))
        tok = b["token"]["token"]
        self.assertEqual(self.req("GET", "/v0/boards/proj__new/letters", tok)[0], 200)
        st, b2 = self.req("POST", "/v0/admin/boards", self.admin, {"address": "proj:new"})
        self.assertEqual((st, b2["created"]), (200, False))
        self.assertEqual(self.req("POST", "/v0/admin/boards", self.admin,
                                  {"address": "bad addr"})[0], 400)
        _, lst = self.req("GET", "/v0/admin/boards", self.admin)
        row = [x for x in lst["boards"] if x["address"] == "proj:new"][0]
        self.assertTrue(row["registered"])
        self.assertEqual(row["tokens"], 1)
        st, d = self.req("DELETE", "/v0/admin/boards/proj__new", self.admin)
        self.assertEqual((st, d["deleted"], d["tokens_revoked"]), (200, True, 1))
        self.assertEqual(self.req("GET", "/v0/boards/proj__new/letters", tok)[0], 401)
        _, lst = self.req("GET", "/v0/boards", self.admin)
        self.assertNotIn("proj:new", [x["address"] for x in lst["boards"] if x["registered"]])
        _, lst = self.req("GET", "/v0/boards?deleted=1", self.admin)
        self.assertIn("proj:new", [x["address"] for x in lst["boards"]])
        self.assertEqual(self.req("DELETE", "/v0/admin/boards/proj__nope", self.admin)[0], 404)
        # POST 로도 지울 수 있다(DELETE 를 못 쓰는 클라이언트)
        self.req("POST", "/v0/admin/boards", self.admin, {"address": "proj:x2"})
        self.assertEqual(self.req("POST", "/v0/admin/boards/proj__x2/delete", self.admin)[1]["deleted"],
                         True)

    def test_admin_tokens(self):
        st, t = self.req("POST", "/v0/admin/tokens", self.admin, {"address": "proj:t", "label": "dev2"})
        self.assertEqual(st, 201)
        self.assertTrue(t["token"].startswith("bmt_"))
        _, lst = self.req("GET", "/v0/admin/tokens", self.admin)
        self.assertNotIn(t["token"], json.dumps(lst))          # 목록에 원문 없음
        self.assertIn("proj:t", [x["address"] for x in lst["tokens"]])
        st, r = self.req("DELETE", "/v0/admin/tokens/%d" % t["id"], self.admin)
        self.assertEqual((st, r["revoked"]), (200, True))
        self.assertEqual(self.req("GET", "/v0/boards/proj__t/letters", t["token"])[0], 401)
        self.assertEqual(self.req("DELETE", "/v0/admin/tokens/99999", self.admin)[0], 404)
        _, lst = self.req("GET", "/v0/admin/tokens?revoked=0", self.admin)
        self.assertNotIn(t["id"], [x["id"] for x in lst["tokens"]])

    def test_admin_stats(self):
        _, a = self.post(self.meta, L("role:coordinator", ["role:lead"]))
        self.req("POST", "/v0/letters/%s/ack" % a["id"], self.infra)
        self.post(self.meta, L("role:coordinator", ["all"], subject="방송"))
        st, s = self.req("GET", "/v0/admin/stats", self.admin)
        self.assertEqual(st, 200)
        self.assertEqual((s["letters"], s["acks"], s["schema_version"]), (2, 1, 2))
        self.assertEqual(s["ack_latency_ms_24h"]["n"], 1)
        pb = {x["address"]: x for x in s["per_board"]}
        self.assertEqual((pb["role:lead"]["letters"], pb["role:lead"]["unread"]), (2, 1))
        self.assertEqual(pb["role:coordinator"]["sent"], 2)
        self.assertEqual(s["recent"][0]["subject"], "방송")
        self.assertIn("POST /v0/letters", s["requests"])

    # --- 방송 시작점 -------------------------------------------------------------
    def test_new_board_old_broadcasts_default_and_from_now(self):
        for i in range(5):
            self.post(self.meta, L("role:coordinator", ["all"], subject="옛 방송 %d" % i))
        # 기본: 나중에 만든 게시판도 옛 방송을 받는다(볼트 이전 흐름)
        mig = self.s.store.issue_token("proj:migrated")["token"]
        _, b = self.req("GET", "/v0/boards/proj__migrated/letters?state=unread", mig)
        self.assertEqual(len(b["letters"]), 5)
        # from_now: 지금 이후 방송만
        st, r = self.req("POST", "/v0/admin/boards", self.admin,
                         {"address": "proj:late", "from_now": True, "token": True})
        late = r["token"]["token"]
        _, b = self.req("GET", "/v0/boards/proj__late/letters?state=unread", late)
        self.assertEqual(b["letters"], [])
        self.post(self.meta, L("role:coordinator", ["all"], subject="새 방송"))
        _, b = self.req("GET", "/v0/boards/proj__late/letters?state=unread", late)
        self.assertEqual([x["subject"] for x in b["letters"]], ["새 방송"])
        # backfill 로 옛 방송도 다시 보이게
        self.req("POST", "/v0/admin/boards", self.admin, {"address": "proj:late", "backfill": True})
        _, b = self.req("GET", "/v0/boards/proj__late/letters", late)
        self.assertEqual(len(b["letters"]), 6)
        # 기존 게시판(방송 전에 생김)은 다 받는다
        _, b = self.req("GET", "/v0/boards/proj__other/letters", self.other)
        self.assertEqual(len(b["letters"]), 6)

    # --- 상태 변경 ---------------------------------------------------------------
    def test_status_open_to_done(self):
        _, a = self.post(self.meta, L("role:coordinator", ["role:lead"]))
        _, one = self.req("GET", "/v0/letters/" + a["id"], self.infra)
        self.assertEqual(one["status"], "open")
        st, r = self.req("POST", "/v0/letters/%s/status" % a["id"], self.infra, {"status": "done"})
        self.assertEqual((st, r["previous"], r["changed"], r["status_by"]),
                         (200, "open", True, "role:lead"))
        _, r2 = self.req("POST", "/v0/letters/%s/status" % a["id"], self.infra, {"status": "done"})
        self.assertFalse(r2["changed"])
        _, one = self.req("GET", "/v0/letters/" + a["id"], self.meta)
        self.assertEqual((one["status"], one["status_by"]), ("done", "role:lead"))
        self.assertEqual([h["status"] for h in one["status_history"]], ["done"])
        self.assertEqual(self.req("POST", "/v0/letters/%s/status" % a["id"], self.other,
                                  {"status": "open"})[0], 403)
        self.assertEqual(self.req("POST", "/v0/letters/%s/status" % a["id"], self.infra,
                                  {"status": "Done!"})[0], 400)
        self.assertEqual(self.req("POST", "/v0/letters/nope/status", self.admin,
                                  {"status": "done"})[0], 404)
        _, ad = self.req("POST", "/v0/letters/%s/status" % a["id"], self.admin, {"status": "open"})
        self.assertEqual(ad["status_by"], "user")
        _, b = self.req("GET", "/v0/boards/role__lead/letters?status=open", self.infra)
        self.assertEqual(len(b["letters"]), 1)
        _, b = self.req("GET", "/v0/boards/role__lead/letters?status=done", self.infra)
        self.assertEqual(b["letters"], [])

    def test_status_reflects_in_export_of_vault_letter(self):
        d = letterfmt.parse_markdown(SAMPLE)
        d["id"] = "v-1"
        self.post(self.admin, d)
        _, one = self.req("GET", "/v0/letters/v-1", self.admin)
        self.assertEqual(one["status"], "done")                # frontmatter status: done
        self.req("POST", "/v0/letters/v-1/status", self.admin, {"status": "open"})
        _, md = self.req("GET", "/v0/letters/v-1/md", self.admin, raw=True)
        self.assertEqual(md, SAMPLE.replace("status: done", "status: open")
                         .replace("\n---\n\n", "\nid: v-1\n---\n\n", 1))
        # 원문 모양(_fm.text) 편지도 상태 줄만 바뀐다
        odd = SAMPLE.replace("cc: [proj:p29]", "cc: [ proj:p29 ]")
        d = letterfmt.parse_markdown(odd)
        d["id"] = "v-2"
        self.post(self.admin, d)
        self.req("POST", "/v0/letters/v-2/status", self.admin, {"status": "wip"})
        _, md = self.req("GET", "/v0/letters/v-2/md", self.admin, raw=True)
        self.assertEqual(md, odd.replace("status: done", "status: wip")
                         .replace("\n---\n\n", "\nid: v-2\n---\n\n", 1))

    # --- 일괄 ack ----------------------------------------------------------------
    def test_batch_ack_ids_and_until(self):
        ids = [self.post(self.meta, L("role:coordinator", ["role:lead"]))[1]["id"] for _ in range(6)]
        foreign = self.post(self.meta, L("role:coordinator", ["proj:other"]))[1]["id"]
        st, r = self.req("POST", "/v0/boards/role__lead/ack", self.infra,
                         {"ids": ids[:2] + [foreign, "nope"]})
        self.assertEqual((st, r["acked"], r["skipped"], r["not_found"]),
                         (200, 2, [foreign], ["nope"]))
        _, r = self.req("POST", "/v0/boards/role__lead/ack", self.infra, {"ids": ids[:2]})
        self.assertEqual((r["acked"], r["already"]), (0, 2))
        _, page = self.req("GET", "/v0/boards/role__lead/letters?state=unread", self.infra)
        cur4 = [x for x in page["letters"] if x["id"] == ids[4]][0]["cursor"]
        _, r = self.req("POST", "/v0/boards/role__lead/ack", self.infra, {"until": cur4})
        self.assertEqual(r["acked"], 3)                         # ids[2..4]
        _, page = self.req("GET", "/v0/boards/role__lead/letters?state=unread", self.infra)
        self.assertEqual([x["id"] for x in page["letters"]], [ids[5]])
        self.assertEqual(self.req("POST", "/v0/boards/role__lead/ack", self.other,
                                  {"ids": ids})[0], 403)
        self.assertEqual(self.req("POST", "/v0/boards/role__lead/ack", self.infra, {})[0], 400)
        # 관리자: 기본은 user 이름으로, as 로 게시판 대신
        _, r = self.req("POST", "/v0/boards/role__lead/ack", self.admin, {"until": 10 ** 9})
        self.assertEqual((r["reader"], r["acked"]), ("user", 6))
        _, r = self.req("POST", "/v0/boards/role__lead/ack", self.admin,
                        {"ids": [ids[5]], "as": "role:lead"})
        self.assertEqual(r["acked"], 1)
        _, page = self.req("GET", "/v0/boards/role__lead/letters?state=unread", self.infra)
        self.assertEqual(page["letters"], [])

    def test_batch_ack_many_unread(self):
        """until 로 1200통을 한 번에(쪽 넘김 포함)."""
        st = self.s.store
        for i in range(1200):
            st.post_letter(L("role:coordinator", ["role:lead"]), {"admin": True, "address": None})
        _, r = self.req("POST", "/v0/boards/role__lead/ack", self.infra, {"until": 10 ** 9})
        self.assertEqual(r["acked"], 1200)
        _, one = self.req("GET", "/v0/boards/role__lead", self.infra)
        self.assertEqual(one["unread"], 0)

    # --- 일괄 올리기 ---------------------------------------------------------------
    def test_batch_post(self):
        items = [L("role:coordinator", ["role:lead"], id="b-%d" % i) for i in range(5)]
        items.append(L("role:other", ["role:lead"]))      # 남의 이름 → 403
        items.append({"to": []})                                 # 400
        items.append(L("role:coordinator", ["all"], id="b-0"))          # 중복
        st, r = self.req("POST", "/v0/letters/batch", self.meta, {"letters": items})
        self.assertEqual((st, r["created"], r["duplicates"], r["errors"]), (200, 5, 1, 2))
        self.assertEqual([x["status"] for x in r["results"]], [201] * 5 + [403, 400, 200])
        self.assertEqual(self.req("POST", "/v0/letters/batch", self.meta,
                                  {"letters": [L("role:coordinator", ["all"])] * 201})[0], 400)
        _, b = self.req("GET", "/v0/boards/role__lead/letters", self.infra)
        self.assertEqual(len(b["letters"]), 5)

    def test_fanout_to_many_boards_one_write(self):
        """to·cc 로 여러 게시판에 한 번에 — 각 게시판 목록·긴 폴링에 한 통씩."""
        targets = ["proj:f%02d" % i for i in range(30)]
        toks = {t: self.s.store.issue_token(t)["token"] for t in targets}
        got = {}

        def wait(t):
            _, r = self.req("GET", "/v0/boards/%s/letters?wait=10" % t.replace(":", "__"), toks[t])
            got[t] = [x["id"] for x in r["letters"]]
        ths = [threading.Thread(target=wait, args=(t,)) for t in targets]
        [x.start() for x in ths]
        import time
        while self.s.store.notifier.waiting < 30:
            time.sleep(0.02)
        _, a = self.post(self.meta, L("role:coordinator", targets[:10], targets[10:]))
        [x.join(15) for x in ths]
        self.assertEqual(got, {t: [a["id"]] for t in targets})

    # --- 큰 본문 -----------------------------------------------------------------
    def test_large_body_limits(self):
        big = "가" * (1024 * 1024 // 3 + 10)                    # UTF-8 1MB 조금 넘음
        st, r = self.post(self.meta, L("role:coordinator", ["role:lead"], body_md=big))
        self.assertEqual((st, r["error"]), (413, "too_large"))
        # 요청 본문 자체가 6MB 를 넘으면(16MB 안) 읽어 버리고 413
        st, r = self.post(self.meta, L("role:coordinator", ["role:lead"], body_md="z" * (7 * 1024 * 1024)))
        self.assertEqual(st, 413)
        ok = "x" * (1024 * 1024 - 100)
        st, r = self.post(self.meta, L("role:coordinator", ["role:lead"], body_md=ok))
        self.assertEqual(st, 201)
        _, one = self.req("GET", "/v0/letters/" + r["id"], self.infra)
        self.assertEqual(len(one["body_md"]), len(ok))

    def test_page_byte_cap(self):
        import server.app as app_mod
        old = app_mod.PAGE_BYTES
        app_mod.PAGE_BYTES = 300 * 1024
        try:
            body = "y" * (100 * 1024)
            ids = [self.post(self.meta, L("role:coordinator", ["role:lead"], body_md=body))[1]["id"]
                   for _ in range(7)]
            seen, since, pages = [], "0", 0
            while True:
                _, p = self.req("GET", "/v0/boards/role__lead/letters?since=" + since, self.infra)
                pages += 1
                seen += [x["id"] for x in p["letters"]]
                since = p["next_cursor"]
                self.assertLessEqual(len(p["letters"]), 3)
                if not p["has_more"]:
                    break
            self.assertEqual(seen, ids)
            self.assertGreaterEqual(pages, 3)
        finally:
            app_mod.PAGE_BYTES = old

    # --- healthz·metrics -----------------------------------------------------------
    def test_healthz_and_metrics(self):
        st, body = self.req("GET", "/healthz", raw=True)
        self.assertEqual((st, body), (200, "ok\n"))
        self.post(self.meta, L("role:coordinator", ["role:lead"]))
        self.req("GET", "/v0/boards/role__lead/letters", self.infra)
        self.req("GET", "/v0/boards/role__lead/letters", "bad")
        st, m = self.req("GET", "/metrics", raw=True)
        self.assertEqual(st, 200)
        self.assertIn('board_mail_requests_total{method="POST",route="/v0/letters",status="201"} 1', m)
        self.assertIn('route="/v0/boards/{b}/letters",status="401"} 1', m)
        self.assertIn("board_mail_request_seconds_count", m)
        self.assertIn("board_mail_letters 1", m)
        self.assertIn("board_mail_schema_version 2", m)
        self.assertNotIn("bmt_", m)
        st, m2 = self.req("GET", "/v0/metrics", raw=True)
        self.assertEqual(st, 200)
        _, h = self.req("GET", "/v0/health")
        self.assertEqual((h["schema_version"], h["contract"]), (2, "v1"))


if __name__ == "__main__":
    unittest.main()
