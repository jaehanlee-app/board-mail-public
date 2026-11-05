"""볼트 편지 형식 가져오기 → export 왕복 일치 (WP4 바탕)."""
import contextlib
import io
import pathlib
import random
import tempfile
import unittest

from server import letterfmt, vault
from server.store import Store
from server.tests.helpers import LiveServer, ROOT

SAMPLE = (ROOT / "reference" / "sample_letter.md").read_text(encoding="utf-8")
ADMIN = {"admin": True, "address": None}

ADDRS = ["role:coordinator", "role:lead", "proj:server-tools", "proj:client-tools",
         "proj:p29", "role:r46"]


def gen_letter(rng, i, with_id=True):
    """현행 볼트에서 볼 법한 모양을 무작위로 섞는다."""
    frm = rng.choice(ADDRS)
    to = rng.choice([[rng.choice(ADDRS)], ["all"], rng.sample(ADDRS, 2)])
    lines = []
    keys = ["type", "domain", "from", "to", "cc", "for_program", "created", "updated",
            "status", "needs_review", "impact", "program", "role", "tags"]
    if rng.random() < 0.3:
        rng.shuffle(keys)                        # 키 순서가 다른 편지
    for k in keys:
        if k == "from":
            lines.append("from: " + frm)
        elif k == "to":
            if len(to) == 1 and rng.random() < 0.7:
                lines.append("to: " + to[0])
            else:
                lines.append("to: [" + ", ".join(to) + "]")      # 하나라도 [x] 꼴
        elif k == "cc":
            r = rng.random()
            if r < 0.3:
                lines.append("cc: []")
            elif r < 0.7:
                lines.append("cc: [" + ", ".join(rng.sample(ADDRS, rng.randint(1, 2))) + "]")
        elif k == "needs_review":
            lines.append("needs_review: " + rng.choice(["true", "false"]))
        elif k == "impact":
            lines.append("impact: " + rng.choice(["high", "medium", "low"]))
        elif k == "tags":
            if rng.random() < 0.5:
                lines.append("tags: [board-mail, " + rng.choice(["proposal", "p1", "속보"]) + "]")
        elif k in ("created", "updated"):
            lines.append("%s: 2611%02d" % (k, rng.randint(1, 28)))
        elif rng.random() < 0.8:
            lines.append("%s: %s" % (k, rng.choice(["handoff", "meta", "teams", "open", "done",
                                                     "reply", "값 있는 한글"])))
    if rng.random() < 0.1:
        lines.insert(rng.randint(0, len(lines)), "# 주석 줄")
    if with_id:
        lines.append("id: 2611%02d-%06d_%s_%06d" % (rng.randint(1, 28), i,
                                                    frm.replace(":", "__"), rng.randint(0, 999999)))
    body = "# 편지 %d — %s\n\n" % (i, rng.choice(["보고", "요청", "회신"]))
    body += rng.choice(["본문 한 줄.\n", "| 표 | 값 |\n|---|---|\n| a | b |\n",
                        "```python\nprint('x')\n---\n```\n", "> 인용\n\n- 목록\n- 둘\n",
                        "끝에 공백  \n\n\n여러 빈 줄\n"])
    sep = rng.choice(["\n", "\n", "\n", "", "\n\n"])
    text = "---\n" + "\n".join(lines) + "\n---\n" + sep + body
    if rng.random() < 0.1:
        text = text.rstrip("\n")                # 끝 줄바꿈 없음
    r = rng.random()
    if r < 0.1:
        text = text.replace("\n", "\r\n")       # Windows
    elif r < 0.17:                              # 줄 끝이 섞인 파일(일부 줄만 CRLF)
        ls = text.split("\n")
        text = "\n".join(l + ("\r" if rng.random() < 0.3 and j < len(ls) - 1 else "")
                         for j, l in enumerate(ls))
    if rng.random() < 0.05:
        text = "\ufeff" + text                  # BOM
    return text


