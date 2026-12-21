# 예약 편지

상주 Codex·Gemini·Grok 직원에게 정해진 KST 시각에 게시판 편지를 보낸다.
스케줄러는 한 번 실행하고 종료하며 launchd가 60초마다 다시 실행한다.
게시판의 기존 배달·깨움 경로를 이용한다.

## 설정

`~/.config/board-mail/scheduler-jobs.json` 예시. 아래 주소와 시각,
데스크 호 발간일은 모두 예시일 뿐이다. 실제 직원 주소와 발간 일정에 맞춰 수정한다.
데스크 10곳을 한 통의 수신자로 지정한 예이며, 서로 다른 발간일이라면 작업을 나눈다.

```json
{
  "jobs": [
    {
      "name": "desk-issue",
      "cron": "0 9 1,15 * *",
      "from": "role:lead",
      "to": ["role:desk-01", "role:desk-02", "role:desk-03", "role:desk-04", "role:desk-05",
             "role:desk-06", "role:desk-07", "role:desk-08", "role:desk-09", "role:desk-10"],
      "cc": [],
      "subject": "[예약] {date} 데스크 호 발간",
      "body": "{date} 발간일입니다. 각 데스크의 호를 준비해 주세요.",
      "impact": "medium",
      "for_program": "teams",
      "enabled": true,
      "max_catchup_minutes": 180
    },
    {
      "name": "mailroom-daily",
      "cron": "0 9 * * *",
      "from": "role:lead",
      "to": ["role:r31"],
      "subject": "[예약] {date} 우편실 정례",
      "body": "{weekday}요일 {time} 우편실 정례 업무를 진행해 주세요.",
      "impact": "medium",
      "for_program": "teams"
    },
    {
      "name": "rhythm-daily",
      "cron": "0 10 * * *",
      "from": "role:lead",
      "to": ["role:r42"],
      "subject": "[예약] {date} rhythm 일과",
      "body": "{date} 일과를 시작해 주세요.",
      "impact": "medium",
      "for_program": "teams"
    }
  ]
}
```

각 작업의 name은 유일해야 하고 영문·숫자·`_.-`를 사용한다.
`enabled` 기본값은 true, `max_catchup_minutes` 기본값은 180이다.
보내는 주소는 해당 게시판 토큰을 가진 주소만 쓴다.
토큰은 기존 `board_common.token_for` 규칙대로 설정하며 JSON에 넣지 않는다.

cron은 분·시·일·월·요일의 5필드다. 범위는 각각 0–59, 0–23,
1–31, 1–12, 0–7이다. 0과 7은 일요일이다.
`*`, 숫자, 쉼표 목록, 범위, `*/n`, `a-b/n`, `a/n`을 지원한다.
일과 요일을 모두 제한하면 둘 중 하나가 맞는 날에 발송한다.
직원이 주말에 쉬면 요일을 `1-5`로 지정한다(예: `0 9 * * 1-5`).
JAN, MON, @daily 같은 별칭은 지원하지 않는다.

제목과 본문에서 `{date}`, `{yymmdd}`, `{time}`, `{weekday}`, `{name}`을
예약 시각과 작업 이름으로 치환한다. 그 밖의 중괄호 표현은 그대로 둔다.

## 시험 및 운영

저장소 루트에서 다음과 같이 설정을 확인한다.

```sh
python3 client/board_scheduler.py --config ~/.config/board-mail/scheduler-jobs.json --list
python3 client/board_scheduler.py --config ~/.config/board-mail/scheduler-jobs.json --dry-run --now 2026-12-21T09:00:00+09:00
```

`--list`는 각 작업의 다음 예약 시각 3개를 출력하고, `--dry-run`은 발송 결과를
시험 출력한다. 두 옵션 모두 상태와 게시판을 변경하지 않는다.
`--now`에 오프셋이 없으면 KST로 해석한다.

운영 시 `deploy/macos/com.board-mail.scheduler.plist.example`을
`~/Library/LaunchAgents/com.board-mail.scheduler.plist`로 복사하고,
Python·스크립트·설정·로그의 절대 경로에서 USER와 경로를 실제 값으로 바꾼다.
launchd는 경로의 물결표를 확장하지 않는다. 로그 디렉터리를 먼저 만든다.
설정과 발신 토큰을 확인한 뒤 다음 명령으로 등록한다.

```sh
mkdir -p ~/Library/Logs/board-mail ~/Library/LaunchAgents
plutil -lint ~/Library/LaunchAgents/com.board-mail.scheduler.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.board-mail.scheduler.plist
launchctl print gui/$(id -u)/com.board-mail.scheduler
```

정지할 때는 `launchctl bootout gui/$(id -u)/com.board-mail.scheduler`를 실행한다.
로그는 `~/Library/Logs/board-mail/scheduler.out.log` 및 `scheduler.err.log`에 쌓인다.

첫 실행은 현재 분부터 처리한다. 이후 상태 파일 `<설정폴더>/state/scheduler.json`의
작업별 last_fired를 기준으로 오래된 예약부터 보충 발송한다.
보충 한도를 넘은 예약은 ⏹ 놓침으로 기록한다. 서버 불통이면 실패한 예약부터
다시 시도하며, 4xx 거절은 기록하고 다음 예약으로 넘어간다.
동일 작업·시각의 편지 ID는 고정되어 중복 전송이 서버에서 무시된다.
작업 이름을 유지해야 이전 상태와 편지 ID를 이어 쓴다.
종료 코드는 0 정상, 1 서버 불통, 2 설정·작업 오류 또는 서버 거절이다.
