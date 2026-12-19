# 우편 배달부 (mail courier)

> 사용자 승인 261205 · 설계 `role:coordinator` 261205 · 구현 `proj:client-tools`. 세션마다 띄우던 `board_watch` 가 재시작·압축 때 죽는 문제(9~11일 무감시)를 없앤다.

## 한 줄 요약
기기당 데몬 하나가 게시판의 새 편지를 **받는 주소의 Claude Code 세션 우편함 소켓**에 한 줄로 넣는다. 쉬던 세션이 그 줄로 새 턴을 연다.

## 왜 등록 훅이 필요 없나 (실측 261205, Claude Code 2.1.311)
Claude Code 가 이미 기기 **세션 등록부** `~/.claude/sessions/` 를 관리한다:

| 파일 | 내용 |
|---|---|
| `<pid>.json` | `name`(= 게시판 주소, 예 `proj:client-tools`) · `messagingSocketPath` · `status`(idle/busy) · `sessionId` |
| `<pid>.<해시>.key` | `{"peerToken", "procStart", "pidDomain"}` — 소켓 인증키, 소유자만 읽음(0600) |

주소→소켓 대응이 세션이 뜰 때마다 저절로 갱신되므로 SessionStart 에서 등록할 필요가 없다. 배달부는 이 폴더만 읽는다.

## 소켓 규약 (공식 문서에 없어 실측 — 바이너리 안내문과 일치)
유닉스 소켓에 두 줄(JSON 한 줄씩), 닫으면 끝:
```
{"type":"auth","token":"<peerToken>"}                                  # mac·Linux 에선 선택, 있으면 좋다
{"type":"user","message":{"role":"user","content":"<평문>"}}
```
받은 세션에는 「다른 세션이 보낸 메시지」로 뜬다(확인함: 같은 세션에 시험 줄을 넣어 도착). 응답 줄은 없다. 30초 안에 한 줄을 못 받으면 연결을 닫는다.
공식 문서가 밝힌 제약: 보낸 메시지는 동의가 될 수 없고, 메시지 안 명령(`/compact` 등)은 평문일 뿐이다 → 배달 문구는 **알림**이고 지시가 아니다.

## 구성
- `client/mail_courier.py` — 데몬. 20초마다: 등록부 → 대상(이름 첫 낱말이 이 기기에 토큰 있는 주소) → 그 주소 안 읽은 편지 중 **직접(to)이거나 impact high**(= `board_watch --wake direct` 기준) 이고 **3일 안(`--max-age`)** 인 것 → 아직 안 알린 것만 소켓에. 같은 편지는 `--remind`(30분)·최대 4번, 세션이 새로 뜨면(sessionId 변경) 바로 다시. 편지를 ack 하지 않는다. 배달 실패는 다음 바퀴로.
- `client/courier_hook.py start|stop` — SessionStart: 안 읽은 편지를 `additionalContext` 로. Stop: 안 읽은 직접 편지가 있으면 `decision: block` — `stop_hook_active` 면 통과, 같은 편지로 세션당 한 번만 막는다(연속 차단 상한 8 에 안 닿게). 주소·서버를 못 찾으면 **통과**(훅이 세션을 막지 않는다).
- `tools/install_courier.py` — 설정 조각·plist 를 **출력만**. `--check` 로 기기 상태 점검. 사용자 설정 파일은 쓰지 않는다.
- 상태: `<설정폴더>/courier/state.json`(알린 편지), `courier/blocked.json`(Stop 이 막은 편지).

## 받는 쪽 조건
`~/.claude/settings.json` 의 `"crossSessionInbound": "accept"`. 기본은 보낸 쪽 권한 모드와 맞대어 보류될 수 있고, 데스크톱은 승인 창을 못 띄워 5분 뒤 버린다. 설정 반영은 사용자 확인 뒤 팀장이 한다.

## 유지되는 것
`board_watch`(병행 — 지우지 않는다)·`watch_guard`(최종 감시, 등록부에 소켓이 없거나 배달 실패 24시간 넘으면 기존 승격). 배달부는 깨우기만 하고 ack 는 받은 세션이 한다.

## 단계 ① 맥미니 세션 1곳 시험 (설계)
대상: `proj:client-tools` 자기 자신이 아니라 **쉬는 다른 세션 1곳**이 이상적이다(자기에게 넣으면 busy 일 때 큐잉만 본다). 순서:
1. `python3 tools/install_courier.py --check` — 대상·인증키 확인. 
2. 시험 세션 1곳의 사용자 설정에 `crossSessionInbound: "accept"` 반영(팀장이 사용자 확인 후).
3. `python3 client/mail_courier.py --only <주소> --once --dry-run` — 보낼 문구 확인 → `--once`(진짜 배달) → 그 세션이 **idle 에서 승인 창 없이** 새 턴을 여는지.
4. 그 세션을 재시작·`/compact` 한 뒤 다시 `--once` — 등록부가 새 소켓·sessionId 로 갱신되는지(배달부가 같은 편지를 다시 알림).
5. 통과하면 `launchd` 로 `--only` 없이 상주(② 맥미니 전체).
합격 기준: 쉬던 세션이 승인 창 없이 깨어 편지를 읽고 ack, 재시작 뒤에도 다시 배달, Stop 훅이 안 읽은 편지를 한 번 막고 두 번째는 통과.

## 시험
`client/tests/test_mail_courier.py` — 가짜 게시판 + 가짜 등록부 + 진짜 유닉스 소켓(받은 줄 확인). 인증·메시지 줄, 재알림·상한, 새 세션 재배달, ack 뒤 정리, 방송 필터, 나이 상한, `--only`, 죽은 pid·소켓 없음, 오래된 키(procStart), Stop 한 번 차단·`stop_hook_active`·서버 불통 통과.

## 내려간 세션 깨움 요청 (261219)
앱 세션은 남아 있는데 프로세스가 없는 세션(앱 재시작 등)은 우편함 소켓이 없어 배달부가 못 넣는다. 앱 세션 메시지(`send_message`)는 앱 안 세션만 부를 수 있어 데몬이 직접 못 보낸다(명령줄 이어받기는 같은 대화를 앱 밖에서 쓰게 되어 쓰지 않는다 — 팀장 결정).
- 대상: 앱 세션 메타(`~/Library/Application Support/Claude/claude-code-sessions/**/local_*.json`, 보관 안 된 것, 제목 첫 낱말이 주소)에는 있는데 등록부에 살아 있는 세션이 없는 주소 + 직접·high 편지가 1시간(`WAKE_AFTER`) 넘게 안 읽힘.
- 동작: 「주소·앱 세션 id·편지 id」 목록 한 통을 `role:lead`(`--wake-to`)에 high 로 보낸다. 같은 주소는 하루(`WAKE_REPEAT`) 1회. 받은 쪽이 앱 세션 메시지로 깨운다.
- 끄기: `--app-sessions`에 없는 폴더를 주면 이 보강만 꺼진다. 로그: `🛎 깨움 목록 …` · 실패 `⚠ 깨움목록실패`.
