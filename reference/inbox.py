#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""내 앞으로 온 핸드오프를 **하나도 안 빠뜨리고** 찾는다.

소유: role:coordinator  ·  신설 260903
왜: `AGENTS.md` §1.5 의 grep 한 줄이 **세 갈래를 놓쳤다**.
    ① `to: all` 방송 ② `for_program` 이 빈 편지 ③ `to: role:X` 로만 온 것.
    실측 260903 — 배선팀이 자기 앞 결함 보고를 **이틀** 놓쳤고 그사이 호출 4건이 더 죽었다.
    `role:r46` 는 자기 파일을 고치라는 요청을 **우연히** 발견했다.

쓰는 법:  python3 _meta/tools/inbox.py <내 주소> [--days N]
          python3 _meta/tools/inbox.py --audit      # 자기 수신 전수 스캔(볼트 전체)
          python3 _meta/tools/inbox.py --selftest   # 걸러내기 규칙 자기시험
          python3 _meta/tools/inbox.py <내 주소> --direct   # 직접 앞(to·assignee·내 program)만 — 방송·cc 제외

261018 개정 (데스크 발견 — 발간 전 점검이 방송 high 까지 세어 **멈출 필요 없는 발간을 멈췄다**):
  `--direct` 는 **치워야 할 편지만** 본다 — 방송·cc·남 앞 편지의 program 은 뺀다.
  단 **`stop: true` 방송(전원 중지)** 은 센다 — 👁 확인으로도 안 빠지고 **편지가 닫힐 때까지** 센다.
  자동 점검(발간 실행서 · 게이트)은 이 모드를 쓴다. 사람이 아침에 볼 때는 기본 모드(전부).

260930 개정 (배선팀 제안 — 🔴 가 「치울 수 없는 편지」로 차서 새 🔴 가 묻혔다):
  ① **내가 보낸 편지(`from == 내 주소`)는 내 인박스에 안 뜬다.** 보낸 쪽이 할 일은 없다.
  ② **방송·cc 로만 받은 편지는 확인 표시로 내 인박스에서 뺄 수 있다** — 편지 끝에
       ## 👁 확인 — `내 주소` (YYMMDD)
     를 단다. **편지는 열린 채로 남는다**(다른 수신자 몫). `to`·`for_program`·`assignee` 로
     받은 편지는 이 표시로 안 빠진다 — 그건 닫아야 할 편지다.
  예:     python3 _meta/tools/inbox.py proj:p09
          python3 _meta/tools/inbox.py role:coordinator --days 7
반환:     0=묵은 high 없음   1=묵은 high 있음(먼저 처리하라)
"""
import sys, re, pathlib, datetime

VAULT = pathlib.Path(__file__).resolve().parents[2]
BOX = VAULT / "_meta" / "handoffs"
STALE_DAYS = 3          # impact: high 가 이만큼 묵으면 경보


def fm(text):
    m = re.match(r'---\n(.*?)\n---', text, re.S)
    d = {}
    for line in (m.group(1).split("\n") if m else []):
        if ":" in line:
            k, v = line.split(":", 1)
            d[k.strip()] = v.strip().strip("[]")
    return d


def mine(f, addr):
    """이 편지가 내 것인가 — 네 갈래를 전부 본다."""
    stem = addr.split(":", 1)[-1]
    to = f.get("to", "")
    toks = lambda v: {s.strip().strip("'\"") for s in re.split(r'[,\s]+', v) if s.strip()}
    # 260930 — 옛 판은 부분 문자열로 봐서 `proj:xyz` 앞 편지를 `proj:x` 것으로 셌다(변호 자리 지적)
    why = []
    if addr in toks(to) or stem in toks(to):
        why.append("to")
    if to.strip() == "all":
        why.append("방송")                       # ← §1.5 grep 이 놓치던 갈래
    if stem and (addr in toks(f.get("cc", "")) or stem in toks(f.get("cc", ""))):
        why.append("cc")
    if stem and stem == f.get("for_program", "").strip():
        why.append("program")
    if stem and (addr in toks(f.get("assignee", "")) or stem in toks(f.get("assignee", ""))):
        why.append("assignee")                   # 260930 — 전체 주소(`proj:x`)도 인식
    return why


# 한 줄 전체가 정확히 이 모양일 때만 — 인용문(`> ## …`)·코드 울타리 속·날짜 없는 표식은 무효.
# ⚠️ 본문에 이 모양의 줄을 **독립 행으로** 쓰면 그것은 예시가 아니라 확인이다 — 예시는 울타리나 인용으로 감싸라.
ACK = re.compile(r'^## 👁 확인 — `([^`\s]+)` \(\d{6}\)\s*$', re.M)


def acks(text):
    """코드 울타리(```) 밖의 확인 줄만 센다."""
    out, fence = [], None                  # fence = (문자, 길이) — CommonMark 규칙
    for line in text.splitlines():
        m = re.match(r'\s{0,3}(`{3,}|~{3,})', line)
        if m:
            ch, n = m.group(1)[0], len(m.group(1))
            if fence is None:
                fence = (ch, n); continue
            if ch == fence[0] and n >= fence[1] and not line.strip()[n:].strip():
                fence = None; continue
        if fence is None:
            m = ACK.match(line)
            if m: out.append(m.group(1))
    return out
