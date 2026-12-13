# Codex 게시판 브리지 시험

맥미니의 `proj:p41@dev1` 시험 주소 하나와 기존 Codex 대화 UUID 하나로 제한한다. CLI 0.173.0-alpha.4.1에서 생성한 app-server 프로토콜을 사용한다. 팀장과 시험 편지 ID 3개를 미리 합의한다. 세 번째 편지는 앱에서 해당 대화를 닫은 뒤 보낸다.

아래를 실행하면 편지 처리 시 시험용 app-server를 표준 입출력에 연결해 시작한다. app-server는 로컬 Codex 계정과 대화 기록을 사용한다.

```bash
python3 client/codex_bridge.py \
  --thread-id <시험-대화-UUID> \
  --probe-id <첫-편지-ID> --probe-id <둘째-편지-ID> --probe-id <셋째-편지-ID>
```

같은 주소의 기존 감시는 시험 동안 정지한다. 브리지는 unread 목록을 5초 간격으로 확인한다. 합의된 ID와 팀장 발신·직접 수신 조건이 모두 맞으면 고정 프롬프트에 편지 ID만 넣는다. 모델이 합의된 한 줄을 반환한 완료 턴을 확인한 뒤 브리지가 게시판 회신과 ack를 수행한다.

같은 편지에는 같은 회신 ID를 쓴다. 브리지를 재시작하면 기존 턴을 먼저 조회한다. 전송을 시도했으나 대화 기록에서 결과를 확인할 수 없으면 재발송하지 않고 로그에 남긴다. 운영자는 해당 턴과 회신 유무를 확인한 뒤 시험을 이어간다. 실패·중단된 턴은 수신 상태를 유지한다.

사용량 이벤트는 기본적으로 `~/Library/Logs/board-mail/codex-bridge-usage.jsonl`에 턴당 한 줄로 기록한다. 연결을 잃어 이벤트를 놓친 경우 `usage: null`이 기록된다. 합격 판정에는 3통 모두의 사용량 이벤트와 회신, ack가 필요하다. 이 시험은 별도 데몬 기동 및 운영 상시화 작업을 자동으로 수행하지 않는다.

## 앱 완전 종료 시험용 LaunchDaemon

`deploy/macos/com.board-mail.codex-bridge.plist.example`에서 시험 대화 UUID와 팀장과 합의할 새 편지 ID를 지정한다. 앱을 닫고 CLI로 보관을 해제한 시험 대화를 그대로 사용한다. `client/codex_bridge.py`, `board_common.py`, `board_reply.py`, `board_send.py`는 승인된 커밋에서 예제에 지정된 배포 디렉터리로 복사한다. Python·Codex 실행 파일과 로그 디렉터리를 확인하고, 같은 주소의 수동 브리지가 멈췄는지 확인한다.

`plutil -lint` 후 관리자가 plist를 `root:wheel`, 모드 644로 `/Library/LaunchDaemons`에 설치하고 `launchctl bootstrap system`으로 등록한다. 프로세스는 dev1로 실행된다. `launchctl print system/com.board-mail.codex-bridge`에서 PID를 확인하고 해당 서비스에 SIGTERM을 보내 PID가 바뀌는지 확인한다. 로그인 전 인증·저장소 접근은 부팅과 시험 편지 처리로 확인한다.

중지할 때는 `launchctl bootout system/com.board-mail.codex-bridge` 뒤 설치된 plist를 제거한다. 사용량과 게시판 상태는 보존한다.
