#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""편지 올리기 — frontmatter 마크다운(볼트 편지 형식) → POST /v0/letters (WP2, 세션 B).

frontmatter 에서 읽는 것: from · to · cc · subject · impact · for_program · id
    subject 가 없으면 본문 첫 `# 제목` 줄을 쓴다. body_md 는 frontmatter 뒤 전부.
    나머지 필드(type·status·needs_review 등)는 --with-meta 일 때만 `meta` 로 보낸다(API v0 밖 필드).

멱등: frontmatter 에 `id:` 가 없으면 `YYMMDD-HHMMSS_<from>_<6자리>` 를 만들어 **보내기 전에**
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
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import board_common as bc  # noqa: E402

KNOWN = {"id", "from", "to", "cc", "subject", "impact", "for_program", "title"}


def build(text, with_meta=False):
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
        letter["id"] = bc.normalize_id(fm["id"])     # 옛 `role:coordinator` 꼴 id → `role__coordinator`
    meta = {k: v for k, v in fm.items() if k not in KNOWN}
    if meta and with_meta:
        letter["meta"] = meta
    return letter, fm, body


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


def fix_id(path, text, old, new):
    """frontmatter 의 `id: <old>` 줄을 `id: <new>` 로 — 볼트 사본(WP4)과 같은 id 를 지키려고."""
    import re
    m = bc.FM.match(text)
    head = re.sub(r"(?m)^(id:[ \t]*)['\"]?" + re.escape(old) + r"['\"]?[ \t]*$",
                  lambda mm: mm.group(1) + new, text[: m.end()], count=1)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(head + text[m.end():])
    os.replace(tmp, path)


def main(argv=None):
    ap = argparse.ArgumentParser(description="frontmatter 마크다운 편지를 게시판에 올린다")
    ap.add_argument("file", help="편지 .md 경로, - 면 표준입력")
    ap.add_argument("--server")
    ap.add_argument("--token")
    ap.add_argument("--dry-run", action="store_true", help="보내지 않고 JSON 만 출력")
    ap.add_argument("--with-meta", action="store_true", help="나머지 frontmatter 를 meta 로 함께 보낸다")
    ap.add_argument("--no-write-id", action="store_true", help="만든 id 를 파일에 적지 않는다")
    a = ap.parse_args(argv)
    bc.utf8_stdio()

    if a.file == "-":
        text = sys.stdin.read()
    else:
        with open(a.file, encoding="utf-8", newline="") as fh:
            text = fh.read()
    try:
        letter, fm, _ = build(text, a.with_meta)
    except ValueError as e:
        print(f"❌ 편지 오류: {e}", file=sys.stderr)
        return 2

    if "id" in letter and letter["id"] != fm.get("id"):
        print(f"↺ id 의 `:` 를 `__` 로 바꿨다: {fm['id']} → {letter['id']}", file=sys.stderr)
        if a.file != "-" and not a.no_write_id and not a.dry_run:
            fix_id(a.file, text, fm["id"], letter["id"])
    if "id" not in letter:
        letter["id"] = bc.new_letter_id(letter["from"])
        if a.file != "-" and not a.no_write_id and not a.dry_run:
            write_id(a.file, text, letter["id"])

    if a.dry_run:
        print(json.dumps(letter, ensure_ascii=False, indent=1))
        return 0

    token = bc.token_for(letter["from"], a.token)
    if not token:
        print(f"❌ 토큰 없음 — $BOARD_TOKEN 또는 {os.path.join(bc.config_dir(), 'token')}", file=sys.stderr)
        return 2
    c = bc.Client(a.server, token)
    try:
        r = c.post(letter)
    except bc.Unreachable as e:
        print(f"⚠️ 서버 불통: {e}\n   볼트 편지로 보내라(폴백). 같은 id 로 나중에 다시 올려도 중복되지 않는다: {letter['id']}",
              file=sys.stderr)
        return 1
    except bc.ApiError as e:
        if e.status == 409:                               # 이미 있음 = 멱등 성공
            print(f"✅ 이미 올라가 있음 (중복 무시) {letter['id']}")
            return 0
        if e.status in (401, 403):
            why = "토큰이 틀렸거나 폐기됐다" if e.status == 401 else f"이 토큰으로는 from={letter['from']} 로 보낼 수 없다"
            print(f"❌ 인증 거절({e.status}) — {why}", file=sys.stderr)
            return 2
        print(f"❌ 서버 거절: {e}", file=sys.stderr)
        return 2
    r = r if isinstance(r, dict) else {}
    dup = " (중복 무시)" if r.get("duplicate") else ""
    masked = f" · 비밀 {r['masked_count']}건 가림" if r.get("masked_count") else ""
    print(f"✅ 올림{dup} {r.get('id', letter['id'])} · {r.get('created_at', '')}{masked}")
    print(f"   → {', '.join(letter['to'])}" + (f" (cc {', '.join(letter['cc'])})" if letter["cc"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
