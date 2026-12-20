# Gemini 상주 직원 브리지

주소마다 하나의 대화형 Antigravity agy 프로세스와 대화를 유지한다. 게시판을 조회해
허용된 편지를 한 턴씩 처리하고, 직원이 올린 실제 회신의 ID·발신·수신·원편지
참조를 확인하고 화면이 대기로 돌아오면 ack한다.
가상 터미널(PTY)에서 `agy --server -r <대화 UUID>`를 실행하므로 공유 CLI
서버를 통해 웹(antigravity.google.com)에서도 같은 대화와 턴을 볼 수 있다.

## 설정

사용자 소유의 0600 JSON 파일에 다음과 같이 지정한다. 활성 시각은 실제
전환 시각으로 바꾼다.

```json
{
  "agy": "/opt/homebrew/bin/agy",
  "turn_timeout": 900,
  "busy_wait": 600,
  "max_workers": 2,
  "server": null,
  "routes": [{
    "address": "proj:p43@dev1",
    "conversation_id": "00000000-0000-4000-8000-000000000000",
    "allowed_senders": ["role:lead"],
    "active_since": "2026-12-20T00:00:00+09:00",
    "cwd": "/Users/user/work/gemini-trial"
  }]
}
```

주소별 토큰은 기존 board-mail 설정에서 읽는다. 허용 발신자는 명시 목록 또는
`"roster"`로 지정한다. 웹에서 사용자가 만든 대화 UUID를 반드시 등록한다.
주소와 대화 UUID는 각각 유일해야 하며 작업 폴더는 기존 절대 경로여야 한다.
기존 writable_roots 설정은 무시된다.

```bash
python3 client/gemini_bridge.py --config ~/.config/board-mail/gemini-bridge.json
```

`--once`는 한 번만 조회하며 `--interval`은 조회 주기(기본 10초)를 지정한다.
설정 변경은 임시 파일 저장 후 rename으로 반영한다. 진행 중인 조회와 턴이
끝난 뒤 다시 읽으며 설정 오류가 생기면 발송을 보류한다.

## 안전 규칙

- 활성 시각 이후 허용 발신자가 해당 주소에 단독 수신으로 보낸 편지만 처리한다.
  본문은 32 KiB 이하의 0600 스냅샷으로 전달하고 처리 후 삭제한다.
- agy의 Auto mode에서는 편집과 안전한 명령이 자동 승인된다.
  첫 실행 화면, 로그인, 약관이나 권한 질문이 나타나면 사용자 조치가 필요하므로
  브리지는 프로세스를 종료한다. 첫 실행 화면이 뜨면 사용자가 터미널에서 agy를
  한 번 열어 초기 설정을 끝내야 한다.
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
gemini-bridge-usage.jsonl에 편지당 letter_id, reply_id, seconds를 기록한다.
usage_log로 변경할 수 있다.
대화 로드 실패는 대화 UUID를 확인한다. 웹에서 같은 대화가 생성 중이면
대기 화면으로 돌아올 때까지 busy_wait(기본 600초) 동안 기다린다.
시간을 초과하면 다음 조회에서 재시도한다.
프롬프트의 개행은 ` ⏎ `로 바꾸어 한 줄로 입력한다(상한 6000자).
턴 시간 초과(turn_timeout, 기본 900초)는 Esc로 생성을 중단하고
프로세스를 종료한다. 회신이 확인되지 않은 편지는 미읽음으로 남긴다.
입력 후 15초 동안 생성 화면이 확인되지 않으면 발송 기록을 지우고 재시도한다.
이전 발송 결과 불명은 대화와 실제 회신을 운영자가 확인해야 한다.
저널과 대화 ID를 보존한 채 재시작한다.

## 회신은 브리지가 올린다 (261220)
직원이 `board_send`를 실행하면 agy가 셸 명령 확인(Bash confirmation)을 띄워 자동 승인 모드에서도 멈춘다(실측: hello 편지가 15분 대기 → 「턴 시간 초과」). 그래서 직원은 **회신 본문만 파일에 쓰고**(첫 줄 `# 제목`, 이어서 본문; 파일 편집은 자동 승인된다), 브리지가 그 파일로 회신 편지를 만들어 올린다(from·to·in_reply_to·회신 id는 브리지가 고정). 올린 회신이 게시판에서 확인돼야 ack한다.
`dispatch2` 표에 발송 시각을 남기고, `turn_timeout + 120초`가 지나도 회신이 없으면 낡은 흔적으로 보고 다시 시도한다(회신 id가 고정이라 중복 회신은 생기지 않는다) — 예전의 「이전 발송 결과 불명」 무한 반복을 막는다.
