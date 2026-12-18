#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""감시 끊김 탐지기 — LLM 이 아니다. launchd 가 10분마다 한 번 돌리고 끝난다.

무엇을 하나: 서버가 아는 「지금 board_watch 로 기다리는 주소」(관리자 GET /v0/admin/waiting)를 명단(provision
    명단 CSV)과 대조해, **한 번이라도 대기가 보인 주소가 1시간 넘게 연속으로 안 보이면** 그 주소 앞으로
    「board_watch 재장전하라」 편지(impact high — 깨움 필터를 통과)를 **1회** 보낸다. 같은 끊김에는 다시 안 보내고,
    대기가 돌아오면 초기화한다.
기기 전체(또는 추적 주소의 60% 이상, 최소 3곳)가 끊긴 경우(같은 기기 주소가 한꺼번에 사라짐 — 예: dev2 잠듦)는 주소별 편지를 안 보내고, 기기가
    --device-after(기본 3시간) 넘게 끊겼을 때 role:lead 에 요약 1통만 보낸다(같은 끊김엔 1회).

판정 기준(서버 응답 `boards[<주소>] = {waiting, last_wait_at}`):
    살아 있음 = waiting > 0 또는 마지막 대기 시각이 --alive-window(기본 90초) 안. 긴 폴링은 25초마다 다시 붙으므로
    한 번 훑는 순간 요청 사이 틈에 걸려도 이 창이 메운다.
    서버 응답에 한 번도 안 나온 주소(재시작 직후 포함)는 「본 적 없음」이라 건드리지 않는다 — 안 켠 세션을 닦달하지 않는다.
    이 탐지기가 한 번이라도 살아 있는 걸 본 주소만 끊김 후보다.

상태: <설정폴더>/state/watch_guard.json (BOARD_MAIL_HOME 이 있으면 그 아래). 서버에 못 닿으면 상태를 안 바꾸고 코드 1.
    서버에 /v0/admin/waiting 이 없으면(옛 서버) 코드 2 — 판단 근거가 없으니 아무것도 안 보낸다.

토큰: 관리자 토큰 — --token > $BOARD_MAIL_ADMIN_TOKEN > <설정폴더>/admin_token. 값은 출력하지 않는다.
명단: --roster CSV(address,team,device,…) 또는 $BOARD_ROSTER 또는 <설정폴더>/roster.csv. device 가 phone 인 줄은 건너뛴다.

쓰는 법:
    python3 client/watch_guard.py --roster roster.csv              # 한 번 훑는다 (launchd 용)
    python3 client/watch_guard.py --roster roster.csv --dry-run    # 보내지 않고 무엇을 할지만
    python3 client/watch_guard.py --roster roster.csv --report     # 현재 표(살아 있음·끊김·본 적 없음)만 찍는다

