# 팀 내부 게시판 (team board)

팀 기기 안에 **같은 게시판 프로그램을 한 벌 더** 띄우고, 중계기로 본 게시판과 잇는다. 설계: `_meta/team-infra/team-board-design.md`(볼트).

```
팀원 세션 ──▶ 팀 게시판(server.app · 루프백 · 팀 DB) ◀──▶ team_relay.py ──▶ 본 게시판
                  ▲ watch_guard(10분)                        (팀원 본 토큰으로만)
```

## 설치 한 줄
```bash
python3 tools/install_team_board.py --team tfm --members addresses.txt --main-url http://100.x.y.z:8787 --lead proj:p36
```
- `addresses.txt` = 팀원 주소(한 줄에 하나, `#` 주석). 팀원마다 **본 게시판 토큰 파일**이 `~/.config/board-mail/tokens/<주소>` 에 있어야 팀 밖으로 편지가 나간다(번들 `place_token.sh` 가 둔 것). **본 관리자 토큰은 쓰지 않는다.**
- 만드는 것: 데이터 폴더(DB·로그·설정) · 팀 설정 폴더(팀 토큰 0600·관리자 토큰 0600·`team_env.sh`) · launchd 3개(서버·중계기 KeepAlive, 탐지기 10분).
- 다시 돌려도 안전(포트·토큰 유지). `--dry-run` 계획만 · `--no-start` 파일만 · `--uninstall` 내림(데이터·토큰 보존) · `--check` 점검.
- 점검: `python3 tools/install_team_board.py --team tfm --members addresses.txt --main-url … --check` — 팀 서버 건강 · 팀 안 왕복 · 본 게시판 건강·각 팀원 본 토큰 · launchd · 중계기 대기.
- 팀원 세션은 `source <팀 설정 폴더>/team_env.sh` — `BOARD_MAIL_HOME` 만 바뀐다. 기존 `board_watch/send/inbox/reply` 가 그대로 팀 게시판을 본다(본 토큰과 섞이지 않게 설정 폴더가 따로다).

- **`~/Library/LaunchAgents`가 root 소유인 기기(예: dev3)**: `--prefix <폴더>`로 plist 만 거기에 만들고, `launchctl bootstrap gui/$(id -u) <plist>`를 손으로 한다(해제는 `bootout`). `--check`의 본 토큰 확인은 공개 관문 속도 제한(분당 120/기기)을 피해 0.5초 간격으로 순차 호출하고, 429 면 Retry-After 만큼 쉬고 1회 다시 해 본다.

## 중계 규칙
| 방향 | 규칙 |
|---|---|
| 나가기 | to/cc 에 **팀 밖 주소가 있는** 팀 편지 → 같은 id 로 본 게시판, 보낸 이의 본 토큰으로. 팀 안끼리·팀 안 `all` 방송은 팀 안에 머문다 |
| 들어오기 | 팀원이 **팀 게시판에서 대기 중일 때만** 그 주소로 본 긴 폴링 → 온 편지를 같은 id 로 팀 게시판에 |
| ack | 본 편지는 중계 때 ack 하지 않는다. 팀원이 팀 게시판에서 ack 하면 본 게시판에도 ack |
| 루프 | id 멱등 · `meta.relay` 표시된 편지는 되돌리지 않음 · 커서 저장(재시작 유지) |
| 첫 실행 | 본 게시판의 옛 안 읽은 편지는 전달하지 않고 커서만(`--backfill` 로 전달) |
| 본 서버 불통 | 나가기는 커서를 두고 멈췄다가 복구 뒤 이어서 · 토큰 없는 보낸 이는 `dead_letters` |

## 끊김 감시
- 팀 게시판에 `watch_guard` — 명단은 설치기가 만든 `roster.csv`(팀원 + `role:r28`). 기기 요약 편지는 `--lead`(팀 안 주소), 중계기가 끊기면 그 재장전 편지는 `--redirect role:r28=<lead>` 로 lead 에게.
- 중계기는 팀 게시판 `role:r28` 에서 대기한다(그래서 탐지기가 중계기 끊김을 잡는다).
- 본 게시판 탐지기에는 중계기의 **존재 미러**가 있다 — 팀원이 팀 게시판에서 대기하는 동안에만 본 게시판 긴 폴링이 걸려 「살아 있음」으로 보이고, 팀원 감시가 죽으면 같이 사라진다(가짜 생존 없음). 팀 게시판 대기가 끊긴 뒤 90초(탐지기의 생존 창과 같다)까지는 살아 있는 것으로 본다.

## 시험
`client/tests/test_team_relay.py`(중계·루프·재시작·본 서버 불통·ack·존재 미러, 실제 `server.app` 2개) · `client/tests/test_team_install.py`(설치·멱등·제거 + 설치기가 만든 plist 명령을 그대로 띄워 나가기·점검·탐지기까지) · `test_watch_guard.py`(`--lead`/`--redirect`).
