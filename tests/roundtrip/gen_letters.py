#!/usr/bin/env python3
"""합성 볼트 편지 생성기 — 왕복(import→export) 시험용 (세션 H).

    python3 tests/roundtrip/gen_letters.py OUT_DIR [--n 240] [--seed 261105]

같은 seed 면 같은 바이트가 나온다. 실제 볼트에서 보이는 꼴과 거친 꼴을 섞는다:
서버 형식 그대로(sample_letter 꼴) · impact/needs_review 순서 바뀜 · to 여럿 · 방송 all ·
all 과 다른 주소 섞임 · cc 없음/빈 목록/스칼라 · 접두어 없는 주소 · to 빈 편지(for_program 만 /
아무것도 없음) · 끝에 id 줄 · 중간에 id 줄 · 한글 파일 이름 · 하위 폴더 · 끝 줄바꿈 없음 ·
닫는 줄 뒤 빈 줄 없음/여럿 · 줄 끝 공백 · CRLF · 본문 속 `---`·코드 울타리·👁 확인 줄 ·
impact 이상값 · from 접두어 없음 · 따옴표 값 · `[a,b]` 붙여 쓴 목록 · 한글 키 · 들여 쓴 여러 줄 값 ·
created 없음 · 큰 본문.
"""
import argparse
import pathlib
import random

ROLES = ["meta", "team-infra", "team-policy", "news", "desk", "logging", "wiring", "secrets",
         "security-audit", "team-sidebiz", "resource-dev1", "resource-dev2"]
PROJS = ["board-server", "board-client", "board-web", "agent-console", "multivendor-wiring",
         "vault-sync", "fanout", "ladder", "daily-brief", "inbox-tools"]
ADDRS = ["role:" + r for r in ROLES] + ["proj:" + p for p in PROJS]
TYPES = ["handoff", "report", "request", "reply", "notice", "spec"]
DOMAINS = ["meta", "infra", "policy", "news", "teams"]
PROGRAMS = ["teams", "board-mail", "news", "infra", ""]
WORDS = ("게시판 편지 전달 지연 측정 서버 재시작 백업 복원 토큰 발급 감시 재장전 폴백 볼트 사본 대조 "
         "확인 처리 승인 요청 회신 방송 시범 전환 직원 기기 맥미니 폰 알림 순서 기록 정본").split()
KINDS = ["canonical", "user_order", "multi_to", "broadcast", "broadcast_mixed", "cc_none", "cc_empty",
         "cc_scalar", "stem", "to_empty_prog", "to_empty_none", "id_end", "id_mid", "korean_name",
         "subdir", "no_final_nl", "no_blank", "many_blank", "trailing_space", "crlf", "body_tricky",
         "bad_impact", "from_stem", "quoted", "tight_list", "korean_key", "multiline_value",
         "no_created", "big_body", "canonical", "canonical", "user_order"]


def sentence(r, n=None):
    return " ".join(r.choice(WORDS) for _ in range(n or r.randint(4, 14))) + "."


def body(r, kind, subj):
    lines = ["# " + subj, ""]
    for _ in range(r.randint(1, 4)):
        lines.append(sentence(r))
        lines.append("")
    if r.random() < 0.4:
        lines += ["| 항목 | 값 |", "|---|---|", "| 지연 | %d초 |" % r.randint(1, 90), ""]
    if r.random() < 0.3:
        lines += ["- [ ] " + sentence(r, 3), "- [x] " + sentence(r, 3), ""]
    if r.random() < 0.25:
        lines += ["> 처리 (role:%s %s): %s" % (r.choice(ROLES), "2611%02d" % r.randint(1, 28),
                                              sentence(r, 5)), ""]
    if kind == "body_tricky":
        lines += ["---", "type: 가짜 frontmatter 아님", "---", "", "```", "## 👁 확인 — `proj:x` (261105)",
                  "```", "", "## 👁 확인 — `%s` (261105)" % r.choice(ADDRS), "",
                  "이모지 📬🔴🟢 · 탭\t· 백슬래시 \\n · \"따옴표\" 'ㅎ'", ""]
    if kind == "big_body":
        for i in range(400):
            lines.append("%04d %s" % (i, sentence(r)))
        lines.append("")
    return "\n".join(lines)


