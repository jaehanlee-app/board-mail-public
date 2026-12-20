#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""게시판 편지함 — 내 앞 열린(안 읽은) 편지 목록 + 수신 확인(ack) (WP2, 세션 B).

현행 `inbox.py <주소>` 의 게시판판. 목록은 to·cc·방송(all) 전부(서버가 걸러 준다).
ack 는 「읽었다」 표시이자 지연 측정의 끝점이다 — 편지를 **실제로 읽은 뒤** 찍어라.

쓰는 법:
    python3 client/board_inbox.py role:coordinator                 # 열린 편지 목록 (inbox.py 꼴)
    python3 client/board_inbox.py role:coordinator --direct -l     # 치워야 할 것만, 제목까지
    python3 client/board_inbox.py role:coordinator --show <id>     # 한 통 읽기(본문)
    python3 client/board_inbox.py role:coordinator --read          # 열린 편지 전부 본문까지 출력
    python3 client/board_inbox.py role:coordinator --ack <id> [<id> ...]
    python3 client/board_inbox.py role:coordinator --read --ack-all   # 전부 읽고 전부 확인
    python3 client/board_inbox.py role:coordinator --json          # 기계용
    python3 client/board_inbox.py role:coordinator --from role:lead --since 3d     # 거르기
    python3 client/board_inbox.py role:coordinator --status done --all                   # 처리 끝난 것까지
    python3 client/board_inbox.py role:coordinator --done <id> [<id> …]                  # 상태를 done 으로
출력 꼴은 현행 `inbox.py` 와 같다(머리줄·` 🟠   0일  high   [to              ] <id>.md`·묵은 high 경보).
    파일명 자리는 `<id>.md` — 서버 export 의 볼트 사본 이름이라 inbox_watch.py 의 파일명 규칙에도 걸린다.
    보낸 이·제목은 -l. 👁 확인(ack)한 편지는 서버가 빼 준다.

종료 코드: 0=묵은 high 없음  1=--days 넘은 high 있음(먼저 처리하라)  2=설정 오류  3=서버 불통
    (inbox.py 와 같은 뜻)
