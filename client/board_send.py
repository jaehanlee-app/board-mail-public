#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""편지 올리기 — frontmatter 마크다운(볼트 편지 형식) → POST /v0/letters (WP2, 세션 B).

frontmatter 에서 읽는 것: from · to · cc · subject · impact · for_program · id
    subject 가 없으면 본문 첫 `# 제목` 줄을 쓴다. body_md 는 frontmatter 뒤 전부.
    나머지 필드(type·status·needs_review 등)는 `meta` 로 보낸다 → 서버 export 가 볼트 원문 + `id:` 로 되살린다.
    (--no-meta 면 뺀다.)

멱등: frontmatter 에 `id:` 가 없으면 **파일 이름에서** id 를 만든다(볼트 가져오기와 같은 규칙 `board_common.derive_id`)
    — 그래서 가져오기와 board_send 로 같은 파일을 올려도 한 통이다. 표준입력이면 `YYMMDD-HHMMSS_<from>_<6자리>`. 만든 id 는 **보내기 전에**
    파일 frontmatter 에 적어 둔다. 그래서 재전송해도 같은 id → 서버가 중복으로 무시한다.
    볼트 사본(WP4)과도 같은 id 로 대조된다. 파일을 고치기 싫으면 --no-write-id.

토큰: 보내는 쪽(from) 게시판 토큰. $BOARD_TOKEN > <설정폴더>/tokens/<from__> > <설정폴더>/token

쓰는 법:
    python3 client/board_send.py 편지.md
    python3 client/board_send.py 편지.md --dry-run        # 보낼 JSON 만 보여 준다
    cat 편지.md | python3 client/board_send.py -          # 표준입력 (id 는 적어 둘 곳이 없다)