class RoundTripTest(unittest.TestCase):
    def test_store_round_trip_random(self):
        """무작위 300통: parse → 저장 → export 가 원문(id 포함)과 바이트 단위로 같다."""
        rng = random.Random(261105)
        st = Store(":memory:")
        try:
            for i in range(300):
                text = gen_letter(rng, i)
                data = letterfmt.parse_markdown(text)
                s, created = st.post_letter(data, ADMIN)
                self.assertTrue(created, i)
                md = letterfmt.to_markdown(st.get_letter(s["id"]))
                self.assertEqual(md, text, "편지 %d\n--- 원문\n%r\n--- export\n%r" % (i, text, md))
                # 두 번째 왕복도 같다(export 를 다시 올려도 중복·변형 없음)
                again = letterfmt.parse_markdown(md)
                self.assertEqual(again["id"], s["id"])
                self.assertFalse(st.post_letter(again, ADMIN)[1])
        finally:
            st.close()

    def test_without_id_adds_only_id_line(self):
        rng = random.Random(7)
        st = Store(":memory:")
        try:
            for i in range(100):
                text = gen_letter(rng, i, with_id=False)
                data = letterfmt.parse_markdown(text)
                data["id"] = "x-%d" % i
                s, _ = st.post_letter(data, ADMIN)
                md = letterfmt.to_markdown(st.get_letter(s["id"]))
                # 기대값: frontmatter 끝(닫는 --- 줄 앞)에 id 한 줄만 더해진 원문.
                # 줄 끝은 닫는 --- 줄과 같게.
                bom = text.startswith("\ufeff")
                t = text[1:] if bom else text
                m = __import__("re").match(r"---\r?\n(.*?\r?\n)?(---\r?\n?)", t, __import__("re").S)
                close = m.start(2)
                eol = "\r\n" if t[m.start(2):m.end(2)].endswith("\r\n") else "\n"
                if "\r\n" in t and t.count("\r\n") == t.count("\n"):
                    eol = "\r\n"
                exp = t[:close] + "id: x-%d" % i + eol + t[close:]
                if bom:
                    exp = "\ufeff" + exp
                self.assertEqual(md, exp, i)
        finally:
            st.close()

    def test_masking_keeps_shape(self):
        secret = "ghp_" + "Q" * 36
        text = SAMPLE.replace("회신 대상", "토큰 %s 회신 대상" % secret)
        st = Store(":memory:")
        try:
            data = letterfmt.parse_markdown(text)
            data["id"] = "m-1"
            s, _ = st.post_letter(data, ADMIN)
            md = letterfmt.to_markdown(st.get_letter(s["id"]))
            self.assertNotIn(secret, md)
            self.assertEqual(md.replace("[MASKED]", secret).replace("id: m-1\n", ""), text)
        finally:
            st.close()


class VaultCliTest(unittest.TestCase):
    def setUp(self):
        self.s = LiveServer()
        self.tok = self.s.store.issue_token(admin=True)["token"]
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)
        self.tf = self.d / "admin.tok"
        self.tf.write_text(self.tok)

    def tearDown(self):
        self.s.close()
        self.tmp.cleanup()

    def cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = vault.main(["--url", self.s.base, "--token-file", str(self.tf)] + list(args))
        return rc, out.getvalue()

    def test_import_export_compare(self):
        src = self.d / "vault"
        src.mkdir()
        rng = random.Random(1)
        originals = {}
        for i in range(60):
            text = gen_letter(rng, i, with_id=(i % 3 != 0))
            p = src / ("2611%02d_letter-%03d.md" % (i % 28 + 1, i))
            p.write_bytes(text.encode("utf-8"))
            originals[p.name] = text
        (src / "README.md").write_text("frontmatter 없는 파일", encoding="utf-8")

        rc, out = self.cli("import", str(src))
        self.assertIn("새로 60", out)
        self.assertIn("실패 1", out)                 # README.md
        rc, out = self.cli("import", str(src))        # 다시 — id 가 같아 전부 중복
        self.assertIn("새로 0 · 중복 60", out)

        # 원래 볼트 폴더로 export → id 있는 편지는 「같음」, id 없던 편지는 서버가 붙인 id 로 새 파일
        rc, out = self.cli("export", str(src))
        self.assertIn("새로 20 · 같음 40 · 불일치 0", out)

        # 빈 폴더로 export → 60통, 원문과 같다
        dst = self.d / "copy"
        cf = self.d / "cursor"
        rc, out = self.cli("export", str(dst), "--cursor-file", str(cf))
        self.assertEqual(rc, 0)
        self.assertIn("새로 60", out)
        exported = {p.name: p.read_bytes().decode("utf-8") for p in dst.glob("*.md")}
        self.assertEqual(len(exported), 60)
        with_id = [t for t in originals.values() if "\nid: " in t.replace("\r\n", "\n")]
        self.assertEqual(len(with_id), 40)
        for t in with_id:
            self.assertIn(t, exported.values())
        # 이어 받기: 새 편지 없으면 0
        rc, out = self.cli("export", str(dst), "--cursor-file", str(cf))
        self.assertIn("새로 0 · 같음 0", out)
        # 대조: 일치
        rc, out = self.cli("compare", str(dst))
        self.assertEqual(rc, 0, out)
        # 사본 하나를 고치면 불일치로 잡힌다
        victim = sorted(dst.glob("*.md"))[5]
        victim.write_text(victim.read_text(encoding="utf-8") + "고침\n", encoding="utf-8")
        rc, out = self.cli("compare", str(dst))
        self.assertEqual(rc, 1)
        self.assertIn("불일치 1", out)

    def test_write_id(self):
        src = self.d / "v"
        src.mkdir()
        p = src / "a.md"
        p.write_text(SAMPLE, encoding="utf-8")
        rc, out = self.cli("import", str(p), "--write-id")
        self.assertEqual(rc, 0)
        text = p.read_text(encoding="utf-8")
        lid = letterfmt.parse_markdown(text)["id"]
        self.assertRegex(lid, r"^\d{6}-\d{6}_role__coordinator_\d{6}$")
        self.assertEqual(text, SAMPLE.replace("\n---\n\n", "\nid: %s\n---\n\n" % lid, 1))
        rc, out = self.cli("export", str(src))
        self.assertIn("같음 1", out)                  # 파일과 export 가 같다
        rc, out = self.cli("import", str(p), "--write-id")
        self.assertIn("중복 1", out)


if __name__ == "__main__":
    unittest.main()
