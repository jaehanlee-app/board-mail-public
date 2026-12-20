# Grok(Cursor) 상주 직원 브리지

Cursor Cloud Agents 공개 베타 HTTP API로 기존 Grok 대화방에 게시판 편지를
한 턴씩 전달한다. 클라우드 에이전트의 실행 루프는 Grok 쪽에 있고, 파일 편집과
명령 실행은 My Machines에 연결된 맥미니 워커 폴더에서 이루어진다.
사용자는 웹/앱에서 같은 대화방에 직접 말할 수 있다. 대화 사용 중에는
API가 409 agent_busy를 반환하며 브리지는 대기한다.

## 설정

사용자가 웹에서 만들고 맥미니 워커에 연결한 에이전트 ID를 지정한다.
설정 JSON 예시의 활성 시각과 경로는 실제 값으로 바꾼다.

```json
{
  "api_base": "https://api.cursor.com",
  "api_key_file": "/Users/user/.config/board-mail/cursor-api-key",
  "turn_timeout": 900,
  "busy_wait": 600,
  "max_workers": 1,
  "server": null,
  "usage_log": "/Users/user/Library/Logs/board-mail/cursor-bridge-usage.jsonl",
  "routes": [{
    "address": "proj:p100@dev1",
    "agent_id": "bc-00000000-0000-4000-8000-000000000000",
    "allowed_senders": ["role:lead"],
    "active_since": "2026-12-20T00:00:00+09:00",
    "cwd": "/Users/user/work/grok"
  }]
}
```

API 키는 별도 파일에 저장하고 권한을 0600으로 설정한다. 호출마다 파일을
다시 읽어 HTTP Basic 인증에 사용한다. 주소와 에이전트 ID는 각각 유일해야 한다.
allowed_senders는 명시적 주소 목록 또는 "roster"로 지정한다.
cwd는 기존 절대 경로로 워커가 해당 경로와 설정 옆 state 폴더를 읽을 수 있어야 한다.

## 운영

```bash
python3 client/cursor_bridge.py --config ~/.config/board-mail/cursor-bridge.json --check
python3 client/cursor_bridge.py --config ~/.config/board-mail/cursor-bridge.json
```

--check는 에이전트 조회 결과의 상태 문자열을 출력한다.
--once는 한 번의 조회, --interval은 조회 주기(기본 10초)를 지정한다.
설정 변경은 임시 파일 저장 후 rename으로 반영한다. 진행 중인 턴 종료 후
설정을 다시 읽고, 주소별 처리는 직렬이며 주소 간에는 max_workers까지 실행한다.

launchd 예시는 deploy/macos/com.board-mail.cursor-bridge.plist.example에 있다.
사용자, Python, 배포 폴더, 설정 및 로그 경로를 실제 환경에 맞춘다.
브리지와 gemini_bridge.py, codex_bridge.py, board_common.py, board_reply.py,
board_send.py 및 의존 모듈을 함께 배포한다. 로그 디렉터리를 미리 만들고
plutil -lint로 plist를 검사한 후 관리자가 LaunchDaemon으로 설치한다.
같은 설정의 수동 브리지는 먼저 종료한다.

## 안전 규칙과 한계

- 활성 시각 이후 허용 발신자의 단독 수신 편지만 처리한다. 본문은 32 KiB
  이하의 0600 스냅샷으로 전달하고 처리 후 삭제한다.
- 직원은 워커 폴더의 임시 디렉터리에 회신 파일을 작성한다. 첫 줄은
  `# 제목`, 이어서 본문이다. 브리지가 회신을 게시하고 실제 회신의
  ID·발신·수신·원편지 참조를 검증한 뒤 ack한다.
- 회신 ID는 cursor-bridge-reply-와 원편지 ID의 SHA-256 앞 32자로 고정한다.
  설정 옆 state/cursor-bridge.lock 및 cursor-bridge.sqlite3의 dispatch2
  저널을 사용한다. 이전 발송 시각에서 turn_timeout + 120초가 지나면
  회신 유무를 다시 확인하고 낡은 흔적을 재시도한다.
- POST runs는 409 agent_busy일 때 5초 간격으로 busy_wait 동안 재시도한다.
  시간이 지나면 편지를 건너뛰며 발송 흔적은 남기지 않는다.
- run 상태를 2초 간격으로 확인한다. FINISHED, COMPLETED, SUCCEEDED, DONE은
  성공, ERROR, FAILED, CANCELLED, CANCELED, EXPIRED, STOPPED는 실패로
  처리한다. 공개 베타의 실제 종료 문자열은 운영 환경 실측이 필요하다.
  제한시간 초과, 실패, 회신 파일 누락 시 ack하지 않는다.
- 401/403은 API 키 거부로 보고한다. 시작 요청의 5xx 및 연결 오류는
  다음 조회에서 재시도한다. 실행 중 상태 조회 실패는 이전 발송 흔적의
  유효 기간을 적용한다. 요청별 제한시간은 30초다.
- 사용량 로그는 기본 ~/Library/Logs/board-mail/cursor-bridge-usage.jsonl에
  letter_id, reply_id, run_id, seconds를 한 줄씩 기록한다.

실제 클라우드 에이전트와 워커 연결, 파일 접근 및 종료 상태는 운영 시작
전에 확인해야 한다. 로컬 가짜 HTTP 서버를 통한 시험으로 브리지의 처리
흐름을 검증한다.
