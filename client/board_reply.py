#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""답장 단축 — 원 편지의 from/to 를 뒤집어 볼트 형식 편지를 만들고 올린다 (WP2, 세션 B).

원 편지를 서버에서 읽어 to = 원 편지의 보낸 이, (--all 이면) cc = 원 편지의 나머지 수신자,
for_program·impact 는 이어받고, frontmatter 에 `role: reply` · `in_reply_to: <원 id>`,
본문 첫머리에 `회신 대상: [[<원 편지 볼트 이름>]]` 을 단다(현행 손편지 관례).
만든 편지는 <설정폴더>/outbox/<새 id>.md 에 남고(볼트로 옮겨 정본으로), board_send 로 올린다
(같은 기기 수신자 초인종·서버 불통 시 코드 1 폴백도 board_send 와 같다).

쓰는 법:
    python3 client/board_reply.py role:lead <원 id> -m "받았다. 내일까지 처리."
    python3 client/board_reply.py role:lead <원 id> --body-file 답.md --all --done
    echo "본문" | python3 client/board_reply.py role:lead <원 id> -
    python3 client/board_reply.py role:lead <원 id> -m "…" --dry-run    # 만들 편지만 보여 줌
옵션: --ack 원 편지 수신 확인 · --done 원 편지 상태 done · --impact · --subject · --out-dir
종료 코드: board_send 와 같다(0 올림 · 1 서버 불통(편지 파일은 남음) · 2 오류) · 3 원 편지를 못 읽음(서버 불통)
"""
import argparse
import datetime
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import board_common as bc  # noqa: E402
import board_send  # noqa: E402


def short(addr):
    return addr.split(":", 1)[-1]


def compose(me, orig, text, reply_all=False, subject=None, impact=None, lid=None, now=None):
    """원 편지(dict) + 답 본문 → (볼트 형식 마크다운, 새 id, to, cc)."""
    now = now or datetime.datetime.now(bc.KST)
    frm = orig.get("from") or ""
    to = [frm] if frm and frm != me else [a for a in bc.as_list(orig.get("to")) if a != "all"] or [frm]
    cc = []
    if reply_all:
        for a in bc.as_list(orig.get("to")) + bc.as_list(orig.get("cc")):
            if a not in ("all", me) and a not in to and a not in cc:
                cc.append(a)
    osubj = (orig.get("subject") or bc.first_heading(orig.get("body_md", "")) or "").strip()
    osubj = re.sub(r"^[^:]*:\s*회신 — ", "", osubj)          # 회신의 회신 — 「회신 — 회신 — …」 겹침 방지
    subject = subject or f"{short(me)} → {short(to[0])}: 회신 — {osubj}" if osubj else subject or f"{short(me)} → {short(to[0])}: 회신"
    lid = lid or bc.new_letter_id(me, now)
    ymd = f"{now:%y%m%d}"
    lines = ["---", "type: handoff", f"from: {me}", f"to: {to[0] if len(to) == 1 else '[' + ', '.join(to) + ']'}"]
    if cc:
        lines.append(f"cc: [{', '.join(cc)}]")
    if orig.get("for_program"):
        lines.append(f"for_program: {orig['for_program']}")
    lines += [f"created: {ymd}", f"updated: {ymd}", "status: open", "needs_review: false",
              f"impact: {impact or orig.get('impact') or 'low'}", "role: reply",
              f"in_reply_to: {orig.get('id')}", f"id: {lid}", "---", "",
              f"# {subject}", "", f"회신 대상: [[{bc.vault_name(orig.get('id'))[:-3]}]]", "",
              text.rstrip("\n"), ""]
    return "\n".join(lines), lid, to, cc


def main(argv=None):
    ap = argparse.ArgumentParser(description="원 편지에 답장(from/to 뒤집기)")
    ap.add_argument("addr", help="내 주소, 예: role:lead")
    ap.add_argument("id", help="답할 원 편지 id")
    ap.add_argument("body", nargs="?", help="- 면 표준입력에서 본문")
    ap.add_argument("-m", "--message", help="본문 글")
    ap.add_argument("--body-file", help="본문 파일")
    ap.add_argument("--all", action="store_true", help="원 편지의 다른 수신자도 cc 로(전체 답장)")
    ap.add_argument("--subject")
    ap.add_argument("--impact", choices=["low", "medium", "high"])
    ap.add_argument("--ack", action="store_true", help="올린 뒤 원 편지 수신 확인")
    ap.add_argument("--done", action="store_true", help="올린 뒤 원 편지 상태를 done 으로")
    ap.add_argument("--out-dir", help="만든 편지를 둘 폴더(기본 <설정폴더>/outbox) — 볼트 handoffs 폴더를 줘도 된다")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-ring", action="store_true")
    ap.add_argument("--server")
    ap.add_argument("--token")
    a = ap.parse_args(argv)
    bc.utf8_stdio()

    if a.message is not None:
        text = a.message
    elif a.body_file:
        with open(a.body_file, encoding="utf-8") as fh:
            text = fh.read()
    elif a.body == "-":
        text = sys.stdin.read()
    else:
        ap.error("본문이 없다: -m \"…\" · --body-file 파일 · - (표준입력)")
    token = bc.token_for(a.addr, a.token)
    if not token:
        print(f"❌ 토큰 없음 — $BOARD_TOKEN 또는 {os.path.join(bc.config_dir(), 'token')}", file=sys.stderr)
        return 2
    c = bc.Client(a.server, token)
    try:
        orig = c.letter(a.id)
    except bc.Unreachable as e:
        print(f"⚠️ 서버 불통 — 원 편지를 못 읽었다: {e}", file=sys.stderr)
        return 3
    except bc.ApiError as e:
        print(f"❌ 원 편지를 못 읽음({e.status}): {a.id}", file=sys.stderr)
        return 2
    orig = orig.get("letter", orig) if isinstance(orig, dict) else {}

    md, lid, to, cc = compose(a.addr, orig, text, a.all, a.subject, a.impact)
    if a.dry_run:
        print(md, end="")
        return 0
    out = a.out_dir or os.path.join(bc.config_dir(), "outbox")
    os.makedirs(out, exist_ok=True)
    path = os.path.join(out, bc.vault_name(lid))
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(md)
    args = [path] + (["--server", a.server] if a.server else []) + (["--token", a.token] if a.token else [])
    args += ["--no-ring"] if a.no_ring else []
    code = board_send.main(args)
    print(f"   편지 파일: {path}")
    if code == 0:
        try:
            if a.ack:
                c.ack(a.id)
                print(f"👁 원 편지 확인 {a.id}")
            if a.done:
                r = c.set_status(a.id, "done")
                print(f"✔ 원 편지 {a.id}: {r.get('previous', '?')} → done")
        except (bc.Unreachable, bc.ApiError) as e:
            print(f"⚠️ 원 편지 확인·상태 바꾸기 실패: {e}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
