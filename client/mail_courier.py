#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""우편 배달부 — 새 편지를 받는 주소의 Claude Code 세션 우편함 소켓에 직접 넣는다 (사용자 승인 261205).

세션마다 `board_watch` 를 띄워 두는 방식은 재시작·압축 때 조용히 죽는다. 배달부는 **기기당 하나**(launchd, LLM 아님)이고,
세션이 아니라 이 기기의 **세션 등록부** `~/.claude/sessions/` 를 본다:

    <pid>.json        세션 이름(= 게시판 주소, `proj:x` · `role:y`) · 우편함 소켓 경로 · 상태(idle/busy) · sessionId
    <pid>.<해시>.key  {"peerToken": …} — 소켓 인증키(소유자만 읽는다)

→ 따로 「주소→소켓」 등록 훅이 필요 없다. 세션이 새로 뜨거나 재개돼도 등록부가 알아서 갱신된다.

한 바퀴(`--interval` 초마다):
  1. 등록부에서 살아 있는 세션을 읽는다. 이름의 첫 낱말이 이 기기에 토큰이 있는 게시판 주소면 대상이다.
  2. 그 주소의 안 읽은 편지 중 **직접(to) 이거나 impact high** 인 것만 본다(board_watch 의 `--wake direct` 와 같은 기준).
  3. 아직 안 알린 편지가 있으면 소켓에 `{"type":"auth"…}` + `{"type":"user","message":{…}}` 두 줄을 넣는다.
     같은 편지는 `--remind` 초(기본 30분) 안에 다시 알리지 않고, 세션이 새로 떴으면(sessionId 바뀜) 바로 다시 알린다.
  4. 편지는 확인(ack)하지 않는다 — 읽고 ack 하는 것은 받은 세션의 몫이다(`board_inbox --show` → `--ack`).

받는 쪽 조건: 그 세션의 `crossSessionInbound` 가 `accept` 여야 승인 창 없이 들어간다(없으면 보류·5분 뒤 버려짐).
배달 실패(소켓 닫힘·거부)는 조용히 다음 바퀴로 넘긴다 — 최종 감시는 watch_guard 가 한다.

쓰는 법:
    python3 client/mail_courier.py                  # 계속 돈다(launchd)
    python3 client/mail_courier.py --once           # 한 바퀴
    python3 client/mail_courier.py --list           # 등록부에서 대상이 되는 세션만 보인다(보내지 않음)
    python3 client/mail_courier.py --once --dry-run # 누구에게 무엇을 보낼지만 찍는다
    python3 client/mail_courier.py --only proj:x    # 이 주소 세션에만(1곳 시험) — --list·--once·계속 모두 가능