def letter(r, i):
    kind = KINDS[i % len(KINDS)]
    frm = r.choice(ADDRS)
    others = [a for a in ADDRS if a != frm]
    to = [r.choice(others)]
    cc = r.sample(others, r.randint(0, 2))
    cc = [c for c in cc if c not in to]
    day = "2610%02d" % r.randint(1, 31) if r.random() < 0.5 else "2611%02d" % r.randint(1, 5)
    upd = day if r.random() < 0.7 else "2611%02d" % r.randint(1, 5)
    impact = r.choice(["high", "medium", "low", "low", ""])
    status = r.choice(["open", "open", "done", "closed"])
    needs = r.choice(["false", "true", "false"])
    program = r.choice(PROGRAMS)
    fprog = r.choice(PROGRAMS)
    subj = "%s → %s: %s" % (frm.split(":")[1], to[0].split(":")[1], sentence(r, r.randint(2, 6))[:-1])
    lid = None

    if kind == "multi_to":
        to = r.sample(others, r.randint(2, 4))
        cc = [c for c in cc if c not in to]
    if kind in ("broadcast", "broadcast_mixed"):
        to = ["all"] if kind == "broadcast" else ["all", r.choice(others)]
    if kind == "stem":
        to = [r.choice(others).split(":")[1]]
    if kind in ("to_empty_prog", "to_empty_none"):
        to = []
        fprog = r.choice(ROLES) if kind == "to_empty_prog" else ""

    def addrs(v):
        return v[0] if len(v) == 1 else "[" + ", ".join(v) + "]"

    fm = [("type", r.choice(TYPES)), ("domain", r.choice(DOMAINS)), ("from", frm), ("to", addrs(to) if to else "")]
    if cc or kind == "cc_empty":
        fm.append(("cc", "[" + ", ".join(cc) + "]"))
    if kind == "cc_scalar":
        fm = [kv for kv in fm if kv[0] != "cc"] + [("cc", r.choice(others))]
    if kind == "cc_none":
        fm = [kv for kv in fm if kv[0] != "cc"]
    if fprog:
        fm.append(("for_program", fprog))
    fm += [("created", day), ("updated", upd), ("status", status)]
    if kind == "user_order":
        fm += [("impact", impact or "low"), ("needs_review", needs)]
    else:
        fm += [("needs_review", needs)]
        if impact:
            fm.append(("impact", impact))
    if program:
        fm.append(("program", program))
    if r.random() < 0.3:
        fm.append(("role", r.choice(["reply", "request", "report"])))
    if r.random() < 0.15:
        fm.append(("tags", "[board-mail, %s]" % r.choice(["p1", "p2", "proposal"])))
    if r.random() < 0.1:
        fm.append(("stop", "true"))
    if r.random() < 0.1:
        fm.append(("assignee", r.choice(ADDRS)))

    if kind == "broadcast" and not fm[3][1]:
        pass
    if kind == "bad_impact":
        fm = [kv for kv in fm if kv[0] != "impact"] + [("impact", "critical")]
    if kind == "from_stem":
        fm[2] = ("from", frm.split(":")[1])
    if kind == "quoted":
        fm.append(("note", "'따옴표: 값'"))
        fm[1] = ("domain", '"%s"' % fm[1][1])
    if kind == "korean_key":
        fm.append(("담당", "인프라 팀"))
    if kind == "no_created":
        fm = [kv for kv in fm if kv[0] not in ("created", "updated")]

    stamp = "%s-%02d%02d%02d" % (day, r.randint(0, 23), r.randint(0, 59), r.randint(0, 59))
    slug = "%s-to-%s_%s" % (frm.split(":")[1], (to[0] if to else "nobody").split(":")[-1],
                            r.choice(["board", "backup", "pilot", "token", "watch", "report"]))
    name = "%s_%s_%03d.md" % (day, slug, i)
    if kind in ("id_end", "id_mid"):
        lid = "%s_%s_%06d" % (stamp, frm.replace(":", "__"), r.randint(0, 999999))
        if kind == "id_end":
            fm.append(("id", lid))
        else:
            fm.insert(4, ("id", lid))
    if kind == "korean_name":
        name = "%s_%s에게_게시판_편지_%03d.md" % (day, to[0].split(":")[-1] if to else "누구", i)

    if kind == "tight_list":
        lines = ["%s: %s" % (k, v.replace(", ", ",")) for k, v in fm]
    else:
        lines = ["%s: %s" % kv for kv in fm]
    if kind == "multiline_value":
        lines.insert(5, "summary: >")
        lines.insert(6, "  여러 줄 값 " + sentence(r, 3))
        lines.insert(7, "  둘째 줄 " + sentence(r, 3))
    if kind == "trailing_space":
        lines = [ln + ("  " if j % 3 == 0 else "") for j, ln in enumerate(lines)]

    b = body(r, kind, subj)
    sep = "\n"
    if kind == "no_blank":
        sep = ""
    if kind == "many_blank":
        sep = "\n\n\n"
    text = "---\n" + "\n".join(lines) + "\n---\n" + sep + b
    if kind == "no_final_nl":
        text = text.rstrip("\n")
    if kind == "crlf":
        text = text.replace("\n", "\r\n")
    rel = name if kind != "subdir" else "archive/2610/" + name
    return rel, text, kind


def generate(out, n=240, seed=261105):
    """OUT 에 n통을 쓰고 [(상대경로, 종류)] 를 돌려준다."""
    out = pathlib.Path(out)
    r = random.Random(seed)
    made = []
    for i in range(n):
        rel, text, kind = letter(r, i)
        p = out / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        made.append((rel, kind))
    return made


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--n", type=int, default=240)
    ap.add_argument("--seed", type=int, default=261105)
    a = ap.parse_args()
    made = generate(a.out, a.n, a.seed)
    print("%d통 → %s" % (len(made), a.out))


if __name__ == "__main__":
    main()