"""
import argparse
import datetime
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import board_common as bc  # noqa: E402


ADDR_CTX = {}      # --show/목록이 읽는 내 주소(라벨은 받는 주소마다 다르다)


def show(l):
    to = ", ".join(bc.as_list(l.get("to")))
    cc = ", ".join(bc.as_list(l.get("cc")))
    print("─" * 60)
    print(f"id      : {l.get('id')}")
    print(f"from    : {l.get('from')}   →   to: {to}" + (f"   cc: {cc}" if cc else ""))
    print(f"subject : {l.get('subject', '')}")
    print(f"impact  : {l.get('impact', '')}   for_program: {l.get('for_program', '')}   "
          f"created: {l.get('created_at', '')}")
    lab = bc.chain_label(l, ADDR_CTX.get("addr"))
    if lab:
        print(f"지휘계통 : {lab}")
        if lab.startswith("부적합"):
            print(bc.CHAIN_WARN)
    print()
    print((l.get("body_md") or "").rstrip())
    print()


# ── inbox.py 와 같은 꼴 ───────────────────────────────────────────────────────
WHY = {"to": "to", "cc": "cc", "all": "방송"}     # 서버 갈래 → inbox.py 갈래 이름


def why_of(l, addr):
    """inbox.py visible() 의 갈래 이름. 서버가 준 why(to/cc/all)에 program 을 더한다."""
    why = [WHY.get(w, w) for w in (l.get("why") or [])]
    if not why:                                   # why 를 안 주는 서버면 직접 계산
        stem = addr.split(":", 1)[-1]
        to, cc = bc.as_list(l.get("to")), bc.as_list(l.get("cc"))
        if addr in to or stem in to:
            why.append("to")
        if "all" in to:
            why.append("방송")
        if addr in cc or stem in cc:
            why.append("cc")
    stem = addr.split(":", 1)[-1]
    if stem and (l.get("for_program") or "").strip() == stem:
        why.append("program")
    return why


def direct_why(l, addr):
    """inbox.py --direct: to · 담당 · 전원 중지 방송만. 남 앞 편지의 program 은 분류일 뿐."""
    why = why_of(l, addr)
    strong = [w for w in why if w == "to"]
    meta = l.get("meta") or {}
    if "방송" in why and str(meta.get("stop", "")).strip().lower() == "true":
        strong.append("중지")
    assignee = bc.as_list(meta.get("assignee"))
    if addr in assignee or addr.split(":", 1)[-1] in assignee:
        strong.append("assignee")
    if "program" in why and "to" in why:
        strong.append("program")
    return sorted(strong)


def age_days(l, today=None):
    """inbox.py 와 같이 frontmatter `created: YYMMDD` 를 먼저, 없으면 서버 created_at."""
    today = today or datetime.datetime.now(bc.KST).date()
    created = str((l.get("meta") or {}).get("created", "")).strip()
    if re.fullmatch(r"\d{6}", created):
        try:
            return (today - datetime.date(2000 + int(created[:2]), int(created[2:4]), int(created[4:]))).days
        except ValueError:
            pass
    t = bc.parse_time(l.get("created_at"))
    if t is None:
        return ""
    return (today - t.astimezone(bc.KST).date()).days


def letter_status(l):
    """편지 상태 — 서버 v1 의 status 필드(상태 변경 API 반영)를 먼저, 없으면 frontmatter meta.status, 없으면 open."""
    st = l.get("status")
    if not st:
        st = (l.get("meta") or {}).get("status")
    return str(st).strip() if st not in (None, "") else "open"


def is_open(l):
    """inbox.py 처럼 status: open 만 연 편지."""
    return letter_status(l) == "open"


UNITS = {"d": "days", "h": "hours", "m": "minutes"}


def parse_since(v, now=None):
    """--since: 2026-11-05 · 261105 · 2026-11-05T13:00 · 3d(사흘 전부터) · 12h → 비교용 aware datetime."""
    now = now or datetime.datetime.now(bc.KST)
    v = v.strip()
    m = re.fullmatch(r"(\d+)\s*([dhm])", v)
    if m:
        n, u = int(m.group(1)), m.group(2)
        return now - datetime.timedelta(**{UNITS[u]: n})
    if re.fullmatch(r"\d{6}", v):
        return datetime.datetime(2000 + int(v[:2]), int(v[2:4]), int(v[4:]), tzinfo=bc.KST)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        v += "T00:00:00"
    t = bc.parse_time(v)
    if t is None:
        raise ValueError(f"--since 를 못 읽음: {v} (예: 2026-11-05 · 261105 · 3d · 12h)")
    return t


def match_filters(l, a, since):
    if a.sender and l.get("from") not in a.sender:
        return False
    st = letter_status(l)
    if a.status == "any":
        pass
    elif a.status:
        if st not in a.status.split(","):
            return False
    elif st != "open":
        return False
    if since is not None:
        t = bc.parse_time(l.get("created_at"))
        if t is None or t < since:
            return False
    return True


def is_stale(l, days):
    age = age_days(l)
    return l.get("impact") == "high" and isinstance(age, int) and age >= days


def print_rows(a, rows, hidden):
    """reference/inbox.py main() 과 같은 줄 꼴. 파일명 자리에 `<id>.md`(볼트 사본 이름)."""
    out = []
    for l, why in rows:
        age = age_days(l)
        imp = l.get("impact") or "?"
        hot = is_stale(l, a.days)
        out.append((hot, age if age != "" else 999, imp, "+".join(why), bc.vault_name(l.get("id")), l))
    out.sort(key=lambda r: (not r[0], -r[1]))
    stale = sum(r[0] for r in out)
    print(f"📬 {a.addr} 앞 열린 핸드오프 {len(out)}통"
          + (f"  ·  🔴 {a.days}일 넘은 high {stale}통" if stale else "  ·  🟢 묵은 high 없음"))
    if hidden:
        print(f"   ({'방송·cc·남 앞 편지·내가 보낸 편지·👁 확인한 편지' if a.direct else '내가 보냈거나 👁 확인한 편지'} {hidden}통은 뺐다)")
    for hot, age, imp, why, name, l in out:
        mark = "🔴" if hot else ("  " if imp != "high" else "🟠")
        print(f" {mark} {str(age)+'일':>5}  {imp:<6} [{why:<16}] {name}{bc.chain_tag(l, a.addr)}")
        if a.long:
            print(f"          ↳ {l.get('from', '?')} · {l.get('subject') or bc.first_heading(l.get('body_md', ''))}")
        if a.read:
            show(l)
    if stale:
        print(f"\n🔴 **위 {stale}통을 먼저 처리하라** — 지금 하는 일보다 먼저다.")
    return stale


def done_acked_ids(c, addr):
    """내가 이미 ack 했고(안 읽음 목록에 없음), 열려 있고, 유일한 to 가 나이며 cc·방송이 아닌 편지.
    여러 수신자 편지는 status 가 편지 하나의 것이라 한 명의 ack 로 닫으면 나머지에게도 닫힌다 — 그래서 제외."""
    every, _ = c.all_letters(addr, state="all")
    unread, _ = c.all_letters(addr, state="unread")
    unread_ids = {l["id"] for l in unread}
    out = []
    for l in every:
        to, cc = bc.as_list(l.get("to")), bc.as_list(l.get("cc"))
        if l["id"] in unread_ids or l.get("from") == addr or not is_open(l):
            continue
        if to == [addr] and not cc and "all" not in to:
            out.append(l)
    return out


def done_acked(c, a):
    rows = done_acked_ids(c, a.addr)
    for l in rows:
        if a.dry_run:
            print(f"· {l['id']}  {l.get('subject', '')}")
            continue
        r = c.set_status(l["id"], "done")
        print(f"✔ {l['id']}: {r.get('previous', '?')} → {r.get('status', 'done')}")
    print(f"{'대상' if a.dry_run else '닫음'} {len(rows)}통", file=sys.stderr)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="게시판 편지함 — 열린 편지 목록·읽기·수신 확인")
    ap.add_argument("addr", help="내 주소, 예: role:coordinator")
    ap.add_argument("--server")
    ap.add_argument("--token")
    ap.add_argument("--show", metavar="ID", help="한 통 본문 보기")
    ap.add_argument("--read", action="store_true", help="목록의 본문까지 출력")
    ap.add_argument("--ack", nargs="+", metavar="ID", help="수신 확인할 편지 id")
    ap.add_argument("--ack-all", action="store_true", help="목록의 열린 편지 전부 수신 확인")
    ap.add_argument("--json", action="store_true", help="JSON 으로 출력")
    ap.add_argument("--direct", action="store_true", help="inbox.py --direct 와 같이 치워야 할 편지만(to·담당·중지 방송)")
    ap.add_argument("--days", type=int, default=3, help="high 가 이만큼 묵으면 🔴 (inbox.py 와 같다), 기본 3")
    ap.add_argument("-l", "--long", action="store_true", help="줄마다 보낸 이·제목을 덧붙인다")
    ap.add_argument("--from", dest="sender", action="append", metavar="주소",
                    help="이 주소가 보낸 것만(여러 번 쓸 수 있다)")
    ap.add_argument("--status", help="이 상태만(쉼표로 여럿, any=전부). 기본은 open 만 — inbox.py 와 같다")
    ap.add_argument("--since", help="이때 이후 온 것만: 2026-11-05 · 261105 · 3d · 12h · ISO 시각")
    ap.add_argument("--all", action="store_true", help="확인(ack)한 편지까지")
    ap.add_argument("--done", nargs="+", metavar="ID", help="편지 상태를 done 으로(= --set-status done ID…)")
    ap.add_argument("--done-acked", action="store_true",
                    help="이미 확인(ack)했고 내가 유일한 to(cc·방송 아님)인 열린 편지를 done 으로 닫는다 — --dry-run 이면 목록만")
    ap.add_argument("--dry-run", action="store_true", help="--done-acked 와 함께: 닫지 않고 목록만")
    ap.add_argument("--set-status", nargs="+", metavar=("상태", "ID"), help="편지 상태 바꾸기: 상태 ID [ID …]")
    a = ap.parse_args(argv)
    ADDR_CTX["addr"] = a.addr
    if a.done:
        a.set_status = ["done"] + a.done
    if a.set_status is not None and len(a.set_status) < 2:
        ap.error("--set-status 상태 ID [ID …]")
    bc.utf8_stdio()

    token = bc.token_for(a.addr, a.token)
    if not token:
        print(f"❌ 토큰 없음 — $BOARD_TOKEN 또는 {os.path.join(bc.config_dir(), 'token')}", file=sys.stderr)
        return 2
    c = bc.Client(a.server, token)
    try:
        if a.show:
            l = c.letter(a.show)
            l = l.get("letter", l) if isinstance(l, dict) else l
            print(json.dumps(l, ensure_ascii=False, indent=1)) if a.json else show(l)
            if not a.ack:
                return 0

        if a.ack and not a.ack_all:
            for lid in a.ack:
                c.ack(lid)
                bc.clear_bell(a.addr, lid)
                print(f"👁 확인 {lid}")
            return 0

        if a.set_status:
            st, ids = a.set_status[0], a.set_status[1:]
            for lid in ids:
                r = c.set_status(lid, st)
                ch = "" if r.get("changed", True) else " (이미)"
                print(f"✔ {lid}: {r.get('previous', '?')} → {r.get('status', st)}{ch}")
            return 0

        if a.done_acked:
            return done_acked(c, a)

        since = parse_since(a.since) if a.since else None
        letters, _ = c.all_letters(a.addr, state="all" if a.all else "unread")
        letters = [l for l in letters if l.get("from") != a.addr
                   or a.addr in bc.as_list(l.get("to")) + bc.as_list(l.get("cc"))]
        rows, hidden = [], 0
        for l in letters:
            if not match_filters(l, a, since):
                continue
            why = (direct_why if a.direct else why_of)(l, a.addr)
            if not why:
                hidden += 1
                continue
            rows.append((l, why))
        if a.json:
            print(json.dumps([l for l, _ in rows], ensure_ascii=False, indent=1))
            stale = sum(1 for l, _ in rows if is_stale(l, a.days))
        else:
            stale = print_rows(a, rows, hidden)
        if a.ack_all:
            n = c.ack_many(a.addr, [l["id"] for l, _ in rows])
            for l, _ in rows:
                bc.clear_bell(a.addr, l["id"])          # 확인한 편지의 이 기기 초인종 — 재장전 때 헛깨지 않게(통합 F)
            print(f"👁 {n}통 수신 확인", file=sys.stderr if a.json else sys.stdout)
            return 0
        return 1 if stale else 0
    except bc.Unreachable as e:
        print(f"⚠️ 서버 불통: {e}\n   폴백: 현행 inbox.py {a.addr} 로 볼트 편지를 보라", file=sys.stderr)
        return 3
    except bc.ApiError as e:
        print(f"❌ 서버 거절: {e}", file=sys.stderr)
        return 2
    except ValueError as e:
        print(f"❌ {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
