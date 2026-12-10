"""vault_import: 서버가 거절한 편지는 발신자에게 알림 편지를 한 번만 보낸다. 회신 대상 불일치는 force 로 우회."""
import pathlib
import sys
import tempfile
import unittest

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
        for a in ("proj:server-tools", "role:lead", "proj:a", "proj:b"):
            st.issue_token(a)
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)

    def tearDown(self):
        self.srv.close()
        self.tmp.cleanup()

    def run_import(self):
        return vault_import.main([str(self.d), "--server", self.srv.base, "--token", self.admin, "--quiet"])

    def notices(self, addr):
        return [r for r in self.srv.store.conn.execute(
            "SELECT l.id, l.subject FROM letters l JOIN recipients r ON r.letter_seq=l.seq"
            " WHERE r.address=? AND l.id LIKE 'reject-%'", (addr,))]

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


if __name__ == "__main__":
    unittest.main()
