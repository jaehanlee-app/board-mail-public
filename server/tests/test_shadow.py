"""병존 시범 그림자 주소: X 앞 새 편지를 X-codex 에도 복사 배달, 남에게 안 보임, 그림자 회신은 team-infra 에게만, 기한 지나면 해제."""
import datetime
import unittest

from server import store as S
from server.store import Store, StoreError
from server.tests.helpers import LiveServer

ADMIN = {"admin": True, "address": None}


def u(a):
    return {"admin": False, "address": a}


class Shadow(unittest.TestCase):
    def setUp(self):
        self.st = Store(":memory:")
        for a in ("proj:p94", "proj:p31", "role:lead", "proj:a", "proj:b"):
            self.st.issue_token(a)
        self.st.set_shadows([{"source": "proj:p94"}])

    def send(self, who, to, cc=None, **kw):
        d = {"from": who, "to": to, "subject": "s", "body_md": "b"}
        if cc:
            d["cc"] = cc
        d.update(kw)
        return self.st.post_letter(d, u(who))[0]["id"]

    def test_copy_delivered_and_hidden(self):
        lid = self.send("proj:a", ["proj:p94"], cc=["proj:b"], id="m1")
        shadow_view = self.st.board_letters("proj:p31")
        self.assertEqual([l["id"] for l in shadow_view], ["m1"])
        self.assertTrue(shadow_view[0]["shadow"]); self.assertTrue(shadow_view[0]["meta"]["shadow"])
        self.assertEqual(shadow_view[0]["why"], ["shadow"])
        orig = self.st.board_letters("proj:p94")[0]
        self.assertEqual((orig["to"], orig["cc"]), (["proj:p94"], ["proj:b"]))          # 남에게는 그림자가 안 보인다
        self.assertNotIn("shadow", orig)
        self.assertEqual([l["id"] for l in self.st.board_letters("proj:b")], ["m1"])
        self.assertEqual(self.st.get_letter("m1")["cc"], ["proj:b"])
        self.assertTrue(self.st.is_shadow(self.st.get_letter("m1")["seq"], "proj:p31"))

    def test_cc_to_source_also_copied_and_not_unrelated(self):
        self.send("proj:a", ["proj:b"], cc=["proj:p94"], id="m2")
        self.send("proj:a", ["proj:b"], id="m3")
        self.assertEqual([l["id"] for l in self.st.board_letters("proj:p31")], ["m2"])

    def test_shadow_reply_goes_only_to_team_infra(self):
        self.send("proj:a", ["proj:p94"], id="m4")
        self.st.post_letter({"id": "r1", "from": "proj:p31", "to": ["proj:a"], "cc": ["proj:b"],
                             "in_reply_to": "m4", "subject": "re", "body_md": "b"}, u("proj:p31"))
        r = self.st.get_letter("r1")
        self.assertEqual((r["to"], r["cc"]), (["role:lead"], []))
        self.assertTrue(r["meta"]["shadow_reply"])
        self.assertEqual(self.st.board_letters("proj:a"), [l for l in self.st.board_letters("proj:a") if l["id"] != "r1"])
        self.assertEqual([l["id"] for l in self.st.board_letters("role:lead")], ["r1"])

    def test_expiry_auto_releases(self):
        self.st.conn.execute("UPDATE shadow_map SET expires_at=?", (S.iso(S.now() - datetime.timedelta(hours=1)),))
        self.send("proj:a", ["proj:p94"], id="m5")
        self.assertEqual(self.st.board_letters("proj:p31"), [])
        self.assertFalse(self.st.list_shadows()[0]["active"])
        # 해제된 뒤엔 그림자의 보내기도 보통대로
        self.st.post_letter({"id": "r2", "from": "proj:p31", "to": ["proj:a"], "subject": "x", "body_md": "b"}, u("proj:p31"))
        self.assertEqual(self.st.get_letter("r2")["to"], ["proj:a"])

    def test_set_validation_and_delete(self):
        with self.assertRaises(StoreError):
            self.st.set_shadows([{"source": "proj:a", "shadow": "proj:nobody-codex"}])
        with self.assertRaises(StoreError):
            self.st.set_shadows([{"source": "proj:a", "shadow": "proj:a"}])
        with self.assertRaises(StoreError):
            self.st.set_shadows([{"source": "proj:a", "shadow": "proj:b", "hours": 0}])
        self.assertEqual(self.st.delete_shadows(["proj:p94"]), 1)
        self.send("proj:a", ["proj:p94"], id="m6")
        self.assertEqual(self.st.board_letters("proj:p31"), [])

    def test_ack_and_status_isolated(self):
        self.send("proj:a", ["proj:p94"], id="m7")
        self.st.ack("m7", "proj:p31")
        self.assertEqual(self.st.board_letters("proj:p94", unread=True)[0]["id"], "m7")    # 원 세션의 안 읽음은 그대로
        self.assertEqual(self.st.board_letters("proj:p31", unread=True), [])


class ShadowApi(unittest.TestCase):
    def test_http_flow(self):
        srv = LiveServer()
        try:
            st = srv.store
            adm = st.issue_token(admin=True, label="t")["token"]
            tok = {a: st.issue_token(a)["token"] for a in ("proj:a", "proj:x", "proj:x-codex")}
            self.assertEqual(srv.req("POST", "/v0/admin/shadows", tok["proj:a"], {"entries": [{"source": "proj:x"}]})[0], 403)
            s, o = srv.req("POST", "/v0/admin/shadows", adm, {"entries": [{"source": "proj:x"}], "hours": 24})
            self.assertEqual((s, o["count"]), (200, 1))
            self.assertEqual(srv.req("GET", "/v0/admin/shadows", adm)[1]["shadows"][0]["shadow"], "proj:x-codex")
            s, o = srv.req("POST", "/v0/letters", tok["proj:a"], {"id": "h1", "to": ["proj:x"], "subject": "s", "body_md": "b"})
            self.assertEqual(s, 201)
            # 그림자는 복사본을 목록·한 통 읽기·ack 로 쓴다. 상태 바꾸기는 못 한다.
            s, o = srv.req("GET", "/v0/boards/proj%3Ax-codex/letters", tok["proj:x-codex"])
            self.assertEqual([l["id"] for l in o["letters"]], ["h1"])
            self.assertEqual(srv.req("GET", "/v0/letters/h1", tok["proj:x-codex"])[0], 200)
            self.assertEqual(srv.req("POST", "/v0/letters/h1/ack", tok["proj:x-codex"], {})[0], 200)
            self.assertEqual(srv.req("POST", "/v0/letters/h1/status", tok["proj:x-codex"], {"status": "done"})[0], 403)
            self.assertEqual(srv.req("GET", "/v0/letters/h1", tok["proj:a"])[1]["cc"], [])
            self.assertEqual(srv.req("POST", "/v0/admin/shadows/delete", adm, {"sources": ["proj:x"]})[1]["deleted"], 1)
        finally:
            srv.close()


if __name__ == "__main__":
    unittest.main()
