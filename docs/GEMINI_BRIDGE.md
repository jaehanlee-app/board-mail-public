# Gemini 상주 직원 브리지

주소마다 하나의 Antigravity ACP 프로세스와 대화를 유지한다. 게시판을 조회해
허용된 편지를 한 턴씩 처리하고, 직원이 올린 실제 회신의 ID·발신·수신·원편지
참조를 확인한 뒤 ack한다.

## 설정

사용자 소유의 0600 JSON 파일에 다음과 같이 지정한다. 활성 시각은 실제
전환 시각으로 바꾼다.

```json
{
  "agy": "/opt/homebrew/bin/agy",
  "turn_timeout": 900,
  "max_workers": 2,
  "server": null,
  "routes": [{
    "address": "proj:p43@dev1",
    "conversation_id": null,
    "allowed_senders": ["role:lead"],
    "active_since": "2026-12-20T00:00:00+09:00",
    "cwd": "/Users/user/work/gemini-trial",
    "writable_roots": ["/Users/user/Brain/_meta/handoffs"]
  }]
}
```

주소별 토큰은 기존 board-mail 설정에서 읽는다. 허용 발신자는 명시 목록 또는
`"roster"`로 지정한다. 대화 UUID를 지정하면 저장된 UUID보다 우선한다.
지정도 저장도 없으면 새 대화를 만들고 저장한다. 주소와 대화 UUID는 유일해야
하며 작업 폴더 및 추가 쓰기 폴더는 기존 절대 경로여야 한다.

```bash
python3 client/gemini_bridge.py --config ~/.config/board-mail/gemini-bridge.json
```

`--once`는 한 번만 조회하며 `--interval`은 조회 주기(기본 10초)를 지정한다.
설정 변경은 임시 파일 저장 후 rename으로 반영한다. 진행 중인 조회와 턴이
끝난 뒤 다시 읽으며 설정 오류가 생기면 발송을 보류한다.

## 안전 규칙

- 활성 시각 이후 허용 발신자가 해당 주소에 단독 수신으로 보낸 편지만 처리한다.
  본문은 32 KiB 이하의 0600 스냅샷으로 전달하고 처리 후 삭제한다.
- ACP 권한 요청은 read/search/fetch/think, 지정된 쓰기 경로 안의 edit,
  지정된 회신 파일을 사용하는 정확한 board_send 명령만 승인한다.
  나머지는 거절한다. 이 정책은 ACP 권한 요청에 적용된다.
- 회신 ID는 원편지 ID의 SHA-256 앞 32자에 gemini-bridge-reply-를 붙인다.
  직원에게 원편지 ack를 맡기지 않는다.
- 설정 파일 옆 state/의 배타 잠금과 SQLite 저널을 유지한다.
  발송 기록이 남은 편지는 재발송하지 않으며 기존 회신이 검증되면 ack한다.
  주소별 턴은 직렬이고 주소 간에는 max_workers까지 동시에 실행한다.

## 운영 및 문제 해결

`deploy/macos/com.board-mail.gemini-bridge.plist.example`의 사용자 홈,
배포 경로, Python 경로 및 설정 경로를 확인한다. 배포 폴더에 브리지,
codex_bridge.py, board_common.py, board_reply.py, board_send.py 및 의존하는
클라이언트 모듈을 함께 둔다. 로그 디렉터리를 미리 생성하고 plist를
`plutil -lint`로 검사한다. 관리자가 LaunchDaemon으로 설치 및 bootstrap하며
중지는 `launchctl bootout system/com.board-mail.gemini-bridge`, 재시작은
`launchctl kickstart -k system/com.board-mail.gemini-bridge`로 수행한다.
같은 설정의 수동 브리지는 먼저 중지한다.

로그는 ~/Library/Logs/board-mail/에 있으며 사용량은 기본
gemini-bridge-usage.jsonl에 편지당 한 줄을 기록한다. usage_log로 변경할 수 있다.
대화 로드 실패는 대화 UUID를 확인한다. 새 대화를 자동 생성하지 않는다.
턴 시간 초과는 cancel을 보내고 미읽음으로 남긴다. 명시적인 시작 전 대화 사용 중
오류는 다음 조회에서 재시도한다. 이전 발송 결과 불명은 대화와 실제 회신을
운영자가 확인해야 한다. 저널과 대화 ID를 보존한 채 재시작한다.
