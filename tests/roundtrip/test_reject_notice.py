"""vault_import: 서버가 거절한 편지는 발신자에게 알림 편지를 한 번만 보낸다. 회신 대상 불일치는 force 로 우회."""
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import vault_import  # noqa: E402
from server.tests.helpers import LiveServer  # noqa: E402


def fm(**kw):
    lines = ["---", "type: handoff"] + ["%s: %s" % (k, v) for k, v in kw.items()] + ["---", "", "# t", "", "본문", ""]
    return "\n".join(lines)


class RejectNotice(unittest.TestCase):
    def setUp(self):
        self.srv = LiveServer()
        st = self.srv.store
        self.admin = st.issue_token(admin=True, label="t")["token"]
        for a in ("proj:server-tools", "role:lead", "proj:a", "proj:b", "proj:z@dev1", "proj:z@dev2"):
            st.issue_token(a)
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)

    def tearDown(self):
        self.srv.close()
        self.tmp.cleanup()

    def run_import(self):
        return vault_import.main([str(self.d), "--server", self.srv.base, "--token", self.admin, "--quiet",
                                  "--state", str(self.d.parent / (self.d.name + ".st.json"))])

    def notices(self, addr):
        return [r for r in self.srv.store.conn.execute(
            "SELECT l.id, l.subject FROM letters l JOIN recipients r ON r.letter_seq=l.seq"
            " WHERE r.address=? AND l.id LIKE 'reject-%'", (addr,))]

    def test_unknown_recipient_is_notified_once(self):
        # 없는 주소(오타)로 간 열린 편지 → 거부 + 발신자에게 알림(후보 포함) 한 통
        with mock.patch.dict(os.environ, {"BOARD_MAIL_STRICT_RECIPIENTS": "1"}):
            (self.d / "u1.md").write_text(fm(id="u1", **{"from": "proj:a", "to": "proj:bb", "created": "261219"}), encoding="utf-8")
            self.run_import()
            self.run_import()
            n = self.notices("proj:a")
            self.assertEqual(len(n), 1, n)
            self.assertIn("u1", n[0][1])
            self.assertIsNone(self.srv.store._summary_by_id("u1"))
            body = self.srv.store._summary_by_id(n[0][0])
            self.assertIsNotNone(body)

    def test_ambiguous_address_is_notified_once(self):
        # 꼬리 없는 proj:z 가 두 기기(@dev1·@dev2)에 걸려 있어 서버가 거부 → 발신자 알림 한 통
        (self.d / "m1.md").write_text(fm(id="m1", **{"from": "proj:a", "to": "proj:z", "created": "261211"}), encoding="utf-8")
        self.run_import()
        self.run_import()
        n = self.notices("proj:a")
        self.assertEqual(len(n), 1, n)
        self.assertIn("m1", n[0][1])
        self.assertIsNone(self.srv.store._summary_by_id("m1"))

    def test_mismatch_is_notified_once_and_force_bypasses(self):
        (self.d / "o1.md").write_text(fm(id="o1", **{"from": "proj:a", "to": "proj:b", "created": "261211"}), encoding="utf-8")
        # 회신인데 원 발신자(proj:a)가 아닌 role:lead 에 보냄
        (self.d / "r1.md").write_text(fm(id="r1", **{"from": "proj:b", "to": "role:lead", "in_reply_to": "o1",
                                                     "created": "261211"}), encoding="utf-8")
        self.run_import()
        self.run_import()                                   # 두 번째는 같은 알림 id → 새 편지가 안 생긴다
        n = self.notices("proj:b")
        self.assertEqual(len(n), 1, n)
        self.assertIn("r1", n[0][1])
        self.assertIsNone(self.srv.store._summary_by_id("r1"))
        # force: true 로 고쳐 저장하면 들어간다
        (self.d / "r1.md").write_text(fm(id="r1", **{"from": "proj:b", "to": "role:lead", "in_reply_to": "o1",
                                                     "force": "true", "created": "261211"}), encoding="utf-8")
        self.run_import()
        self.assertIsNotNone(self.srv.store._summary_by_id("r1"))
        # 고쳐서 들어가면 열려 있던 [거부] 알림은 닫힌다
        self.assertEqual(self.srv.store._summary_by_id(n[0][0]) is not None, True)
        st = self.srv.store.conn.execute("SELECT status FROM letters WHERE id=?", (n[0][0],)).fetchone()[0]
        self.assertEqual(st, "done")

    def test_state_version_change_rescans_rejected(self):
        import json
        state = self.d.parent / (self.d.name + ".state.json")
        (self.d / "o1.md").write_text(fm(id="o1", **{"from": "proj:a", "to": "proj:b", "created": "261211"}), encoding="utf-8")
        (self.d / "r1.md").write_text(fm(id="r1", **{"from": "proj:b", "to": "role:lead", "in_reply_to": "o1",
                                                     "created": "261211"}), encoding="utf-8")
        args = [str(self.d), "--server", self.srv.base, "--token", self.admin, "--quiet", "--state", str(state)]
        vault_import.main(args)
        self.assertIn("r1.md", json.loads(state.read_text())["rejected"])
        # 규칙 판이 바뀌면(RULES_VERSION) 거절 판정을 버리고 다시 훑는다 — 같은 편지가 이번엔 force 로 들어간다
        (self.d / "r1.md").write_text(fm(id="r1", **{"from": "proj:b", "to": "role:lead", "in_reply_to": "o1",
                                                     "force": "true", "created": "261211"}), encoding="utf-8")
        d = json.loads(state.read_text()); d["rv"] = 0
        state.write_text(json.dumps(d))
        vault_import.main(args)
        self.assertIsNotNone(self.srv.store._summary_by_id("r1"))
        self.assertNotIn("r1.md", json.loads(state.read_text())["rejected"])


if __name__ == "__main__":
    unittest.main()