SOFT = {"방송", "cc"}          # 확인 표시로 치울 수 있는 갈래


def visible(f, text, addr):
    """내 인박스에 띄울 갈래. 빈 리스트면 안 띄운다."""
    why = mine(f, addr)
    if f.get("from", "").strip() == addr and not ({"to", "assignee"} & set(why)):
        return []                                  # ① 내가 보낸 편지 — 단 나를 수신·담당으로 지정했으면 뜬다
    soft = set(SOFT)
    to = f.get("to", "").strip()
    if to and "to" not in why:                     # 남 앞 또는 방송(`all`)
        soft.add("program")                        # 남에게 간 편지의 for_program 은 분류일 뿐 (260930)
    if why and set(why) <= soft and addr in acks(text):
        return []                                  # ② 방송·cc 확인 완료
    return why


def direct(f, text, addr):
    """--direct: 내가 처리해야 할 갈래만(to · assignee · 남 앞이 아닌 편지의 program)."""
    why = visible(f, text, addr)
    to = f.get("to", "").strip()
    strong = {"to", "assignee"} & set(why)
    if "방송" in mine(f, addr) and f.get("stop", "").strip().lower() == "true" \
            and f.get("from", "").strip() != addr:
        strong.add("중지")                         # 전원 중지 방송 — 👁 확인으로도 안 빠지고 닫힐 때까지 센다(261018 감사·변호)
    if "program" in why and (not to or "to" in why):
        strong.add("program")
    return sorted(strong)


def selftest():
    a = "proj:x"
    cases = [
        ("직접 수신", {"to": "proj:x", "from": "proj:y"}, "", True),
        ("내가 보낸 방송", {"to": "all", "from": "proj:x"}, "", False),
        ("남의 방송", {"to": "all", "from": "proj:y"}, "", True),
        ("남의 방송 · 확인함", {"to": "all", "from": "proj:y"}, "## 👁 확인 — `proj:x` (260930)", False),
        ("남이 확인한 방송", {"to": "all", "from": "proj:y"}, "## 👁 확인 — `proj:z` (260930)", True),
        ("cc · 확인함", {"to": "proj:y", "cc": "proj:x", "from": "proj:z"}, "## 👁 확인 — `proj:x` (260930)", False),
        ("인용문 속 표식은 무효", {"to": "all", "from": "proj:y"}, "> ## 👁 확인 — `proj:x` (260930)", True),
        ("날짜 없는 표식은 무효", {"to": "all", "from": "proj:y"}, "## 👁 확인 — `proj:x`", True),
        ("코드 예시 속 표식은 무효", {"to": "all", "from": "proj:y"}, "```\n## 👁 확인 — `proj:x` (260930)\n```", True),
        ("복수 확인 · 둘째가 나", {"to": "all", "from": "proj:y"}, "## 👁 확인 — `proj:z` (260930)\n## 👁 확인 — `proj:x` (260930)", False),
        ("~~~ 울타리 속 표식은 무효", {"to": "all", "from": "proj:y"}, "~~~\n## 👁 확인 — `proj:x` (260930)\n~~~", True),
        ("```` 울타리 안 ``` 뒤 표식은 무효", {"to": "all", "from": "proj:y"}, "````\n```\n## 👁 확인 — `proj:x` (260930)\n````", True),
        ("비슷한 이름은 남의 편지", {"to": "proj:xyz", "from": "proj:y"}, "", False),
        ("cc 목록 속 비슷한 이름", {"to": "proj:y", "cc": "proj:xyz, proj:w", "from": "proj:z"}, "", False),
        ("남 앞 편지의 program · 확인함", {"to": "proj:y", "for_program": "x", "from": "proj:z"}, "## 👁 확인 — `proj:x` (260930)", False),
        ("to 빈 program · 확인 무효", {"for_program": "x", "from": "proj:z"}, "## 👁 확인 — `proj:x` (260930)", True),
        ("내가 보내고 나를 담당으로", {"to": "proj:y", "assignee": "x", "from": "proj:x"}, "", True),
        ("담당 전체 주소", {"to": "proj:y", "assignee": "proj:x", "from": "proj:z"}, "", True),
        ("담당 + program · 확인 무효", {"to": "proj:y", "assignee": "proj:x", "for_program": "x", "from": "proj:z"}, "## 👁 확인 — `proj:x` (260930)", True),
        ("방송 + program · 확인함", {"to": "all", "for_program": "x", "from": "proj:z"}, "## 👁 확인 — `proj:x` (260930)", False),
        ("직접 수신 · 확인 표시는 무효", {"to": "proj:x", "from": "proj:y"}, "## 👁 확인 — `proj:x` (260930)", True),
    ]
    dcases = [
        ("direct · 직접 수신", {"to": "proj:x", "from": "proj:y"}, True),
        ("direct · 방송 제외", {"to": "all", "from": "proj:y"}, False),
        ("direct · cc 제외", {"to": "proj:y", "cc": "proj:x", "from": "proj:z"}, False),
        ("direct · 남 앞 program 제외", {"to": "proj:y", "for_program": "x", "from": "proj:z"}, False),
        ("direct · to 빈 program", {"for_program": "x", "from": "proj:z"}, True),
        ("direct · 전원 중지 방송", {"to": "all", "stop": "true", "from": "proj:y"}, True),
        ("direct · 중지 방송 👁 확인해도 센다", {"to": "all", "stop": "true", "from": "proj:y", "_t": "## 👁 확인 — `proj:x` (261018)"}, True),
        ("direct · 담당", {"to": "proj:y", "assignee": "proj:x", "from": "proj:z"}, True),
    ]
    ok = True
    for name, f, expect in dcases:
        got = bool(direct(f, f.get("_t", ""), a))
        print(f"  {'✅' if got == expect else '❌'} {name}: {'센다' if got else '안 센다'}")
        ok &= got == expect
    for name, f, text, expect in cases:
        got = bool(visible(f, text, a))
        print(f"  {'✅' if got == expect else '❌'} {name}: {'뜬다' if got else '안 뜬다'}")
        ok &= got == expect
    return 0 if ok else 2


