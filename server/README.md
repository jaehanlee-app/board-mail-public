# server/ — WP1 게시판 서버 (세션 A)

Python 3.8+ 표준 라이브러리 + SQLite 만 쓴다. 설치할 패키지 없음. 계약은 루트 `API.md`.

| 파일 | 하는 일 |
|---|---|
| `app.py` | HTTP API v0 서버 (`ThreadingHTTPServer`) |
| `store.py` | SQLite 스키마·토큰·편지·수신확인 |
| `masking.py` | 비밀 마스킹 (`masked_count`) |
| `letterfmt.py` | 볼트 마크다운(frontmatter) ↔ 편지 변환 |
| `admin.py` | 토큰 발급·목록·폐기 CLI |
| `backup.py` | 백업·검증·복원 |
| `tests/` | 단위 시험 (`python3 -m unittest`) |

모든 명령은 **저장소 루트**에서 `python3 -m server.<모듈>` 로 돌린다(`python3 server/app.py` 도 된다).

## 1. 빠른 시작

```bash
python3 -m server.admin init
```

```bash
python3 -m server.admin issue --admin --label phone
```

```bash
python3 -m server.admin issue role:coordinator --label dev2
```

```bash
python3 -m server.app --host 127.0.0.1 --port 8787
```

```bash
curl -s http://127.0.0.1:8787/v0/health
```

- DB 기본 위치: `server/data/board-mail.sqlite3` (`--db` 또는 환경변수 `BOARD_MAIL_DB` 로 바꾼다). `server/data/`·`server/backups/` 는 git 에 안 올라간다.
- 내부망만: Tailscale 로 열 때는 `--host <tailscale IP>` (예: `tailscale ip -4` 결과). `0.0.0.0` 은 쓰지 말 것.
- 저장소에 `web/` 가 있으면 그 폴더를 `/` 로 같이 내준다(폰 웹). `--web-dir` 로 바꾼다.

## 2. 토큰 발급 CLI

```bash
python3 -m server.admin issue proj:server-tools --label dev1
```

```bash
python3 -m server.admin list
```

```bash
python3 -m server.admin revoke 3
```

- 토큰 하나 = 게시판(주소) 하나. 관리자 토큰(`--admin`)은 모든 게시판(폰 웹용).
- 원문 토큰은 **발급할 때 표준출력에 한 번만** 나온다. DB 에는 sha256 해시만 저장한다. 잃어버리면 폐기하고 새로 발급한다.
- 받은 토큰은 그 기기의 환경변수(`BOARD_MAIL_TOKEN`)나 macOS 키체인에만 둔다. **편지 본문·저장소·로그에 넣지 않는다.** 편지에 실수로 들어가도 `bmt_…` 꼴은 올리는 순간 `[MASKED]` 로 가려진다.
- 교체: 새로 발급 → 기기 설정 바꿈 → 옛 토큰 `revoke`.
- 시험 하네스용: `python3 -m server.admin import tokens.json` 또는 서버 `--tokens tokens.json` — 형식 `{"admin": "<토큰>", "boards": {"proj:x": "<토큰>"}}`. 이미 있는 토큰은 건너뛴다. 운영 토큰은 이 방식으로 만들지 말 것(파일에 원문이 남는다).

```bash
security add-generic-password -a "$USER" -s board-mail-token -w "<발급받은 토큰>"
```

```bash
export BOARD_MAIL_TOKEN="$(security find-generic-password -a "$USER" -s board-mail-token -w)"
```

## 3. 백업·복원

```bash
python3 -m server.backup backup --keep 48
```

```bash
python3 -m server.backup list
```

```bash
python3 -m server.backup verify server/backups/board-mail-261105-130000.sqlite3
```

- `backup` 은 SQLite 온라인 백업 API 를 쓰므로 **서버를 켠 채로** 해도 일관된 사본이 나온다. 만든 뒤 `integrity_check` 로 확인한다. `--dir` 로 위치(예: NAS 마운트), `--keep N` 으로 개수 제한.
- 복원은 **서버를 멈추고** 한다. 현재 DB 를 `<db>.before-restore-YYMMDD-HHMMSS` 로 떠 둔 뒤 바꿔 끼우고, 다시 검증한다. 다른 프로세스가 쓰는 중이면 멈춘다(`--force` 로 무시).

```bash
launchctl unload ~/Library/LaunchAgents/com.board-mail.server.plist
```

