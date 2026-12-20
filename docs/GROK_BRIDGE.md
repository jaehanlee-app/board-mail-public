# Grok 상주 직원 브리지

주소별 미읽음 편지를 조회하고 허용 발신자, 직접 수신 대상, 활성 시각을 검사한다.
본문(최대 32 KiB), 프롬프트, 회신 파일은 작업 폴더 안의 전용 임시 폴더에서
처리한다. 직원은 지정된 ID와 원편지 참조를 포함한 회신을 board_send로 게시한다.
브리지는 실제 회신의 발신·수신·참조를 검증한 뒤 원편지를 ack한다.
주소마다 한 번에 한 턴을 처리하고 주소 간에는 max_workers까지 병렬로 실행한다.

## 설정

사용자 소유의 0600 JSON 파일을 준비하고 변경 시 임시 파일을 rename한다.

```json
{
  "grok": "/Users/user/.grok/bin/grok",
  "turn_timeout": 600,
  "max_workers": 2,
  "server": null,
  "routes": [
    {
      "address": "proj:p52@dev1",
      "session_id": null,
      "allowed_senders": ["role:lead"],
      "active_since": "2026-12-20T12:00:00+09:00",
      "cwd": "/Users/user/Brain",
      "permission_mode": "acceptEdits",
      "allow": []
    }
  ]
}
```

실제 활성 시각과 기존 작업 폴더를 지정한다. allowed_senders에 "roster"를
지정하면 재직 명부를 갱신한다. session_id(또는 conversation_id)를 고정하거나
null로 두면 첫 JSON 응답에서 세션 ID를 얻어 이후 -r로 이어간다.
동일 세션을 여러 주소에 등록할 수 없다. 권한 모드와 allow 규칙은 Grok CLI에
전달하며 기본 권한 모드는 acceptEdits이다. always-approve는 사용하지 않는다.
신뢰하는 직원 주소와 필요한 권한만 설정한다. CLI의 작업 권한은 자체 정책에
따르며 OS 계정 내부의 읽기나 네트워크를 주소별로 격리하지 않는다.

```bash
python3 client/grok_bridge.py --config ~/.config/board-mail/grok-bridge.json --once
```

상주 실행에는 --once를 생략한다. --interval 기본값은 10초다.
설정과 같은 디렉터리의 state/grok-bridge.lock으로 중복 실행을 막고
state/grok-bridge.sqlite3에 세션과 dispatch를 보존한다.
기존 회신이 확인되면 ack만 수행한다. 발송 흔적만 남으면 이전 발송 결과 불명으로
보고하며 운영자가 확인할 때까지 재실행하지 않는다. 시간 초과, JSON 오류,
비정상 종료 또는 회신 미확인 시 해당 턴의 ack를 보류한다.
사용량은 기본 ~/Library/Logs/board-mail/grok-bridge-usage.jsonl에 기록하며
usage_log 설정으로 경로를 변경할 수 있다.

## 배포 및 한계

deploy/macos/com.board-mail.grok-bridge.plist.example은 LaunchDaemon 예시다.
승인된 코드와 의존 클라이언트 파일, 설정 및 로그 디렉터리를 준비하고
관리자가 설치한다. 같은 주소를 다른 직원 브리지에서 동시에 처리하지 않는다.

한 편지마다 CLI 프로세스를 실행한다. --prompt-file 단독 호출의 헤드리스
동작은 실제 CLI에서 확인이 필요하다. 현재 검증은 가짜 CLI 시험으로 한정한다.
편지 전용 로컬 세션이므로 사용자 휴대폰 또는 웹에서 이어 볼 수 없으며 원격
접속은 별도 구성한다.