종료 코드: 0=정상(보냈든 안 보냈든)  1=서버 불통  2=설정·서버 문제(토큰·명단·끝점 없음)
"""
import argparse
import csv
import datetime
import json
import io
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import board_common as bc  # noqa: E402
import mail_courier  # noqa: E402

ALIVE_WINDOW = 90            # 초 — 긴 폴링 25초 + 여유
DOWN_AFTER = 3600            # 초 — 이만큼 연속으로 안 보이면 주소별 편지
DEVICE_MIN = 3               # 「대다수 끊김」 판정에 필요한 최소 끊긴 주소 수
DEVICE_FRAC = 0.6            # 추적 주소 중 이 비율 이상이 끊기면 기기째 끊김으로 본다
DEVICE_AFTER = 10800         # 초 — 기기 전체가 이만큼 끊기면 팀장 요약
DEVICE_REPEAT = 86400        # 초 — 기기 요약은 이 간격마다 다시 보낸다(첫 편지 뒤 무한 침묵 금지)
ESCALATE_AFTER = 86400       # 초 — 주소별 편지 뒤에도 이만큼 못 살리면 role:coordinator 로 한 번 올린다(meta 가 사용자에게 「그 세션 열어 달라」 전달)
META = "role:coordinator"
STALE_AFTER = 86400          # 초 — 기기에 살아 있는 주소가 있는데 이만큼 끊겼으면 「기기째」가 아니라 그 세션만 죽은 것 → 주소별 편지
SKIP_DEVICES = {"phone"}
LEAD = "role:lead"
STATE_NAME = "watch_guard.json"


def log(msg):
    print(msg, flush=True)


def parse_ts(s):
    """ISO 문자열 → 시각(없거나 깨졌으면 None)."""
    if not s:
        return None
    try:
        t = datetime.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=bc.KST)


def iso(t):
    return t.isoformat(timespec="seconds")


def load_roster(path):
    """provision 명단 CSV(address,team,device,…) — `#` 줄·빈 줄은 건너뛴다. device 가 비었거나 phone 인 줄은 뺀다."""
    with open(path, encoding="utf-8-sig", newline="") as fh:
        lines = [ln for ln in fh if ln.strip() and not ln.lstrip().startswith("#")]
    rd = csv.DictReader(io.StringIO("".join(lines)))
    if not rd.fieldnames or not {"address", "device"} <= {h.strip() for h in rd.fieldnames}:
        raise ValueError(f"머리줄에 address,device 가 있어야 한다 (지금: {rd.fieldnames})")
    rows, seen = [], set()
    for r in rd:
        r = {(k or "").strip(): (v or "").strip() for k, v in r.items()}
        ad, dev = r.get("address", ""), r.get("device", "")
        if not ad or ad in seen or not dev or dev.lower() in SKIP_DEVICES:
            continue
        seen.add(ad)
        rows.append({"address": ad, "device": dev, "team": r.get("team", ""), "via": r.get("via", "").lower()})
    return rows


ADDR_RE = re.compile(r"`((?:proj|role):[A-Za-z0-9_.\-]+(?:@[A-Za-z0-9_·]+)?)`")


def _addrs_in(text):
    """한 덩어리 글에서 `proj:x` · `role:x@dev2·dev3` 같은 백틱 주소를 뽑는다(취소선 ~~…~~ 은 뺀다)."""
    text = re.sub(r"~~.*?~~", "", text)
    out = []
    for m in ADDR_RE.finditer(text):
        a = m.group(1)
        if "·" in a and "@" in a:                           # role:r33@dev2·dev3·win → 기기별로 펼친다
            base, devs = a.split("@", 1)
            out += [f"{base}@{d}" for d in devs.split("·") if d]
        else:
            out.append(a)
    return out


def load_teams(path):
    """`_meta/teams/README.md` §1 표(팀 | 팀장 | 팀원 …) + 같은 폴더 팀 한 장(frontmatter scope: <팀장>)의 「명단」 절
    → ({팀원주소: 팀장주소}, {팀장주소…}). 팀장 자신은 팀원 표에 안 넣는다. 못 읽으면 ValueError."""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    leads, member_of = set(), {}
    for ln in text.splitlines():
        cells = [c.strip() for c in ln.strip().strip("|").split("|")] if ln.lstrip().startswith("|") else []
        if len(cells) < 3 or set(cells[0]) <= set("-: "):
            continue
        lead = _addrs_in(cells[1])[:1]
        if not lead:
            continue
        leads.add(lead[0])
        for m in _addrs_in(cells[2]):
            if m != lead[0]:
                member_of.setdefault(m, lead[0])
    if not leads:
        raise ValueError(f"팀 표에서 팀장을 못 찾았다: {path}")
    d = os.path.dirname(os.path.abspath(path))
    for fn in sorted(os.listdir(d)):                        # 팀 한 장 — 표에 안 적힌 팀원(예: 데스크 13곳)
        if not fn.endswith(".md") or fn == os.path.basename(path):
            continue
        try:
            with open(os.path.join(d, fn), encoding="utf-8") as fh:
                body = fh.read()
        except OSError:
            continue
        m = re.search(r"^scope:\s*(\S+)", body[:600], re.M)
        if not m or m.group(1) not in leads:
            continue
        sec = re.search(r"^##[^\n]*명단[^\n]*\n(.*?)(?=^## |\Z)", body, re.M | re.S)
        for a in _addrs_in(sec.group(1) if sec else ""):
            if a != m.group(1) and a not in leads:
                member_of.setdefault(a, m.group(1))
    return member_of, leads


def admin_token(arg):
    if arg:
        return arg
    if os.environ.get("BOARD_MAIL_ADMIN_TOKEN"):
        return os.environ["BOARD_MAIL_ADMIN_TOKEN"].strip()
    p = os.path.join(bc.config_dir(), "admin_token")
    try:
        with open(p, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def alive(rec, now, window):
    if not rec:
        return False
    if (rec.get("waiting") or 0) > 0:
        return True
    last = parse_ts(rec.get("last_wait_at"))
    return bool(last) and (now - last).total_seconds() <= window


def lead_for(a, dev):
    """기기 요약·중계기 다운 편지를 받을 주소 — --device-lead 기기=주소 표에 있으면 그것, 없으면 --lead."""
    return (getattr(a, "device_lead", None) or {}).get(dev) or getattr(a, "lead", None) or LEAD


def courier_alive_set(directory=None):
    """우편 배달부 등록부(살아 있는 세션 + 우편함 소켓)에 보이는 주소 집합 — 세션 이름 첫 낱말과 그 @기기 뗀 꼴 둘 다 담는다.
    dev1 처럼 감시(board_watch) 대신 배달부가 깨우는 기기의 「살아 있음」 판정에 쓴다(261213)."""
    out = set()
    for sess in mail_courier.read_registry(directory):
        w = (sess.get("name") or "").split()
        if w and (w[0].startswith("proj:") or w[0].startswith("role:")):
            out.add(w[0])
            out.add(w[0].split("@", 1)[0])
    return out


def bridge_alive_set(config_path, state_dir=None):
    """코덱스 상주 브리지(`codex_bridge.py --config`)의 routes 주소 집합 — 브리지가 **실제로 돌고 있을 때만**(상태 폴더의
    codex-bridge.lock 을 브리지가 쥐고 있을 때) 돌려준다. 브리지 주소엔 감시·배달부 세션이 없어 「재장전하라」 경보가 오경보다(261214).
    설정을 못 읽거나 브리지가 안 돌면 빈 집합 — 그러면 옛 판정 그대로라 죽은 브리지는 계속 끊김으로 잡힌다."""
    try:
        with open(os.path.expanduser(config_path), encoding="utf-8") as fh:
            routes = json.load(fh)["routes"]
        addrs = {r["address"] for r in routes if isinstance(r, dict) and r.get("address")}
    except (OSError, ValueError, KeyError, TypeError):
        return set()
    try:
        import fcntl                                       # POSIX 전용 — 함수 안에서만(Windows 에서 모듈 import 가 안 죽게)
    except ImportError:
        return set()
    lock = os.path.join(state_dir or os.path.join(bc.config_dir(), "state"), "codex-bridge.lock")
    try:
        fh = open(lock, "a")
    except OSError:
        return set()
    with fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return addrs                                   # 누군가(브리지)가 배타 잠금 중 = 돌고 있다
        except OSError:
            return set()
        fcntl.flock(fh, fcntl.LOCK_UN)
    return set()


def fmt_dur(sec):
    sec = int(sec)
    return f"{sec // 3600}시간 {sec % 3600 // 60}분" if sec >= 3600 else f"{sec // 60}분"


def evaluate(roster, boards, now, st, a):
    """상태 st 를 갱신하고 보낼 편지 목록을 돌려준다. → (letters, table)
    letters: [{"kind": "addr"|"device", "to": …, "subject": …, "body": …, "key": …}]"""
    addrs = st.setdefault("addrs", {})
    devs = st.setdefault("devices", {})
    table = {"alive": [], "down": [], "never": []}
    cdev = set(getattr(a, "courier_devices", None) or ())
    calive = getattr(a, "courier_alive", None) or set()
    bridge = getattr(a, "bridge_alive", None) or set()
    for r in roster:
        ad = r["address"]
        s = addrs.setdefault(ad, {})
        rec = boards.get(ad)
        # 배달부 기기: 감시가 대기 중이거나(옛 방식 병행), 배달부 등록부에 살아 있는 세션이 있으면 살아 있음
        if alive(rec, now, a.alive_window) or (r["device"] in cdev and ad in calive) or ad in bridge:
            s.update(ever=True, last_alive=iso(now), down_since=None, notified=False, escalated=False)
            table["alive"].append(ad)
            continue
        if not (s.get("ever") or rec):
            table["never"].append(ad)                      # 한 번도 못 봤다 — 건드리지 않는다
            continue
        s["ever"] = True
        if not s.get("down_since"):
            last = parse_ts(rec.get("last_wait_at")) if rec else None
            s["down_since"] = iso(last or now)
        table["down"].append(ad)

    by_dev = {}
    via_team = {r["address"] for r in roster if r.get("via") == "team"}
    for r in roster:
        by_dev.setdefault(r["device"], []).append(r["address"])
    letters, dev_down = [], set()
    for dev, allm in by_dev.items():
        members = [m for m in allm if m not in via_team]
        # via=team 묶음 — 팀 게시판 소속(존재 미러로 본 서버에 보인다). 묶음 안에 본 서버에서 살아 있는 주소가 하나라도 있으면 미러가 도는 것이니
        # 개별 끊김은 팀 guard 판정을 따른다(침묵). 하나도 없으면 중계기가 죽은 것 → 「중계기 다운」 1통(261204).
        g = [m for m in allm if m in via_team and addrs.get(m, {}).get("ever")]
        gdown = [m for m in g if addrs[m].get("down_since")]
        dev_down.update(gdown)
        dd = devs.setdefault(dev, {})
        if g and len(gdown) == len(g):
            gsince = max(parse_ts(addrs[m]["down_since"]) for m in gdown)
            dd["relay_down_since"] = iso(gsince)
            last_note = parse_ts(dd.get("relay_notified_at"))
            again = bool(dd.get("relay_notified")) and bool(last_note) and (now - last_note).total_seconds() >= a.device_repeat
            if (now - gsince).total_seconds() >= a.down_after and (not dd.get("relay_notified") or again):
                letters.append({
                    "kind": "relay", "dev": dev, "nth": (dd.get("relay_repeats") or 0) + 1 if again else 0,
                    "to": lead_for(a, dev), "cc": [], "key": f"relay-{dev}", "since": gsince,
                    "subject": f"[중계기 다운?] 기기 {dev} 의 팀 게시판 소속 {len(gdown)}곳이 {fmt_dur((now - gsince).total_seconds())}째 본 서버에 안 보인다",
                    "body": (f"기기 **{dev}** 의 팀 게시판 소속 주소 {len(gdown)}곳이 모두 {iso(gsince)} 부터 본 서버에 대기가 안 보인다. "
                             f"한 곳이라도 팀 게시판에서 대기 중이면 중계기가 존재 미러로 본 서버에 보여 주는데 하나도 안 보이니, 중계기가 죽었거나 "
                             f"전원이 팀 게시판에서 끊긴 것이다. 개별 주소 편지는 보내지 않았다.\n\n"
                             + "\n".join(f"- {m}" for m in sorted(gdown))
                             + f"\n\n확인: 그 기기에서 `install_team_board.py --check`. 살아나면 자동으로 초기화된다. 이어지면 {fmt_dur(a.device_repeat)}마다 다시 보낸다.")})
        else:
            for k in ("relay_down_since", "relay_notified", "relay_notified_at", "relay_repeats"):
                dd.pop(k, None)
        tracked = [m for m in members if addrs.get(m, {}).get("ever")]
        down = [m for m in tracked if addrs[m].get("down_since")]
        d = devs.setdefault(dev, {})
        # 기기째 끊김: 전부 끊겼거나(2곳 이상), 3곳 이상이 끊겨 추적 주소의 DEVICE_FRAC 이상이다.
        # 「전부」만 보면 밤새 도는 세션 몇 개 때문에 기기 판정이 풀려 주소별 편지가 쏟아진다(261112 dev2 9곳 실측).
        whole = len(tracked) >= 2 and len(down) == len(tracked)
        mostly = len(down) >= DEVICE_MIN and len(down) >= DEVICE_FRAC * len(tracked)
        if whole or mostly:
            # 기기째 끊김 — 주소별 편지 대신 요약. 단 기기에 살아 있는 주소가 1곳이라도 있으면 기기는 깨어 있다:
            # 오래(STALE_AFTER) 끊긴 주소는 그 세션만 죽은 것이므로 요약에서 빼고 주소별 편지를 받는다(261204 dev2 9일 침묵).
            awake = len(tracked) > len(down)
            stale = {m for m in down if awake and (now - parse_ts(addrs[m]["down_since"])).total_seconds() >= a.stale_after}
            dev_down.update(set(down) - stale)
            since = max(parse_ts(addrs[m]["down_since"]) for m in down)
            d["down_since"] = iso(since)
            last_note = parse_ts(d.get("notified_at"))
            again = bool(d.get("notified")) and bool(last_note) and (now - last_note).total_seconds() >= a.device_repeat
            if (now - since).total_seconds() >= a.device_after and (not d.get("notified") or again):
                nth = (d.get("repeats") or 0) + 1 if again else 0
                letters.append({
                    "nth": nth,
                    "kind": "device", "to": lead_for(a, dev), "key": f"device-{dev}", "since": since,
                    "subject": f"[끊김] 기기 {dev} 의 감시 {len(down)}곳이 {fmt_dur((now - since).total_seconds())}째 끊김",
                    "body": (f"기기 **{dev}** 에서 감시하던 주소 {len(down)}곳(추적 {len(tracked)}곳 중)이 {iso(since)} 부터 서버에 대기가 안 보인다 "
                             f"(기기가 잠들었거나 꺼졌거나 앱이 죽었을 가능성). 주소별 재장전 편지는 보내지 않았다.\n\n"
                             + "\n".join(f"- {m}" for m in sorted(down))
                             + f"\n\n기기가 살아나 세션이 재장전하면 자동으로 초기화된다. 끊김이 이어지면 {fmt_dur(a.device_repeat)}마다 다시 보낸다.")})
                d["pending_notify"] = True
        else:
            d.pop("down_since", None)
            d["notified"] = False
            d.pop("notified_at", None)
            d.pop("repeats", None)
    member_of, leads = getattr(a, "member_of", {}), getattr(a, "leads", set())
    dev_of = {r["address"]: r["device"] for r in roster}
    known = set(dev_of)
    for ad in table["down"]:
        s = addrs[ad]
        if ad in dev_down:
            continue
        since = parse_ts(s["down_since"])
        dur = (now - since).total_seconds()
        # 죽은 주소로 보낸 편지는 그 주소가 못 본다 → 그 주소의 팀장 + 같은 기기 resource@<기기> 에게도 cc(261204)
        res = f"role:r33@{dev_of.get(ad, '')}"
        near = [x for x in (member_of.get(ad), res if res in known else None) if x and x != ad]
        if not s.get("notified"):
            if dur < a.down_after:
                continue
            to = (getattr(a, "redirect", None) or {}).get(ad, ad)
            subj = f"board_watch 재장전하라 — 감시가 {fmt_dur(dur)}째 끊김"
            courier = dev_of.get(ad) in cdev
            if courier:
                subj = f"배달부 등록부에서 세션이 {fmt_dur(dur)}째 안 보인다"
            top = False
            if ad in leads and META != ad:                  # 팀장 자신이 끊김 — 자기 편지를 못 보니 바로 role:coordinator
                to, near, top = META, [x for x in [ad] + near if x != META], True
                subj = f"[팀장 감시 끊김] {ad} 의 감시가 {fmt_dur(dur)}째 끊김 — 그 세션을 열어야 한다"
            if courier:
                body = (f"우편 배달부 등록부에 **{ad}** 세션(살아 있는 프로세스·우편함 소켓)이 {iso(since)} 부터 안 보이고, 감시 대기도 없다. "
                        f"세션이 닫혔거나 죽었을 가능성이 크다 — 그동안 온 편지는 알림 없이 게시판에 쌓인다.\n\n"
                        f"이 기기는 감시(board_watch)를 걸지 않는다(배달부가 깨운다). 세션을 다시 열면 배달부가 안 읽은 편지를 알린다. "
                        f"열어 둔 세션인데도 이 편지가 오면 `python3 <board-mail>/client/board_inbox.py {ad}` 로 밀린 편지를 먼저 보고, 배달부(`com.board-mail.courier`)가 도는지 팀장에게 알려라.\n\n"
                        f"세션이 돌아오면 초기화된다. {fmt_dur(a.escalate_after)} 넘게 못 살리면 role:coordinator 로 한 번 올린다.")
            else:
                body = (f"서버가 **{ad}** 앞 대기(board_watch)를 {iso(since)} 부터 못 봤다. 새 편지를 놓치고 있을 수 있다.\n\n"
                         + (f"감시가 죽은 주소는 편지를 못 보므로 {'팀장 자신이라 ' if top else ''}이 편지는 그 주소의 팀장·같은 기기 resource 에게도 간다.\n\n" if near or top else "")
                         + f"1. `python3 <board-mail>/client/board_inbox.py {ad}` 로 밀린 편지를 먼저 본다.\n"
                         f"2. 감시를 다시 건다 (run_in_background):\n"
                         f"   `python3 <board-mail>/client/board_watch.py {ad} --inbox-py <볼트>/_meta/tools/inbox.py`\n\n"
                         f"감시가 돌아오면 초기화된다. {fmt_dur(a.escalate_after)} 넘게 못 살리면 role:coordinator 로 한 번 올린다.")
            dl = (getattr(a, "device_lead", None) or {}).get(dev_of.get(ad))
            if dl and dl != ad:                              # 기기별 담당이 있으면(예: dev3=resource@dev3) 그쪽이 받는다
                to = dl
            letters.append({
                "kind": "addr", "addr": ad, "to": to, "cc": [x for x in dict.fromkeys(near) if x != to],
                "key": f"addr-{ad}", "since": since, "top": top, "subject": subj, "body": body})
        elif dur >= a.escalate_after and not s.get("escalated") and ad not in leads:
            dl = (getattr(a, "device_lead", None) or {}).get(dev_of.get(ad))
            eto = dl if dl and dl != ad else META             # 기기별 담당이 있으면 meta 대신 그쪽
            letters.append({                                # 주소별 편지 뒤에도 하루 넘게 못 살림 → meta 가 사용자에게 전달
                "kind": "esc", "addr": ad, "to": eto, "cc": [x for x in near if x != eto],
                "key": f"esc-{ad}", "since": since,
                "subject": f"[끊김 {fmt_dur(dur)}] {ad} 감시가 안 살아난다 — 그 세션을 열어 달라고 사용자에게 전해 달라",
                "body": (f"**{ad}** 앞 대기가 {iso(since)} 부터 {fmt_dur(dur)}째 안 보인다. 주소별 재장전 편지(그 주소의 팀장·같은 기기 resource cc)를 "
                         f"보냈는데도 살아나지 않았다(그 세션이 죽었거나 기기가 꺼져 있을 가능성).\n\n"
                         f"사용자가 그 세션을 열어 `board_watch` 를 다시 걸어야 한다. 이 편지는 같은 끊김에 한 번만 간다.")})
    return letters, table


def make_letter(m, a):
    stamp = f"{m['since']:%y%m%d-%H%M%S}"          # 끊김 시작 시각 — 같은 끊김은 같은 id (재전송돼도 서버가 중복으로 거른다)
    safe = m["key"].replace(":", "__")
    return {"from": a.sender, "to": [m["to"]], "cc": list(m.get("cc") or []), "subject": m["subject"], "body_md": m["body"],
            "impact": "high", "for_program": "teams",
            "meta": {"status": "done"},        # 알림 편지 — 읽으면(ack) 끝. 볼트 사본이 open 으로 남아 inbox.py·dispatch 가 묵은 high 로 잡는 걸 막는다
            "id": (f"{stamp}_watch-guard_{safe}" + (f"-r{m['nth']}" if m.get("nth") else ""))[:200]}


def run(a):
    token = admin_token(a.token)
    if not token:
        log(f"❌ 관리자 토큰이 없다 — --token / $BOARD_MAIL_ADMIN_TOKEN / {os.path.join(bc.config_dir(), 'admin_token')}")
        return 2
    roster_path = a.roster or os.environ.get("BOARD_ROSTER") or os.path.join(bc.config_dir(), "roster.csv")
    if not os.path.exists(roster_path):
        log(f"❌ 명단 CSV 가 없다: {roster_path} (--roster 또는 $BOARD_ROSTER)")
        return 2
    try:
        roster = load_roster(roster_path)
    except Exception as e:  # noqa: BLE001 — RosterError 등
        log(f"❌ 명단을 읽을 수 없다: {e}")
        return 2
    a.member_of, a.leads = {}, set()
    if a.teams:
        try:
            a.member_of, a.leads = load_teams(a.teams)
        except (OSError, ValueError) as e:
            log(f"⚠️ 팀 명단을 못 읽었다({e}) — 팀장·기기 cc 없이 진행한다")
    a.courier_devices = set(a.courier_device or [])
    a.courier_alive = courier_alive_set(a.sessions) if a.courier_devices else set()
    a.bridge_alive = bridge_alive_set(a.bridge_config) if a.bridge_config else set()
    c = bc.Client(a.server, token)
    try:
        resp = c.request("GET", "/admin/waiting")
    except bc.Unreachable as e:
        log(f"⚠️ 서버 불통 — 이번엔 판단하지 않는다(상태 그대로): {e}")
        return 1
    except bc.ApiError as e:
        if e.status in (404, 405):
            log("❌ 서버에 /v0/admin/waiting 이 없다(옛 서버) — 판단 근거 없음, 아무것도 안 보낸다")
        else:
            log(f"❌ 서버 거절: {e}")
        return 2
    boards = (resp or {}).get("boards") if isinstance(resp, dict) else None
    if not isinstance(boards, dict):
        log("❌ /v0/admin/waiting 응답에 boards 가 없다")
        return 2
    now = parse_ts(a.now) or parse_ts((resp or {}).get("now")) or datetime.datetime.now(bc.KST)

    path = a.state or os.path.join(bc.config_dir(), "state", STATE_NAME)
    st = bc.load_json(path, None)
    if not isinstance(st, dict):
        st = {}
    letters, table = evaluate(roster, boards, now, st, a)

    if a.report:
        log(f"대기 중 {len(table['alive'])} · 끊김 {len(table['down'])} · 본 적 없음 {len(table['never'])} (명단 {len(roster)})")
        for ad in table["down"]:
            log(f"  끊김  {ad}  since {st['addrs'][ad]['down_since']}")
        return 0

    for m in letters:
        letter = make_letter(m, a)
        if a.dry_run:
            log(f"[dry-run] → {m['to']}: {m['subject']}")
            continue
        try:
            c.post(letter)
        except bc.Unreachable as e:
            log(f"⚠️ 편지 못 보냄(서버 불통) — 다음 번에 다시: {e}")
            continue
        except bc.ApiError as e:
            log(f"⚠️ 편지 거절 {m['to']}: {e} — 다음 번에 다시")
            continue
        if m["kind"] == "addr":
            st["addrs"][m["addr"]]["notified"] = True
            if m.get("top"):
                st["addrs"][m["addr"]]["escalated"] = True
        elif m["kind"] == "esc":
            st["addrs"][m["addr"]]["escalated"] = True
        elif m["kind"] == "relay":
            dv = st["devices"][m["dev"]]
            dv["relay_notified"] = True
            dv["relay_notified_at"] = iso(now)
            dv["relay_repeats"] = m.get("nth") or 0
        else:
            dv = st["devices"][m["key"][len("device-"):]]
            dv["notified"] = True
            dv["notified_at"] = iso(now)
            dv["repeats"] = m.get("nth") or 0
        log(f"📨 {m['to']}: {m['subject']}")
    if not a.dry_run:
        for d in st.get("devices", {}).values():
            d.pop("pending_notify", None)
        st["updated"] = iso(now)
        bc.save_json(path, st)
    log(f"훑음 — 대기 {len(table['alive'])} · 끊김 {len(table['down'])} · 본 적 없음 {len(table['never'])} · 보냄 "
        f"{0 if a.dry_run else len(letters)}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="board_watch 끊김 탐지기 (launchd 용, 한 번 훑고 끝)")
    ap.add_argument("--roster", help="명단 CSV (address,team,device,…). 기본 $BOARD_ROSTER 또는 <설정폴더>/roster.csv")
    ap.add_argument("--server", help="서버 주소 (기본 $BOARD_URL 또는 설정 파일)")
    ap.add_argument("--token", help="관리자 토큰 (명령줄은 비권장)")
    ap.add_argument("--state", help=f"상태 파일 (기본 <설정폴더>/state/{STATE_NAME})")
    ap.add_argument("--from", dest="sender", default="proj:client-tools", help="편지 보낸이 주소(기본 proj:client-tools)")
    ap.add_argument("--lead", default=LEAD, help=f"기기 요약 편지를 받을 주소(기본 {LEAD}). 팀 게시판에선 팀 안 주소로")
    ap.add_argument("--device-lead", action="append", default=[], metavar="기기=받을주소",
                    help="그 기기의 요약·중계기 다운 편지를 --lead 대신 다른 주소로(여러 번). 예: dev3=role:r33@dev3")
    ap.add_argument("--redirect", action="append", default=[], metavar="끊긴주소=받을주소",
                    help="그 주소의 재장전 편지를 다른 주소로(여러 번). 예: role:r28=proj:tfm-lead — 대기할 사람이 없는 주소용")
    ap.add_argument("--down-after", type=float, default=DOWN_AFTER, help="주소별 편지까지 연속 끊김 초, 기본 3600")
    ap.add_argument("--device-after", type=float, default=DEVICE_AFTER, help="기기 요약까지 연속 끊김 초, 기본 10800")
    ap.add_argument("--device-repeat", type=float, default=DEVICE_REPEAT, help="기기 요약을 다시 보내는 간격 초, 기본 86400")
    ap.add_argument("--stale-after", type=float, default=STALE_AFTER,
                    help="기기에 살아 있는 주소가 있는데 이만큼 끊긴 주소는 주소별 편지 대상, 기본 86400")
    ap.add_argument("--teams", default=os.environ.get("BOARD_TEAMS"),
                    help="팀 명단(볼트 _meta/teams/README.md, 또는 $BOARD_TEAMS). 있으면 끊긴 주소 편지를 그 팀장에게도 cc")
    ap.add_argument("--escalate-after", type=float, default=ESCALATE_AFTER,
                    help="주소별 편지 뒤에도 이만큼 못 살리면 role:coordinator 로 한 번 올림, 기본 86400")
    ap.add_argument("--alive-window", type=float, default=ALIVE_WINDOW, help="마지막 대기가 이 초 안이면 살아 있음, 기본 90")
    ap.add_argument("--courier-device", action="append", default=[], metavar="기기",
                    help="이 기기는 감시 대신 우편 배달부가 깨운다 — 배달부 등록부에 살아 있는 세션이 있으면 살아 있음으로 본다(여러 번 가능, 예: dev1)")
    ap.add_argument("--bridge-config", help="코덱스 상주 브리지 설정(codex-bridge.json). 브리지가 돌고 있을 때 그 routes 주소는 살아 있음으로 본다")
    ap.add_argument("--sessions", help="배달부 세션 등록부 폴더(기본 ~/.claude/sessions) — --courier-device 용")
    ap.add_argument("--dry-run", action="store_true", help="보내지도 상태를 저장하지도 않고 무엇을 할지만")
    ap.add_argument("--report", action="store_true", help="현재 표만 찍고 끝(보내지 않음)")
    ap.add_argument("--now", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    a.redirect = dict(x.split("=", 1) for x in a.redirect if "=" in x)
    a.device_lead = dict(x.split("=", 1) for x in a.device_lead if "=" in x)
    bc.utf8_stdio()
    try:
        return run(a)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
