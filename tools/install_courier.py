#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""우편 배달부 설치 안내 — 설정 조각과 launchd plist 를 **출력만** 한다. 사용자 설정 파일은 쓰지 않는다 (사용자 승인 261205).

    python3 tools/install_courier.py                 # 이 기기용 훅 조각 + plist 를 찍는다
    python3 tools/install_courier.py --python /usr/bin/python3 --repo /Users/user/dev/board-mail
    python3 tools/install_courier.py --check         # 지금 기기 상태 점검(세션 수·대상 수·인증키 유무)

넣는 일은 사람이(또는 사용자 확인을 받은 팀장이):
  · 훅 조각 → ~/.claude/settings.json 의 "hooks" 에 합친다(이미 있는 SessionStart·Stop 항목은 배열에 **추가**).
  · "crossSessionInbound": "accept" → 같은 파일. 이게 없으면 쉬는 세션이 승인 창을 못 띄워 5분 뒤 편지를 버린다.
  · plist → ~/Library/LaunchAgents/com.board-mail.courier.plist 후 `launchctl bootstrap gui/$(id -u) <plist>`.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "client"))

PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.board-mail.courier</string>
  <key>ProgramArguments</key>
  <array>
    <string>{python}</string>
    <string>{repo}/client/mail_courier.py</string>
    <string>--interval</string><string>20</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>{home}/Library/Logs/board-mail-courier.log</string>
  <key>StandardErrorPath</key><string>{home}/Library/Logs/board-mail-courier.log</string>
</dict>
</plist>
"""


def settings_snippet(python, repo):
    hook = f"{python} {repo}/client/courier_hook.py"
    return {
        "crossSessionInbound": "accept",
        "hooks": {
            "SessionStart": [{"matcher": "startup|resume|clear|compact",
                              "hooks": [{"type": "command", "command": f"{hook} start", "timeout": 10}]}],
            "Stop": [{"hooks": [{"type": "command", "command": f"{hook} stop", "timeout": 10}]}],
        },
    }


def check():
    import board_common as bc
    import mail_courier as mc
    reg = mc.read_registry()
    tg = mc.targets()
    print(f"📮 등록부 {mc.sessions_dir()}")
    print(f"   살아 있는 세션 {len(reg)} · 배달 대상(이 기기에 토큰 있는 주소) {len(tg)}")
    noaddr = [s["name"] for s in reg if not mc.address_of(s["name"])]
    print(f"   주소 아닌 이름 {len(noaddr)}" + (f": {', '.join(n[:24] for n in noaddr[:6])}" if noaddr else ""))
    nokey = [s["addr"] for s in tg if not s["token"]]
    print(f"   인증키 없음 {len(nokey)}" + (f": {', '.join(nokey)}" if nokey else ""))
    print(f"   배달 기록 {bc.load_json(mc.state_file(), {}) and len(bc.load_json(mc.state_file(), {})) or 0}개 주소")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="우편 배달부 설치 안내(출력만)")
    ap.add_argument("--python", default="/usr/bin/python3")
    ap.add_argument("--repo", default=REPO)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    if a.check:
        return check()
    print("# 1) ~/.claude/settings.json 에 합칠 조각 (사용자 확인 뒤 넣는다 — 이 도구는 쓰지 않는다)")
    print(json.dumps(settings_snippet(a.python, a.repo), ensure_ascii=False, indent=2))
    print("\n# 2) ~/Library/LaunchAgents/com.board-mail.courier.plist")
    print(PLIST.format(python=a.python, repo=a.repo, home=os.path.expanduser("~")))
    print("# 3) 띄우기:  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.board-mail.courier.plist")
    return 0


if __name__ == "__main__":
    sys.exit(main())
