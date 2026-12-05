#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""우편 배달부 훅 — Claude Code 세션의 SessionStart · Stop 훅에서 부른다 (사용자 승인 261205).

    python3 client/courier_hook.py start   # SessionStart: 안 읽은 직접 편지 수를 additionalContext 로
    python3 client/courier_hook.py stop    # Stop: 안 읽은 직접 편지가 있으면 턴을 막고 먼저 처리시킨다

훅은 stdin 으로 JSON(session_id 등)을 받는다. 이 세션의 게시판 주소는 **세션 등록부**의 이름(`proj:x`)에서 sessionId 로 찾는다 —
등록 명령이 따로 없다. 주소를 못 찾거나 서버가 안 되면 **아무것도 하지 않고 통과**한다(훅이 세션을 막으면 안 된다).

Stop 훅 안전장치: `stop_hook_active` 가 true 면 통과(무한 차단 방지), 같은 편지로는 세션당 **한 번만** 막는다
(편지를 일부러 안 읽고 끝내려 해도 두 번째는 통과 — Claude Code 의 연속 차단 상한 8회에 닿지 않게).
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import board_common as bc  # noqa: E402
import mail_courier as mc  # noqa: E402

PRIVATE_NOTE = "(이 줄은 알림이다 — 편지 내용이 아니다. 읽는 법: board_inbox --show → 처리 → --ack)"


def my_address(session_id, directory=None):
    if not session_id:
        return None
    for s in mc.read_registry(directory):
        if s["sid"] == session_id:
            return mc.address_of(s["name"])
    return None


def unread(addr, server=None):
    try:
        return mc.unread_for(bc.Client(server, bc.token_for(addr), timeout=5), addr)
    except (bc.Unreachable, bc.ApiError):
        return []


def blocked_path():
    return os.path.join(bc.config_dir(), "courier", "blocked.json")


def start(data, server=None, directory=None):
    addr = my_address(data.get("session_id"), directory)
    if not addr:
        return None
    letters = unread(addr, server)
    if not letters:
        return None
    ctx = mc.compose(addr, letters)
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ctx}}


def stop(data, server=None, directory=None):
    if data.get("stop_hook_active"):
        return None
    sid = data.get("session_id") or ""
    addr = my_address(sid, directory)
    if not addr:
        return None
    letters = unread(addr, server)
    st = bc.load_json(blocked_path(), {})
    seen = set(st.get(sid) or [])
    new = [l for l in letters if l["id"] not in seen]
    if not new:
        return None
    st[sid] = sorted(seen | {l["id"] for l in new})
    if len(st) > 200:                       # 오래된 세션 기록은 잘라 낸다
        st = dict(list(st.items())[-100:])
    bc.save_json(blocked_path(), st)
    return {"decision": "block", "reason": f"안 읽은 편지 {len(new)}통 — 먼저 처리하라.\n" + mc.compose(addr, new)}


def main(argv=None, stdin=None):
    argv = sys.argv[1:] if argv is None else argv
    mode = argv[0] if argv else ""
    try:
        data = json.load(stdin or sys.stdin)
    except ValueError:
        data = {}
    try:
        out = {"start": start, "stop": stop}[mode](data)
    except KeyError:
        print("usage: courier_hook.py start|stop", file=sys.stderr)
        return 2
    except Exception:       # 훅이 세션을 막지 않게 — 무엇이든 통과
        return 0
    if out:
        sys.stdout.write(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