종료 코드: 0=올림(또는 중복으로 이미 있음)  1=서버 불통  2=편지·설정 오류
"""
import argparse
import csv
import difflib
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import board_common as bc  # noqa: E402

KNOWN = {"id", "from", "to", "cc", "subject", "impact", "for_program", "title"}


REPLY_OF = re.compile(r"^회신 대상:\s*\[\[([^\]|#]+?)(?:\.md)?(?:[|#][^\]]*)?\]\]", re.M)


def build(text, with_meta=True):
    """마크다운 → (API 본문, frontmatter, 본문). 필수 필드가 없으면 ValueError."""
    fm, body = bc.parse_frontmatter(text)
    if not fm:
        raise ValueError("frontmatter(--- … ---)가 없다")
    sender = (fm.get("from") or "").strip() if isinstance(fm.get("from"), str) else ""
    to = bc.as_list(fm.get("to"))
    if not sender:
        raise ValueError("from 이 없다")
    if not to:
        raise ValueError("to 가 없다")
    subject = fm.get("subject") or fm.get("title") or bc.first_heading(body)
    letter = {
        "from": sender,
        "to": to,
        "cc": bc.as_list(fm.get("cc")),
        "subject": subject if isinstance(subject, str) else " ".join(subject),
        "body_md": body.lstrip("\r\n"),
        "impact": fm.get("impact") or "",
        "for_program": fm.get("for_program") or "",
    }
    if fm.get("id"):
        letter["id"] = fm["id"]
    irt = fm.get("in_reply_to") if isinstance(fm.get("in_reply_to"), str) else ""
    if irt:
        letter["in_reply_to"] = irt
    else:
        m = REPLY_OF.search("\n".join(letter["body_md"].splitlines()[:12]))   # 본문 첫머리 「회신 대상: [[원 편지 id]]」 관례(board_reply)
        if m:
            letter["in_reply_to"] = m.group(1).strip()
            letter["_auto_irt"] = True          # 자동으로 채움 — 서버가 받는 쪽 불일치(409)로 거절하면 빼고 다시 보낸다
    meta = {k: v for k, v in fm.items() if k not in KNOWN}
    if with_meta:
        shape = raw_shape(text)
        if shape:
            letter["body_md"] = shape.pop("body")
            meta["_fm"] = shape            # 서버 export 가 원문 모양 그대로 되살린다(API.md meta._fm)
        letter["meta"] = meta
    return letter, fm, body


def raw_shape(text):
    """API.md `meta._fm`: frontmatter 원문(text)·닫는 --- 뒤 빈 줄(sep)·끝 줄바꿈(eof_nl)·CRLF.
    이걸 주면 키 순서·주석·`cc: []`·CRLF 가 어떻든 export == 원문(+ 없던 `id:` 한 줄)."""
    crlf = "\r\n" in text
    t = text.replace("\r\n", "\n").lstrip("\ufeff")
    m = re.match(r"---\n(.*?\n)?---(\n|$)", t, re.S)
    if not m:
        return None
    rest = t[m.end():]
    body = rest.lstrip("\n")
    shape = {"text": m.group(1) or "", "sep": rest[: len(rest) - len(body)], "body": body}
    if body and not body.endswith("\n"):
        shape["eof_nl"] = False
    if crlf:
        shape["crlf"] = True
    return shape


def write_id(path, text, lid):
    """frontmatter 맨 끝(닫는 --- 바로 앞)에 `id: …` 한 줄을 넣는다. 나머지는 바이트 그대로."""
    m = bc.FM.match(text)
    nl = "\r\n" if "\r\n" in text[: m.end()] else "\n"
    end = m.start(1) + len(m.group(1))
    new = text[:end] + f"{nl}id: {lid}" + text[end:]
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(new)
    os.replace(tmp, path)


def ring(a, letter, name):
    """같은 기기에서 감시 중인 수신자에게 `확인하라 — <name>` 초인종. 방송(all)은 이 기기 감시 전원."""
    if a.no_ring:
        return
    rcpts = letter["to"] + letter["cc"]
    if "all" in rcpts:
        rcpts = [b for b in bc.bell_boards() if b != letter["from"]]
    rung = [r for r in dict.fromkeys(rcpts) if r != letter["from"] and bc.ring(r, name, key=letter["id"])]
    if rung:
        print(f"🔔 같은 기기 초인종: {', '.join(rung)}", file=sys.stderr)


HINTS_409 = {
    "id_conflict": "같은 id 를 다른 from 이 이미 썼다 — id 를 바꾸거나 frontmatter 의 id 줄을 빼라",
    "reply_target_mismatch": "in_reply_to 를 빼거나, 원 편지의 수신자(원 발신자 포함)에게만 답하라 — id 를 바꿔도 소용없다",
}


def known_addresses():
    """보낼 수 있는 주소 집합 — 이 기기에 명단 CSV(`<설정폴더>/roster.csv`, 맥미니)가 있을 때만 만든다(없으면 None = 검사 안 함, 서버가 거른다).
    명단 ∪ 이 기기 토큰 폴더에 있는 주소 ∪ 방송 `all`. 명단이 권위다: 새 주소는 명단·토큰을 받아야 보낼 수 있다."""
    path = os.path.join(bc.config_dir(), "roster.csv")
    try:
        with open(path, encoding="utf-8-sig", newline="") as fh:
            rows = [ln for ln in fh if ln.strip() and not ln.lstrip().startswith("#")]
    except OSError:
        return None
    known = {"all"}
    for r in csv.reader(rows):
        if r and r[0].strip() and r[0].strip() != "address":
            known.add(r[0].strip())
    try:
        for n in os.listdir(os.path.join(bc.config_dir(), "tokens")):
            if "__" in n:
                known.add(n.replace("__", ":", 1))
    except OSError:
        pass
    return known


def unknown_recipients(letter, known=None):
    """letter 의 to·cc 중 모르는 주소 → [(주소, [가까운 후보 1~3개])]. 검사 불가(known 없음)면 []."""
    known = known_addresses() if known is None else known
    if not known:
        return []
    bad, seen = [], set()
    for ad in list(letter.get("to") or []) + list(letter.get("cc") or []):
        if ad not in known and ad not in seen:
            seen.add(ad)
            bad.append((ad, difflib.get_close_matches(ad, sorted(known), n=3, cutoff=0.6)))
    return bad


def explain_unknown(bad):
    lines = ["❌ 없는 주소로는 보내지 않는다 — 편지가 아무에게도 안 닿고 묻힌다(261219 사고)"]
    for ad, cands in bad:
        lines.append(f"   · {ad}  →  " + ("혹시: " + ", ".join(cands) if cands else "가까운 주소 없음 — 주소 철자를 확인하라"))
    lines.append("   (새 주소라면 명단·토큰 배정이 먼저다 — 팀장·mailroom 에 요청)")
    return "\n".join(lines)


def explain_409(body, letter):
    """409 는 id_conflict 말고도 reply_target_mismatch 등이 있다 — 서버가 준 코드·문구를 그대로 보이고 코드별 안내를 덧붙인다."""
    try:
        d = json.loads(body)
        code, msg = d.get("error") or "", d.get("message") or ""
    except (TypeError, ValueError, AttributeError):
        code, msg = "", str(body)[:300]
    out = f"❌ 서버 거절(409 {code or '?'}): {msg or '(서버가 문구를 안 줬다)'}\n   id: {letter['id']}"
    if code in HINTS_409:
        out += f"\n   → {HINTS_409[code]}"
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="frontmatter 마크다운 편지를 게시판에 올린다")
    ap.add_argument("file", help="편지 .md 경로, - 면 표준입력")
    ap.add_argument("--server")
    ap.add_argument("--token")
    ap.add_argument("--dry-run", action="store_true", help="보내지 않고 JSON 만 출력")
    ap.add_argument("--no-meta", action="store_true", help="나머지 frontmatter 를 meta 로 보내지 않는다")
    ap.add_argument("--no-ring", action="store_true", help="같은 기기 초인종을 누르지 않는다")
    ap.add_argument("--no-write-id", action="store_true", help="만든 id 를 파일에 적지 않는다")
    a = ap.parse_args(argv)
    bc.utf8_stdio()

    if a.file == "-":
        text = sys.stdin.read()
    else:
        try:
            with open(a.file, encoding="utf-8", newline="") as fh:
                text = fh.read()
        except (OSError, UnicodeDecodeError) as e:
            print(f"❌ 편지 파일을 읽을 수 없다: {e}", file=sys.stderr)   # 코드 2 — 1(서버 불통)로 오판하지 않게
            return 2
    try:
        letter, fm, _ = build(text, not a.no_meta)
    except ValueError as e:
        print(f"❌ 편지 오류: {e}", file=sys.stderr)
        return 2

    auto_irt = letter.pop("_auto_irt", False)
    if "id" not in letter:
        letter["id"] = bc.derive_id(a.file) if a.file != "-" else bc.new_letter_id(letter["from"])
        if a.file != "-" and not a.no_write_id and not a.dry_run:
            write_id(a.file, text, letter["id"])

    bad = unknown_recipients(letter)
    if bad:
        print(explain_unknown(bad), file=sys.stderr)
        return 2

    if a.dry_run:
        print(json.dumps(letter, ensure_ascii=False, indent=1))
        return 0

    token = bc.token_for(letter["from"], a.token)
    if not token:
        print(f"❌ 토큰 없음 — $BOARD_TOKEN 또는 {os.path.join(bc.config_dir(), 'token')}", file=sys.stderr)
        return 2
    c = bc.Client(a.server, token)
    try:
        try:
            r = c.post(letter)
        except bc.ApiError as e0:
            # 본문 관례에서 자동으로 채운 in_reply_to 가 「받는 쪽에 원 발신자 없음」(409)으로 거절되면, 회신이 아니라 제3자에게 쓴 편지다 — 빼고 다시 보낸다
            if auto_irt and e0.status == 409 and "reply_target_mismatch" in str(e0.body):
                letter.pop("in_reply_to", None)
                r = c.post(letter)
            else:
                raise
    except bc.Unreachable as e:
        print(f"⚠️ 서버 불통: {e}\n   볼트 편지로 보내라(폴백). 같은 id 로 나중에 다시 올려도 중복되지 않는다: {letter['id']}",
              file=sys.stderr)
        # 같은 기기 수신자에게는 볼트 파일 이름으로 초인종(현행과 같은 문구)
        name = os.path.basename(a.file) if a.file != "-" else f"{letter['id']}.md"
        ring(a, letter, name)
        return 1
    except bc.ApiError as e:
        if e.status == 413:
            print(f"❌ 편지가 너무 크다(413) — 본문은 UTF-8 1MB 까지(API v1). 나눠 보내거나 첨부는 볼트 링크로: {letter['id']}",
                  file=sys.stderr)
        elif e.status == 409:
            print(explain_409(e.body, letter), file=sys.stderr)
        elif e.status == 400 and "unknown_recipient" in str(e.body):
            print(f"❌ 서버가 없는 받는 주소로 거절했다(unknown_recipient): {e.body}", file=sys.stderr)
        else:
            print(f"❌ 서버 거절: {e}", file=sys.stderr)
        return 2
    r = r if isinstance(r, dict) else {}
    ring(a, letter, f"{r.get('id', letter['id'])}.md")
    dup = " (중복 무시)" if r.get("duplicate") else ""
    masked = f" · 비밀 {r['masked_count']}건 가림" if r.get("masked_count") else ""
    print(f"✅ 올림{dup} {r.get('id', letter['id'])} · {r.get('created_at', '')}{masked}")
    print(f"   → {', '.join(letter['to'])}" + (f" (cc {', '.join(letter['cc'])})" if letter["cc"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