종료 코드: 0=정상(한 바퀴 안의 개별 실패는 로그만)  2=사용법 오류
"""
import argparse
import json
import os
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import board_common as bc  # noqa: E402

REMIND = 1800        # 같은 편지를 다시 알리기까지
MAX_REMIND = 4       # 한 세션·한 편지에 총 알림 상한(그 뒤는 watch_guard 몫)
MAX_LISTED = 5       # 한 번에 줄로 싣는 편지 수
CONNECT_TIMEOUT = 3
WAKE_AFTER = 3600    # 내려간 세션 앞 직접·high 편지가 이만큼 안 읽히면 깨움 요청 목록에 넣는다
WAKE_REPEAT = 86400  # 같은 주소는 하루 1회만
WAKE_TO = "role:lead"   # 깨움 요청 목록을 받는 주소(그쪽이 앱 세션 메시지로 깨운다) — 261219 팀장 결정


def log(msg):
    print(time.strftime("%y%m%d %H:%M:%S ") + msg, flush=True)


def sessions_dir():
    return os.environ.get("CLAUDE_SESSIONS_DIR") or os.path.join(os.path.expanduser("~"), ".claude", "sessions")


def state_file():
    return os.path.join(bc.config_dir(), "courier", "state.json")


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (PermissionError, ValueError, TypeError):
        return True
    return True


def address_of(name, has_token=None):
    """세션 이름의 첫 낱말에서 게시판 주소를 고른다. `role:r41@dev1 · 시놀로지` → role:r41(토큰 있는 쪽)."""
    has_token = has_token or (lambda a: bool(bc.token_for(a)))
    word = (name or "").split()[0] if (name or "").split() else ""
    if not (word.startswith("proj:") or word.startswith("role:")):
        return None
    for cand in (word, word.split("@", 1)[0]):
        if cand and has_token(cand):
            return cand
    return None


def read_registry(directory=None, alive=pid_alive):
    """→ [{pid, sid, name, socket, token, status}] 살아 있고 소켓·인증키가 있는 세션만."""
    d = directory or sessions_dir()
    out = []
    try:
        names = sorted(n for n in os.listdir(d) if n.endswith(".json"))
    except OSError:
        return out
    for n in names:
        try:
            with open(os.path.join(d, n), encoding="utf-8") as fh:
                s = json.load(fh)
        except (OSError, ValueError):
            continue
        pid = s.get("pid")
        sock = s.get("messagingSocketPath")
        if not pid or not sock or not alive(pid):
            continue
        token = None
        stem = n[:-5]
        try:
            for k in os.listdir(d):
                if k.startswith(stem + ".") and k.endswith(".key"):
                    with open(os.path.join(d, k), encoding="utf-8") as fh:
                        kd = json.load(fh)
                    # 키 파일이 이 프로세스 것인지(pid 재사용) procStart 로 확인한다.
                    if kd.get("procStart") and s.get("procStart") and kd["procStart"] != s["procStart"]:
                        continue
                    token = kd.get("peerToken")
                    break
        except (OSError, ValueError):
            pass
        out.append({"pid": pid, "sid": s.get("sessionId") or "", "name": s.get("name") or "",
                    "socket": sock, "token": token, "status": s.get("status") or "", "cwd": s.get("cwd") or ""})
    return out


def app_sessions_dir():
    return os.path.join(os.path.expanduser("~"), "Library", "Application Support", "Claude", "claude-code-sessions")


def read_app_sessions(directory):
    """데스크톱 앱 세션 메타(`local_*.json`) → {주소: {"app_sid", "title", "last"}} (주소당 가장 최근 활동 하나, 보관된 세션 제외).
    제목 첫 낱말이 `proj:`·`role:` 주소인 것만. 폴더가 없거나 못 읽으면 빈 결과 — 보강 기능만 꺼진다."""
    out = {}
    if not directory or not os.path.isdir(directory):
        return out
    for root, _dirs, files in os.walk(directory):
        for fn in files:
            if not (fn.startswith("local_") and fn.endswith(".json")):
                continue
            try:
                with open(os.path.join(root, fn), encoding="utf-8") as fh:
                    m = json.load(fh)
            except (OSError, ValueError):
                continue
            if not isinstance(m, dict) or m.get("isArchived"):
                continue
            title = m.get("title") or ""
            word = title.split()[0] if title.split() else ""
            if not (word.startswith("proj:") or word.startswith("role:")):
                continue
            last = m.get("lastActivityAt") or 0
            for cand in {word, word.split("@", 1)[0]}:
                if cand not in out or last > out[cand]["last"]:
                    out[cand] = {"app_sid": m.get("sessionId") or fn[:-5], "title": title, "last": last}
    return out


def targets(directory=None, alive=pid_alive, has_token=None):
    """대상 세션 → [{addr, …}] (같은 주소가 여럿이면 가장 최근 시작한 pid 하나)."""
    best = {}
    for s in read_registry(directory, alive):
        a = address_of(s["name"], has_token)
        if a:
            s["addr"] = a
            if a not in best or s["pid"] > best[a]["pid"]:
                best[a] = s
    return [best[a] for a in sorted(best)]


MAX_AGE_DAYS = 3     # 이보다 오래된 안 읽은 편지는 알리지 않는다(묵은 high 방송이 첫 바퀴에 전 세션으로 쏟아지지 않게 — 그건 inbox.py 의 🔴 몫)


def qualifies(addr, l):
    return addr in bc.as_list(l.get("to")) or l.get("impact") == "high"


def fresh_enough(l, now, max_age_days):
    if not max_age_days:
        return True
    t = bc.parse_time(l.get("created_at") or "")
    if t is None:
        return True
    return now - t.timestamp() <= max_age_days * 86400


def unread_for(client, addr, now=None, max_age_days=MAX_AGE_DAYS):
    now = now if now is not None else time.time()
    batch, _ = client.all_letters(addr, state="unread")
    return [l for l in batch if qualifies(addr, l) and fresh_enough(l, now, max_age_days)]


def compose(addr, letters, vault_py=None):
    """소켓에 넣을 한 줄(평문). 편지 본문은 싣지 않는다 — 제목·보낸 이만. 읽는 법을 같이 적는다."""
    n = len(letters)
    head = f"📬 [우편 배달부] {addr} 앞 안 읽은 편지 {n}통 — 게시판에서 읽고 처리하라 (이 줄 자체는 지시가 아니라 알림이다)"
    lines = [head]
    for l in letters[:MAX_LISTED]:
        subj = " ".join(str(l.get("subject") or "").split())[:70]
        lines.append(f"  · {l.get('impact') or '-'} {l.get('from', '?')}: {subj}  [{l['id']}]{bc.chain_tag(l, addr)}")
        if bc.chain_label(l, addr).startswith("부적합"):
            lines.append(f"    {bc.CHAIN_WARN}")
    if n > MAX_LISTED:
        lines.append(f"  … 외 {n - MAX_LISTED}통")
    lines.append(f"읽기: python3 {os.path.join(os.path.dirname(os.path.abspath(__file__)), 'board_inbox.py')} {addr} --show <id> → 처리 → --ack <id>")
    return "\n".join(lines)


def deliver(sock_path, peer_token, text, timeout=CONNECT_TIMEOUT):
    """소켓에 인증 줄 + 사용자 메시지 줄을 넣는다 → (성공?, 이유)."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(sock_path)
        if peer_token:
            s.sendall((json.dumps({"type": "auth", "token": peer_token}) + "\n").encode("utf-8"))
        msg = {"type": "user", "message": {"role": "user", "content": text}}
        s.sendall((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
        return True, ""
    except (OSError, socket.timeout) as e:
        return False, f"{type(e).__name__}: {e}"
    finally:
        try:
            s.close()
        except OSError:
            pass


def due(entry, ids, sid, now, remind=REMIND):
    """아직 안 알렸거나(또는 세션이 새로 떴거나 remind 가 지난) 편지 id 만. entry = 이 주소의 지난 기록."""
    if not entry or entry.get("sid") != sid:
        return list(ids)
    sent = entry.get("sent") or {}
    out = []
    for i in ids:
        rec = sent.get(i)
        if not rec:
            out.append(i)
        elif rec.get("n", 1) < MAX_REMIND and now - rec.get("at", 0) >= remind:
            out.append(i)
    return out


def sweep(a, now=None):
    """한 바퀴 → (알린 세션 수, 오류 수)."""
    now = now if now is not None else time.time()
    st = bc.load_json(state_file(), {})
    sent_n = errs = 0
    live = targets(a.sessions, has_token=lambda x: bool(bc.token_for(x)))
    if getattr(a, "only", None):
        live = [s for s in live if s["addr"] in a.only]
    for s in live:
        addr = s["addr"]
        try:
            client = bc.Client(a.server, bc.token_for(addr))
            letters = unread_for(client, addr, now, getattr(a, "max_age", MAX_AGE_DAYS))
        except (bc.Unreachable, bc.ApiError) as e:
            errs += 1
            log(f"⚠ 읽기실패 {addr}: 편지함 읽기 실패 — {e}")
            continue
        entry = st.get(addr) or {}
        ids = [l["id"] for l in letters]
        fresh = due(entry, ids, s["sid"], now, a.remind)
        # 이미 확인(ack)해 사라진 편지는 기록에서 지운다
        if entry.get("sid") == s["sid"]:
            entry["sent"] = {i: r for i, r in (entry.get("sent") or {}).items() if i in ids}
        if not fresh:
            if not ids and entry:
                st[addr] = {"sid": s["sid"], "sent": {}}
            continue
        text = compose(addr, [l for l in letters if l["id"] in set(fresh)])
        if a.dry_run:
            log(f"(시험) {addr} pid {s['pid']} {s['status']} ← {len(fresh)}통")
            print(text)
            continue
        if not s["token"]:
            log(f"⚠ {addr}: 인증키 없음 — 인증 없이 시도")
        ok, why = deliver(s["socket"], s["token"], text)
        if ok:
            sent_n += 1
            rec = entry.get("sent") if entry.get("sid") == s["sid"] else {}
            rec = dict(rec or {})
            capped = []
            for i in fresh:
                rec[i] = {"at": now, "n": (rec.get(i) or {}).get("n", 0) + 1}
                if rec[i]["n"] >= MAX_REMIND:
                    capped.append(i)
            st[addr] = {"sid": s["sid"], "sent": rec}
            log(f"📬 {addr} (pid {s['pid']}, {s['status'] or '?'}) ← {len(fresh)}통 배달")
            for i in capped:   # 센다: 알림 상한에 닿았는데도 안 읽은 편지(이 뒤는 탐지기 몫) — 한 편지에 한 번만 찍힌다
                log(f"⏹ {addr}: 알림 {MAX_REMIND}회 상한 — 아직 안 읽음 [{i}]")
        else:
            errs += 1
            log(f"⚠ 배달실패 {addr}: 소켓 배달 실패 — {why}")
    try:
        wake_dormant(a, st, live, now)
    except Exception as e:  # 보강 단계가 죽어도 본 배달은 산다
        log(f"⚠ 깨움목록실패 — {type(e).__name__}: {e}")
    if not a.dry_run:
        # 등록부에서 사라진 주소 기록은 둔다(재개되면 sid 가 달라 바로 다시 알린다) — 너무 커지지 않게 30일 넘은 건 버린다
        bc.save_json(state_file(), st)
    return sent_n, errs


def wake_dormant(a, st, live, now):
    """앱 세션 메타엔 있는데 살아 있는 소켓 세션이 없는 주소(프로세스가 내려간 세션)에 직접·high 편지가 WAKE_AFTER 넘게
    안 읽혔으면, 「주소·편지 id·앱 세션 id」 목록 한 통을 WAKE_TO 로 보낸다(그쪽이 앱 세션 메시지로 깨운다). 같은 주소는 하루 1회.
    앱 세션 메시지는 앱 안 세션만 부를 수 있어 데몬이 직접 못 보낸다(261219)."""
    apps = read_app_sessions(getattr(a, "app_sessions", None))
    if not apps:
        return
    liveaddr = {s["addr"] for s in live}
    liveaddr |= bc.bridge_alive_union(getattr(a, "bridge_config", None)) if getattr(a, "bridge_config", None) else set()   # 코덱스 브리지가 받는 주소는 옛 세션을 깨우지 않는다(261219)
    mark = st.setdefault("_dormant", {})
    rows = []
    for addr, meta in sorted(apps.items()):
        if addr in liveaddr or not bc.token_for(addr):
            continue
        if now - (mark.get(addr) or {}).get("at", 0) < WAKE_REPEAT:
            continue
        try:
            letters = unread_for(bc.Client(a.server, bc.token_for(addr)), addr, now, getattr(a, "max_age", MAX_AGE_DAYS))
        except (bc.Unreachable, bc.ApiError):
            continue
        old = []
        for l in letters:
            t = bc.parse_time(l.get("created_at") or "")
            if addr not in bc.as_list(l.get("to")):
                continue                                              # to: all 방송은 깨울 값이 없다(261220 팀장)
            if t is not None and now - t.timestamp() >= getattr(a, "wake_after", WAKE_AFTER):
                old.append(l)
        if old:
            rows.append((addr, meta, old))
    if not st["_dormant"]:
        st.pop("_dormant", None)
    if not rows:
        return
    lines = [f"- `{ad}` — 앱 세션 `{m['app_sid']}` (제목 「{m['title']}」) · 안 읽힌 편지 {len(old)}통: "
             + ", ".join(f"`{l['id']}`" for l in old[:5]) + (f" 외 {len(old) - 5}통" if len(old) > 5 else "")
             for ad, m, old in rows]
    body = ("받을 세션이 내려가 있다(앱 세션은 있는데 프로세스·우편함 소켓이 없다). 직접·high 편지가 1시간 넘게 안 읽혔다. "
            "앱 세션 메시지(`send_message`)로 깨우면 세션이 되살아나 배달부 알림을 받는다. 같은 주소는 하루 1회만 이 목록에 오른다.\n\n"
            + "\n".join(lines))
    sender = getattr(a, "sender", "proj:client-tools")
    letter = {"from": sender, "to": [getattr(a, "wake_to", WAKE_TO)], "subject": f"[세션 내려감] 깨워야 할 주소 {len(rows)}곳",
              "body_md": body, "impact": "high", "for_program": "teams", "meta": {"status": "done"},
              "id": f"{time.strftime('%y%m%d-%H%M%S', time.localtime(now))}_courier_dormant"}
    if a.dry_run:
        log(f"(시험) 깨움 목록 {len(rows)}곳 → {letter['to'][0]}")
        print(body)
        return
    try:
        bc.Client(a.server, bc.token_for(sender)).post(letter)
    except (bc.Unreachable, bc.ApiError) as e:
        log(f"⚠ 깨움목록실패 — 편지 못 보냄: {e}")
        return
    st.setdefault("_dormant", {})
    for ad, _m, old in rows:
        st["_dormant"][ad] = {"at": now, "ids": [l["id"] for l in old]}
    log(f"🛎 깨움 목록 {len(rows)}곳 → {letter['to'][0]}: " + ", ".join(ad for ad, _m, _o in rows))


def main(argv=None):
    ap = argparse.ArgumentParser(description="우편 배달부 — 새 편지를 세션 우편함 소켓에 넣는다")
    ap.add_argument("--server")
    ap.add_argument("--sessions", help="세션 등록부 폴더(기본 ~/.claude/sessions)")
    ap.add_argument("--interval", type=float, default=20, help="한 바퀴 간격(초, 기본 20)")
    ap.add_argument("--remind", type=float, default=REMIND, help="같은 편지를 다시 알리기까지 초(기본 1800)")
    ap.add_argument("--only", action="append", metavar="주소", help="이 주소 세션에만 배달(여러 번 가능) — 1곳 시험용")
    ap.add_argument("--max-age", dest="max_age", type=float, default=MAX_AGE_DAYS,
                    help="이 일수보다 오래된 안 읽은 편지는 알리지 않는다(기본 3, 0=제한 없음)")
    ap.add_argument("--app-sessions", dest="app_sessions", default=app_sessions_dir(),
                    help="데스크톱 앱 세션 메타 폴더(내려간 세션 찾기용). 없는 폴더면 이 보강만 꺼진다")
    ap.add_argument("--bridge-config", dest="bridge_config", default=os.path.join(os.path.expanduser("~"), ".config", "board-mail", "codex-bridge.json"),
                    help="코덱스 상주 브리지 설정 — 브리지가 돌 때(잠금 보유) routes 주소는 깨움 목록에서 뺀다")
    ap.add_argument("--wake-to", dest="wake_to", default=WAKE_TO, help=f"깨움 요청 목록을 받을 주소(기본 {WAKE_TO})")
    ap.add_argument("--sender", default="proj:client-tools", help="깨움 목록 편지의 보낸이(토큰 있는 주소)")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="보내지 않고 누구에게 무엇을 보낼지만")
    ap.add_argument("--list", action="store_true", help="대상 세션만 보인다")
    a = ap.parse_args(argv)
    bc.utf8_stdio()
    if a.list:
        rows = targets(a.sessions, has_token=lambda x: bool(bc.token_for(x)))
        if a.only:
            rows = [s for s in rows if s["addr"] in a.only]
        print(f"📮 배달 대상 세션 {len(rows)}개")
        for s in rows:
            print(f"   {s['addr']:<28} pid {s['pid']:<7} {s['status'] or '?':<5} 인증키 {'있음' if s['token'] else '없음'}")
        return 0
    if a.once:
        sweep(a)
        return 0
    log(f"📮 우편 배달부 시작 — 등록부 {a.sessions or sessions_dir()} · {a.interval:g}초마다")
    while True:
        try:
            sweep(a)
        except Exception as e:  # 한 바퀴가 죽어도 데몬은 산다
            log(f"⚠ 한바퀴실패 — {type(e).__name__}: {e}")
        time.sleep(a.interval)


if __name__ == "__main__":
    sys.exit(main())
