"""왕복 시험: 합성 볼트 편지 → vault_import → 게시판 서버 → vault_export → 원본과 바이트 비교.

    python3 -m unittest discover -s tests/roundtrip -t . -v

실제 서버(server/app.py)를 임시 DB·무작위 포트로 띄운다(server/tests/helpers.LiveServer).
"""
import contextlib
import io
import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT))

from server.tests.helpers import LiveServer  # noqa: E402
from tests.roundtrip import gen_letters  # noqa: E402
import vault_export  # noqa: E402
import vault_import  # noqa: E402
import vaultfmt  # noqa: E402

N = 240


def files(d):
    d = pathlib.Path(d)
    return {p.relative_to(d).as_posix(): p.read_bytes() for p in d.rglob("*") if p.is_file()}


class RoundTrip(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = LiveServer()
        cls.admin = cls.srv.store.issue_token(admin=True, label="t")["token"]
        cls.tmp = tempfile.TemporaryDirectory()
        cls.vault = pathlib.Path(cls.tmp.name) / "vault"
        cls.made = gen_letters.generate(cls.vault, N)
        cls.args = ["--server", cls.srv.base, "--token", cls.admin]

    @classmethod
    def tearDownClass(cls):
        cls.srv.close()
        cls.tmp.cleanup()

    def run_tool(self, mod, argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = mod.main(argv)
        return rc, out.getvalue()

    def report(self, mod, argv):
        rep = pathlib.Path(self.tmp.name) / ("rep-%s.json" % mod.__name__)
        rc, out = self.run_tool(mod, argv + ["--report", str(rep)])
        return rc, json.loads(rep.read_text(encoding="utf-8")), out

    def test_1_import_export_identical(self):
        self.assertGreaterEqual(len(self.made), 200)
        kinds = {k for _, k in self.made}
        self.assertGreaterEqual(len(kinds), 25, "꼴이 고루 섞였나")

        rc, rep, out = self.report(vault_import, [str(self.vault), "--recursive"] + self.args)
        self.assertEqual(rc, 0, out)
        c = rep["counts"]
        self.assertEqual(c["new"], N, out)
        self.assertEqual((c["error"], c["selfcheck_fail"], c["duplicate"], c["skipped"]), (0, 0, 0, 0), out)
        self.assertGreater(c["noncanonical"], 0)               # 원문 보존 경로도 탔다
        self.assertLess(c["noncanonical"], N)                  # 표식만 남는 경로도 탔다

        dest = pathlib.Path(self.tmp.name) / "export"
        rc, erep, out = self.report(vault_export, [str(dest)] + self.args)
        self.assertEqual(rc, 0, out)
        self.assertEqual(erep["counts"]["new"], N)
        a, b = files(self.vault), files(dest)
        self.assertEqual(sorted(a), sorted(b), "파일 이름 집합")
        bad = [k for k in a if a[k] != b[k]]
        self.assertEqual(bad, [], "바이트가 다른 파일")

        # 2) 같은 폴더를 다시 가져와도 하나도 새로 안 들어간다
        rc, rep2, out = self.report(vault_import, [str(self.vault), "--recursive"] + self.args)
        self.assertEqual(rc, 0, out)
        self.assertEqual((rep2["counts"]["new"], rep2["counts"]["duplicate"]), (0, N))
        st, h = self.srv.req("GET", "/v0/health")
        self.assertEqual(h["letters"], N)

        # 3) 원본 볼트와 대조(--check) — 전부 같음
        rc, crep, out = self.report(vault_export, [str(self.vault), "--check"] + self.args)
        self.assertEqual(rc, 0, out)
        self.assertEqual(crep["counts"]["same"], N)

        # 4) 서버 자체 export 도 깨지지 않는다(같은 id)
        st, ex = self.srv.req("GET", "/v0/export?limit=500", token=self.admin)
        self.assertEqual(st, 200)
        self.assertEqual(len(ex["letters"]), N)
        self.assertTrue(all(("id: %s\n" % x["id"]) in x["markdown"] for x in ex["letters"]))

    def test_2_board_assignment(self):
        """주소별 게시판 배정: to·cc·방송 all·접두어 없는 이름이 서버 게시판 목록과 맞는가."""
        items, _ = vault_import.plan(self.vault, recursive=True)
        posts = {it["post"]["id"]: it["post"] for it in items}
        # 가져오기는 test_1 에서 끝났다(멱등이라 다시 해도 같다)
        self.run_tool(vault_import, [str(self.vault), "--recursive", "--quiet"] + self.args)
        for board in ["role:lead", "proj:server-tools", "role:coordinator", "proj:p29"]:
            stem = board.split(":", 1)[1]
            want = set()
            for lid, p in posts.items():
                if p["to"] == ["all"]:
                    if p["from"] != board:
                        want.add(lid)
                elif board in p["to"] or stem in p["to"] or board in p["cc"]:
                    want.add(lid)
            got = set()
            cur = "0"
            while True:
                st, page = self.srv.req("GET", "/v0/boards/%s/letters?since=%s&limit=500"
                                        % (board.replace(":", "__"), cur), token=self.admin)
                self.assertEqual(st, 200)
                got |= {x["id"] for x in page["letters"]}
                if not page["has_more"]:
                    break
                cur = page["next_cursor"]
            self.assertEqual(got, want, board)
            self.assertTrue(want, "%s 앞 편지가 있어야 시험이 된다" % board)

    def test_3_same_id_in_folder_and_masking(self):
        d = pathlib.Path(self.tmp.name) / "dup"
        d.mkdir()
        src = (ROOT / "reference" / "sample_letter.md").read_text(encoding="utf-8")
        withid = src.replace("role: reply\n", "role: reply\nid: 261104-101500_role__coordinator_000001\n")
        (d / "a.md").write_text(withid, encoding="utf-8")
        (d / "b-copy.md").write_text(withid, encoding="utf-8")         # 같은 id 사본
        (d / "notes.md").write_text("frontmatter 없는 메모\n", encoding="utf-8")
        secret = src.replace("## 확정", "토큰 bmt_" + "A" * 30 + " 실수로 붙임\n\n## 확정")
        (d / "secret.md").write_text(secret, encoding="utf-8")
        rc, rep, out = self.report(vault_import, [str(d)] + self.args)
        c = rep["counts"]
        self.assertEqual((c["new"], c["same_id_in_folder"], c["skipped"], c["masked"]), (2, 1, 1, 1), out)
        rc, rep, out = self.report(vault_import, [str(d)] + self.args)
        self.assertEqual((rep["counts"]["new"], rep["counts"]["duplicate"]), (0, 2))
        st, lt = self.srv.req("GET", "/v0/letters/secret", token=self.admin)
        self.assertEqual(st, 200)
        self.assertNotIn("bmt_" + "A" * 30, lt["body_md"])
        rel, text = vaultfmt.render_letter(lt)
        self.assertEqual(rel, "secret.md")
        self.assertEqual(text, secret.replace("bmt_" + "A" * 30, "[MASKED]"))

    def test_5_ack_closed_only_new(self):
        """--ack closed: 닫힌 편지는 받는 게시판 전부에서 읽음(나중 게시판·뒤늦게 닫은 것 포함), 열린 편지는 안 읽음으로."""
        d = pathlib.Path(self.tmp.name) / "ack"
        d.mkdir()
        src = (ROOT / "reference" / "sample_letter.md").read_text(encoding="utf-8")
        (d / "closed-one.md").write_text(src, encoding="utf-8")                      # status: done
        (d / "open-one.md").write_text(src.replace("status: done", "status: open"), encoding="utf-8")
        rc, rep, out = self.report(vault_import, [str(d), "--ack", "closed"] + self.args)
        self.assertEqual(rep["counts"]["new"], 2, out)
        st, page = self.srv.req("GET", "/v0/boards/role__lead/letters?state=unread&limit=500",
                                token=self.admin)
        ids = {x["id"] for x in page["letters"]}
        self.assertIn("open-one", ids)
        self.assertNotIn("closed-one", ids)
        st, page = self.srv.req("GET", "/v0/boards/proj__p29/letters?state=unread&limit=500",
                                token=self.admin)
        self.assertNotIn("closed-one", {x["id"] for x in page["letters"]})      # cc 게시판도
        # 다시 돌려도(중복) 열린 편지를 읽음으로 바꾸지 않는다
        self.report(vault_import, [str(d), "--ack", "all"] + self.args)
        st, page = self.srv.req("GET", "/v0/boards/role__lead/letters?state=unread&limit=500",
                                token=self.admin)
        self.assertIn("open-one", {x["id"] for x in page["letters"]})
        # 그때 없던 게시판: 닫힌 방송을 가져온 뒤 생긴 게시판에서도 다시 돌리면 읽음이 된다
        (d / "closed-bcast.md").write_text(src.replace("to: role:lead", "to: all"), encoding="utf-8")
        self.report(vault_import, [str(d), "--ack", "closed"] + self.args)
        self.srv.store.issue_token("role:late-hire")
        # 서버 v1 「방송 시작점」이면 늦게 생긴 게시판은 옛 방송을 아예 안 본다. 옛 서버면 보이지만 다시 돌리면 읽음이 된다.
        rc, rep, out = self.report(vault_import, [str(d), "--ack", "closed"] + self.args)
        self.assertEqual(rep["counts"]["new"], 0)
        st, page = self.srv.req("GET", "/v0/boards/role__late-hire/letters?state=unread&limit=500", token=self.admin)
        self.assertNotIn("closed-bcast", {x["id"] for x in page["letters"]})
        # 볼트에서 뒤늦게 닫은 편지도 다음 실행에 읽음으로
        (d / "open-one.md").write_text(src, encoding="utf-8")                    # status: done 으로 바뀜
        self.report(vault_import, [str(d), "--ack", "closed"] + self.args)
        st, page = self.srv.req("GET", "/v0/boards/role__lead/letters?state=unread&limit=500",
                                token=self.admin)
        self.assertNotIn("open-one", {x["id"] for x in page["letters"]})

    def test_6_state_skips_unchanged(self):
        d = pathlib.Path(self.tmp.name) / "st"
        d.mkdir()
        src = (ROOT / "reference" / "sample_letter.md").read_text(encoding="utf-8")
        (d / "s1.md").write_text(src, encoding="utf-8")
        state = str(pathlib.Path(self.tmp.name) / "import-state.json")
        rc, rep, out = self.report(vault_import, [str(d), "--state", state] + self.args)
        self.assertEqual(rep["counts"]["new"], 1)
        rc, rep, out = self.report(vault_import, [str(d), "--state", state] + self.args)
        self.assertEqual(len(rep["results"]), 0, "바뀌지 않은 파일은 읽지도 않는다")
        (d / "s2.md").write_text(src, encoding="utf-8")
        rc, rep, out = self.report(vault_import, [str(d), "--state", state] + self.args)
        self.assertEqual([r["rel"] for r in rep["results"]], ["s2.md"])

    def test_7_sent_from_vault_file_not_duplicated(self):
        """board_send.py 꼴: 볼트 파일(이름 자유, 끝에 id:)을 쓰고 그 내용을 올림 → 내보내기가 <id>.md 를 또 만들지 않는다."""
        d = pathlib.Path(self.tmp.name) / "sent"
        d.mkdir()
        lid = "261105-140000_role__coordinator_424242"
        text = ("---\nfrom: role:coordinator\nto: role:lead\nimpact: low\nid: %s\n---\n\n# 보냄\n\n본문\n" % lid)
        (d / "261105_meta-to-infra_sent.md").write_text(text, encoding="utf-8")
        st, r = self.srv.req("POST", "/v0/letters", token=self.admin, body={
            "id": lid, "from": "role:coordinator", "to": ["role:lead"], "subject": "보냄",
            "body_md": "# 보냄\n\n본문\n", "impact": "low"})
        self.assertIn(st, (200, 201))
        rc, rep, out = self.report(vault_export, [str(d), "--since", str(int(r["cursor"]) - 1)] + self.args)
        self.assertEqual(rep["counts"]["in_vault"], 1, out)
        self.assertEqual(sorted(p.name for p in d.iterdir()), ["261105_meta-to-infra_sent.md"])

    def test_8_phone_letter_visible_to_inbox_py(self):
        """폰 웹처럼 meta 없이 올린 편지도 내보내면 status: open 이라 볼트 inbox.py 가 센다."""
        import shutil
        import subprocess
        st, r = self.srv.req("POST", "/v0/letters", token=self.admin, body={
            "from": "user", "to": ["role:r46"], "subject": "폰에서 부탁", "body_md": "해 줘"})
        self.assertEqual(st, 201)
        v = pathlib.Path(self.tmp.name) / "phone-vault"
        box, tools = v / "_meta" / "handoffs", v / "_meta" / "tools"
        tools.mkdir(parents=True)
        box.mkdir()
        shutil.copy(ROOT / "reference" / "inbox.py", tools / "inbox.py")
        rc, rep, out = self.report(vault_export, [str(box), "--since", str(int(r["cursor"]) - 1)] + self.args)
        self.assertEqual(rep["counts"]["new"], 1, out)
        text = (box / (r["id"].replace(":", "__") + ".md")).read_text(encoding="utf-8")
        self.assertIn("type: handoff\n", text)
        self.assertIn("status: open\n", text)
        res = subprocess.run([sys.executable, str(tools / "inbox.py"), "role:r46"], capture_output=True, text=True)
        self.assertIn(r["id"].replace(":", "__") + ".md", res.stdout)

    def test_9_closed_import_does_not_wake_long_poll(self):
        """닫힌 볼트 편지를 가져오는 순간 긴 폴링 중인 감시가 깨지 않는다(저장·읽음 한 트랜잭션 — ⊕ ack_for).
        (예전에는 저장 → 대기자 알림 → 그 뒤 ack 라, 감시가 acked_at=null 로 받아 깼다 — 검토에서 찾음)"""
        import threading
        tok = self.srv.store.issue_token("role:poller")["token"]
        cur = self.srv.req("GET", "/v0/health")[1]["cursor"]          # 지금 맨 끝부터 기다린다
        got = {}

        def poll():
            got["r"] = self.srv.req("GET", "/v0/boards/role__poller/letters?state=unread&since=%s&wait=4" % cur,
                                    token=tok)
        th = threading.Thread(target=poll)
        th.start()
        import time as _t
        _t.sleep(0.5)
        d = pathlib.Path(self.tmp.name) / "lp"
        d.mkdir()
        src = (ROOT / "reference" / "sample_letter.md").read_text(encoding="utf-8")
        (d / "closed-to-poller.md").write_text(src.replace("to: role:lead", "to: role:poller"), encoding="utf-8")
        rc, rep, out = self.report(vault_import, [str(d), "--ack", "closed"] + self.args)
        self.assertEqual(rep["counts"]["new"], 1, out)
        th.join(10)
        st, page = got["r"]
        self.assertEqual(st, 200)
        self.assertEqual([x["id"] for x in page["letters"]], [], "닫힌 편지로 감시가 깼다")
        self.assertIn("role:poller", rep["results"][0]["acked"])
        # ack_for 는 관리자만
        st, r = self.srv.req("POST", "/v0/letters", token=tok, body={"to": ["role:x"], "subject": "s", "body_md": "b",
                                                                      "ack_for": ["role:x"]})
        self.assertEqual(st, 403)

    def test_a_same_name_in_subfolders_and_value_masking(self):
        """(검토) --recursive 에서 a/note.md·b/note.md 가 둘 다 들어가고, frontmatter 원문은 서버와 같은 범위로만 가린다."""
        d = pathlib.Path(self.tmp.name) / "sub"
        (d / "a").mkdir(parents=True)
        (d / "b").mkdir()
        src = (ROOT / "reference" / "sample_letter.md").read_text(encoding="utf-8")
        (d / "a" / "note.md").write_text(src, encoding="utf-8")
        (d / "b" / "note.md").write_text(src.replace("impact: high", "impact: low"), encoding="utf-8")
        # created 가 없어 원문을 보존하는 꼴 + 키 이름에 token 이 든 평범한 값
        (d / "budget.md").write_text("---\nfrom: role:coordinator\nto: role:r46\ntoken_budget: 20000000\n---\n\n# 예산\n",
                                      encoding="utf-8")
        rc, rep, out = self.report(vault_import, [str(d), "--recursive"] + self.args)
        c = rep["counts"]
        self.assertEqual((c["new"], c["same_id_in_folder"], c["masked"]), (3, 0, 0), out)
        dest = pathlib.Path(self.tmp.name) / "sub-out"
        since = str(min(int(r["cursor"]) for r in rep["results"]) - 1)
        rc, erep, out = self.report(vault_export, [str(dest), "--since", since] + self.args)
        for rel in ("a/note.md", "b/note.md", "budget.md"):
            self.assertEqual((dest / rel).read_bytes(), (d / rel).read_bytes(), rel)

    def test_b_export_state_retries_failed_letter(self):
        """(검토) 쓰지 못한 편지가 있으면 --state 커서가 그 앞에서 멈춰 다음 실행이 다시 시도한다."""
        dest = pathlib.Path(self.tmp.name) / "retry"
        dest.mkdir()
        state = pathlib.Path(self.tmp.name) / "retry-state.json"
        st, r1 = self.srv.req("POST", "/v0/letters", token=self.admin, body={
            "from": "role:coordinator", "to": ["role:r46"], "subject": "하나", "body_md": "1"})
        st, r2 = self.srv.req("POST", "/v0/letters", token=self.admin, body={
            "from": "role:coordinator", "to": ["role:r46"], "subject": "둘", "body_md": "2"})
        since = str(int(r1["cursor"]) - 1)
        blocker = dest / (r1["id"].replace(":", "__") + ".md")
        blocker.mkdir()                                       # 파일 자리에 폴더 → 쓰기 실패
        rc, rep, out = self.report(vault_export, [str(dest), "--since", since, "--state", str(state)] + self.args)
        self.assertEqual(rep["counts"]["error"], 1, out)
        self.assertEqual(json.loads(state.read_text())["cursor"], since)
        blocker.rmdir()
        rc, rep, out = self.report(vault_export, [str(dest), "--state", str(state)] + self.args)
        self.assertEqual(rep["counts"]["error"], 0, out)
        self.assertTrue((dest / (r1["id"].replace(":", "__") + ".md")).is_file())
        self.assertGreaterEqual(int(json.loads(state.read_text())["cursor"]), int(r2["cursor"]))
        # 영영 실패하는 편지는 GIVE_UP 번 뒤 커서를 더 붙잡지 않는다(상태에 남아 보고)
        st, r3 = self.srv.req("POST", "/v0/letters", token=self.admin, body={
            "from": "role:coordinator", "to": ["role:r46"], "subject": "셋", "body_md": "3"})
        (dest / (r3["id"].replace(":", "__") + ".md")).mkdir()
        for i in range(vault_export.GIVE_UP + 1):
            rc, rep, out = self.report(vault_export, [str(dest), "--state", str(state)] + self.args)
        stj = json.loads(state.read_text())
        self.assertGreaterEqual(int(stj["cursor"]), int(r3["cursor"]))
        self.assertGreaterEqual(stj["fails"][r3["id"]], vault_export.GIVE_UP)

    def test_c_moved_file_keeps_id_and_name_clashes(self):
        """(검토 2) id 는 파일 이름에서만 — 볼트에서 archive/ 로 옮겨도 같은 id 라 내보내기가 되살리지 않고
        다시 가져와도 중복. 같은 이름의 **다른** 편지는 어느 경로로 오든 따로 들어간다."""
        d = pathlib.Path(self.tmp.name) / "mv"
        d.mkdir()
        src = (ROOT / "reference" / "sample_letter.md").read_text(encoding="utf-8")
        opened = src.replace("status: done", "status: open")
        (d / "mvx.md").write_text(opened, encoding="utf-8")
        state = str(pathlib.Path(self.tmp.name) / "mv-state.json")
        rc, rep, out = self.report(vault_import, [str(d), "--recursive", "--state", state] + self.args)
        self.assertEqual(rep["counts"]["new"], 1)
        cur = rep["results"][0]["cursor"]
        # 사용자가 닫고 archive/ 로 옮김
        (d / "archive" / "2611").mkdir(parents=True)
        (d / "archive" / "2611" / "mvx.md").write_text(src, encoding="utf-8")
        (d / "mvx.md").unlink()
        rc, erep, out = self.report(vault_export, [str(d), "--since", str(int(cur) - 1)] + self.args)
        self.assertEqual((erep["counts"]["new"], erep["counts"]["in_vault"]), (0, 1), out)
        self.assertFalse((d / "mvx.md").exists(), "옮긴 편지를 맨 위에 되살렸다")
        for extra in ([], ["--state", state]):
            rc, rep, out = self.report(vault_import, [str(d), "--recursive"] + extra + self.args)
            self.assertEqual(rep["counts"]["new"], 0, out)
        # 같은 이름의 다른 편지: 이번 실행 안(하위 폴더), --state 로 나중에, 상태 없이 나중 실행 — 모두 따로 들어간다
        (d / "k").mkdir()
        (d / "clash.md").write_text(opened, encoding="utf-8")
        (d / "k" / "clash.md").write_text(opened.replace("impact: high", "impact: low").replace("확정", "확정 2"),
                                          encoding="utf-8")
        rc, rep, out = self.report(vault_import, [str(d), "--recursive", "--state", state] + self.args)
        self.assertEqual(rep["counts"]["new"], 2, out)
        (d / "k2").mkdir()
        (d / "k2" / "clash.md").write_text(opened.replace("확정", "확정 3"), encoding="utf-8")
        rc, rep, out = self.report(vault_import, [str(d), "--recursive", "--state", state] + self.args)
        self.assertEqual(rep["counts"]["new"], 1, out)
        (d / "k3").mkdir()
        (d / "k3" / "clash.md").write_text(opened.replace("확정", "확정 4"), encoding="utf-8")
        rc, rep, out = self.report(vault_import, [str(d), "--recursive"] + self.args)          # 상태 없이
        self.assertEqual(rep["counts"]["new"], 1, out)
        # 모두 바이트 그대로 되살아난다
        dest = pathlib.Path(self.tmp.name) / "mv-out"
        self.report(vault_export, [str(dest), "--since", str(int(cur) - 1)] + self.args)
        for rel in ("clash.md", "k/clash.md", "k2/clash.md", "k3/clash.md"):
            self.assertEqual((dest / rel).read_bytes(), (d / rel).read_bytes(), rel)

    def test_4_board_origin_letter_exports_server_format(self):
        """게시판에서 처음 쓴 편지(vault_fmt 없음)는 서버 형식 + id 줄로."""
        st, r = self.srv.req("POST", "/v0/letters", token=self.admin, body={
            "from": "role:coordinator", "to": ["role:lead"], "subject": "폰에서",
            "body_md": "본문", "impact": "low", "meta": {"type": "handoff", "status": "open"}})
        self.assertEqual(st, 201)
        st, lt = self.srv.req("GET", "/v0/letters/" + r["id"], token=self.admin)
        rel, text = vaultfmt.render_letter(lt)
        self.assertEqual(rel, r["id"] + ".md")
        self.assertTrue(text.endswith("id: %s\n---\n\n# 폰에서\n\n본문\n" % r["id"]), text)
        # 그 사본을 다시 가져오면 같은 id 라 중복
        d = pathlib.Path(self.tmp.name) / "back"
        d.mkdir()
        (d / rel).write_text(text, encoding="utf-8")
        rc, rep, out = self.report(vault_import, [str(d)] + self.args)
        self.assertEqual(rep["counts"]["duplicate"], 1, out)


if __name__ == "__main__":
    unittest.main()