def audit_self_receipt():
    """🔴 자기 수신 전수 스캔 — **자기 점검이 아니라 남의 것까지 본다.**

    사용자 지적(260903): *"검출기를 만들어도 해당 에이전트가 그걸 안 쓰면 못 잡지 않나?"*
    맞다. **위반한 쪽이 자기를 검사할 리 없다.** 그래서 이 검사는 **볼트 전수**다 —
    누가 돌리든 **전원의 위반이 보인다.** 자기 것만 보는 검사였으면 무용지물이었다.
    """
    hits = []
    for p in sorted(BOX.glob("*.md")):
        t = p.read_text(encoding="utf-8")
        f = fm(t)
        sender = f.get("from", "").strip()
        if not sender or f.get("status") == "open":
            continue
        # 종결 서명: "## ✅ 처리 (`role:x`" / "(`proj:y`, 260903)"
        for m in re.finditer(r'##[^\n]*처리[^\n]*\(`([^`]+)`', t):
            closer = m.group(1).strip()
            if closer == sender:
                hits.append((p.name, sender))
                break
    print(f"🔍 자기 수신 전수 스캔 — 닫힌 편지 전부 검사")
    if not hits:
        print("  🟢 위반 0건")
    else:
        print(f"  🔴 {len(hits)}건 — **보낸 쪽이 자기 편지를 닫았다**")
        for name, who in hits:
            print(f"     {who:<28} {name}")
        print("\n  ⚠️ 편지의 목적은 **일을 넘기는 것**이다. 보낸 쪽이 닫으면 직무 분리가 사라진다.")
    return 1 if hits else 0


def main():
    if "--audit" in sys.argv:
        return audit_self_receipt()
    if "--selftest" in sys.argv:
        return selftest()
    if len(sys.argv) < 2:
        print(__doc__); return 2
    addr = sys.argv[1]
    days = STALE_DAYS
    if "--days" in sys.argv:
        days = int(sys.argv[sys.argv.index("--days") + 1])
    today = datetime.date.today()

    rows, stale, hidden = [], 0, 0
    for p in sorted(BOX.glob("*.md")):
        text = p.read_text(encoding="utf-8")
        f = fm(text)
        if f.get("status") != "open":
            continue
        why = direct(f, text, addr) if "--direct" in sys.argv else visible(f, text, addr)
        if not why:
            hidden += bool(mine(f, addr))
            continue
        created = f.get("created", "")
        age = ""
        if re.fullmatch(r'\d{6}', created):
            try:
                d = datetime.date(2000 + int(created[:2]), int(created[2:4]), int(created[4:]))
                age = (today - d).days
            except ValueError:
                pass
        imp = f.get("impact", "?")
        hot = imp == "high" and isinstance(age, int) and age >= days
        stale += hot
        rows.append((hot, age if age != "" else 999, imp, "+".join(why), p.name))

    rows.sort(key=lambda r: (not r[0], -r[1]))
    print(f"📬 {addr} 앞 열린 핸드오프 {len(rows)}통"
          + (f"  ·  🔴 {days}일 넘은 high {stale}통" if stale else "  ·  🟢 묵은 high 없음"))
    if hidden:
        print(f"   ({'방송·cc·남 앞 편지·내가 보낸 편지·👁 확인한 편지' if '--direct' in sys.argv else '내가 보냈거나 👁 확인한 편지'} {hidden}통은 뺐다)")
    for hot, age, imp, why, name in rows:
        mark = "🔴" if hot else ("  " if imp != "high" else "🟠")
        print(f" {mark} {str(age)+'일':>5}  {imp:<6} [{why:<16}] {name}")
    if stale:
        print(f"\n🔴 **위 {stale}통을 먼저 처리하라** — 지금 하는 일보다 먼저다.")
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())
