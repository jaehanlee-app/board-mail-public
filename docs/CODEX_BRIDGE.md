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

## 직원 대화 깨움

probe-4는 기존 시험 UUID·시험 설정으로 먼저 확인한다. 성공 뒤 설치 담당자가 같은 서비스의 인자만 직원 설정으로 교체한다. 동시에 하나의 주소와 대화만 활성화한다. 사용자가 직원 채팅에서 **⋯ → 보관**을 누르고 macOS ChatGPT 앱을 **⌘Q**로 종료한 뒤, 설치 담당자가 `codex unarchive <직원-UUID>`를 실행한다. 해당 채팅은 앱에서 다시 열지 않는다.

기존 plist에서 `--thread-id` 값을 직원 UUID로 바꾸고 `--allowed-sender role:lead --active-since <시간대가-포함된-개시시각>`을 추가한다. 예시 시각은 `2026-12-13T15:00:00+09:00`이며 실제 전환 시각을 기록한다. 첫 시험은 `--probe-id <합의한-직원-편지-ID>`로 하나만 허용한다. 가입 시각 전 편지, 다른 발신자, 방송과 참조의 편지는 처리하지 않는다. 직원 시험이 합격한 뒤 팀장 승인에 따라 편지 ID 제한을 뺄 수 있다.

원문은 사용자만 읽을 수 있는 임시 파일에 두고 턴 프롬프트에는 편지 ID와 파일 경로만 넣는다. 파일은 처리 뒤 삭제하며 다음 프로세스 기동 때 남은 파일도 제거한다. 직원 모드에서 모델은 편지를 읽고 요약을 해당 채팅에 남긴다. 게시판에는 고정 확인 문구만 게시하고 ack한다. 파일을 읽지 못했거나 처리 결과가 불분명하면 게시판에 미읽음으로 남는다. 32 KiB를 넘는 본문은 수동으로 처리한다.

board-client의 독립 감시 기능에는 launchd 서비스 상태, 마지막 성공한 게시판 조회 시각, 미읽음 편지의 나이를 결합할 수 있다. PID만으로는 기록자 충돌을 잡을 수 없으므로 별도 상태 신호와 주소별 알림을 후속 변경으로 추가한다.

## 상주 실업무 모드

시험 모드와 실업무 모드를 같은 주소에서 동시에 띄우지 않는다. dev1가 소유한 0600 JSON
설정에 값을 지정한다. 변경은 **임시 파일에 저장 후 rename**으로 반영한다.
기존 실행은 마친 뒤 새 설정을 읽는다. 잘못된 설정은 발송을 보류하고 로그를 남긴다.

```json
{
  "codex": "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
  "max_workers": 2,
  "turn_timeout": 300,
  "routes": [
    {
      "address": "proj:p41@dev1",
      "thread_id": "01a26962-b07a-76f0-8ed2-4b9165cef1c3",
      "allowed_senders": ["role:lead"],
      "active_since": "2026-12-14T12:00:00+09:00",
      "cwd": "/Users/user/Brain",
      "writable_roots": []
    }
  ]
}
```

예시 활성 시각을 실제 전환 시각으로 바꾼다. 주소마다 대화 UUID와 허용 발신 목록을 별도로
설정한다. 같은 주소 또는 UUID를 중복 등록할 수 없다. 주소 토큰은 기존 절차로 발급한다.
작업 폴더와 추가 리포 폴더를 workspace-write로 지정한다. 직원의 board_send 호출을 위해
턴의 네트워크를 허용한다. 승인 창은 열지 않으며, 이 샌드박스는 네트워크를 게시판 도메인으로
한정하거나 같은 OS 계정 안의 읽기를 주소별로 격리하지 않는다. 팀장이 신뢰하는 주소만 등록한다.

`com.board-mail.codex-bridge.staff.plist.example`는 `--config`의 경로 하나를 사용한다.
관리자 설치는 이 plist로 한 번 교체할 때 필요하다. 실행 코드와 설정 파일을 먼저 준비한 뒤
기존 서비스 bootout, 새 plist 설치, bootstrap 순으로 적용한다. 별도 주소 등록과 허용 발신 변경은
설정 파일을 수정하면 된다. 오류 시 이전 plist를 복구한다.

직원은 고정 회신 ID와 원편지 ID를 포함해 board_send로 회신한다. 브리지는 실제 게시판 회신의
발신·수신·참조를 확인한 뒤 원편지를 ack한다. 미확인 회신은 미읽음으로 유지된다. 시작 결과가
불명확하거나 앱이 대화 기록권을 갖고 있을 때 기존 안전장치를 유지한다. 여러 주소의 턴은
동시에 돌 수 있으나 같은 주소는 한 번에 한 턴을 처리한다.