```bash
python3 -m server.backup restore server/backups/board-mail-261105-130000.sqlite3
```

```bash
launchctl load ~/Library/LaunchAgents/com.board-mail.server.plist
```

- 복원 뒤 클라이언트는 자기 커서로 다시 받는다. 백업 이후에 올라온 편지는 DB 에서 사라지므로, 발신 쪽 재전송(같은 id → 멱등)이나 볼트 사본 대조(WP4)로 메운다.

## 4. macOS launchd 예시

경로의 `/Users/me/board-mail` 은 실제 저장소 위치로 바꾼다. 토큰은 plist 에 넣지 않는다(서버는 토큰이 필요 없다 — DB 의 해시로 확인한다).

`~/Library/LaunchAgents/com.board-mail.server.plist`
```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.board-mail.server</string>
  <key>WorkingDirectory</key><string>/Users/me/board-mail</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string><string>-m</string><string>server.app</string>
    <string>--host</string><string>203.0.113.7</string>
    <string>--port</string><string>8787</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>BOARD_MAIL_DB</key><string>/Users/me/Library/Application Support/board-mail/board-mail.sqlite3</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>/Users/me/Library/Logs/board-mail.log</string>
  <key>StandardErrorPath</key><string>/Users/me/Library/Logs/board-mail.log</string>
</dict>
</plist>
```

`~/Library/LaunchAgents/com.board-mail.backup.plist` (매시 정각 백업, 48개 보관)
```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.board-mail.backup</string>
  <key>WorkingDirectory</key><string>/Users/me/board-mail</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string><string>-m</string><string>server.backup</string>
    <string>backup</string><string>--keep</string><string>48</string>
    <string>--dir</string><string>/Users/me/Library/Application Support/board-mail/backups</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>BOARD_MAIL_DB</key><string>/Users/me/Library/Application Support/board-mail/board-mail.sqlite3</string>
  </dict>
  <key>StartCalendarInterval</key><dict><key>Minute</key><integer>0</integer></dict>
  <key>StandardOutPath</key><string>/Users/me/Library/Logs/board-mail-backup.log</string>
  <key>StandardErrorPath</key><string>/Users/me/Library/Logs/board-mail-backup.log</string>
</dict>
</plist>
```

```bash
launchctl load ~/Library/LaunchAgents/com.board-mail.server.plist
```

```bash
launchctl load ~/Library/LaunchAgents/com.board-mail.backup.plist
```

```bash
tail -f ~/Library/Logs/board-mail.log
```

- `KeepAlive` 로 죽으면 launchd 가 다시 띄운다(재시작 복구: 편지·ack·커서는 DB 에 있으므로 그대로).
- 호스트가 NAS 로 정해져도 같은 명령이 돈다(호스트 중립). systemd 라면 `ExecStart=/usr/bin/python3 -m server.app …`, `Restart=always`.

## 5. 시험

```bash
python3 -m unittest discover -s server/tests -t .
```

`python3 -m unittest`(루트) 나 `cd server && python3 -m unittest` 도 된다. 시험은 임시 폴더에 DB 를 만들고 실제 HTTP 서버를 무작위 포트로 띄운다. 덮는 것: 권한 분리(남의 게시판·남의 이름 403, 폐기 토큰 401), 같은 id 멱등(동시 8건 포함), to/cc/all 갈래, 커서·unread·게시판별 ack 시각, 긴 폴링, 마스킹, export 가 `reference/sample_letter.md` 를 그대로 되살림, 재시작 후 회수, 백업→복원→회수, 토큰 CLI.

## 6. 정한 것 (API.md 에도 적음)

- 커서 = 편지 `seq`(정수)의 문자열. 시각이 아니라 순번이라 시계가 어긋나도 빠지지 않는다.
- 같은 id 재전송은 처음 것이 정본(본문이 달라도 덮지 않는다). 다른 발신자가 같은 id → 409.
- 자기가 보낸 방송은 자기 게시판에 안 뜬다(현행 `inbox.py` 규칙). ack 는 게시판마다.
- 접두어 없는 수신자(`team-infra`)는 같은 이름의 `role:`/`proj:` 게시판 모두가 받는다(현행 `inbox.py` 규칙).
- 마스킹은 올릴 때 한 번, 저장 전에. 원문은 서버에 남지 않는다. 오탐(가리지 않아도 될 긴 값)은 허용한다.
