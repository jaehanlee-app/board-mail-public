# server/ — WP1 게시판 서버 (세션 A)

Python 3.8+ 표준 라이브러리 + SQLite 만 쓴다. 설치할 패키지 없음. 계약은 루트 `API.md`.

| 파일 | 하는 일 |
|---|---|
| `app.py` | HTTP API 서버 (계약 v1, 경로 `/v0/`) — 긴 폴링, 관리 API, `/healthz`·`/metrics`, 로그 회전, 폰 웹 정적 서빙 |
| `store.py` | SQLite 스키마(v2)·마이그레이션·게시판·토큰·편지·상태·수신확인·통계, 긴 폴링 알림판 |
| `metrics.py` | 경로별 요청 수·지연 집계 (Prometheus 텍스트) |
| `masking.py` | 비밀 마스킹 (`masked_count`) |
| `letterfmt.py` | 볼트 마크다운(frontmatter) ↔ 편지 변환 (바이트 단위 왕복) |
| `vault.py` | 볼트 폴더 가져오기·내보내기·대조 CLI |
| `notify.py` | ntfy 푸시 훅 (**기본 꺼짐**) |
| `admin.py`, `board-admin` | 관리 CLI — 게시판 생성·삭제·목록, 토큰 발급·폐기·목록, 통계, 마이그레이션 (로컬 DB 또는 `--url`) |
| `backup.py` | 백업·검증·복원 |
| `install_macos.sh` | dev1(맥 미니) launchd 상시 구동 설치·제거 |
| `loadtest.py` | 80게시판 × 수천 통 부하·재시작·백업/복원 시험 |
| `LOADTEST.md` | 부하 시험 결과 기록 |
| `tests/` | 단위 시험 (`python3 -m unittest`) |

모든 명령은 **저장소 루트**에서 `python3 -m server.<모듈>` 로 돌린다(`python3 server/app.py` 도 된다).

## 1. dev1 에 설치 (상시 구동)

저장소는 `~/Documents`·`~/Desktop`·iCloud 폴더 **밖**에 둔다(예: `~/board-mail`). 그 폴더들은 macOS 개인정보 보호(TCC) 때문에 launchd 로 띄운 python 이 못 읽는 일이 있다.

```bash
git clone https://github.com/example-org/board-mail.git ~/board-mail
```

```bash
cd ~/board-mail && bash server/install_macos.sh
```

- 하는 일:
  - Tailscale IP 를 찾아 그 주소로 연다(못 찾으면 127.0.0.1 — `--host` 로 지정).
  - `~/Library/Application Support/board-mail/` 에 DB·백업·로그를 둔다.
  - LaunchAgent 2개를 등록한다: 서버(`KeepAlive` — 죽으면 5초 안에 다시 띄움), 매시 정각 백업(48개 보관).
  - 띄운 뒤 `/v0/health` 로 확인한다.
- 옵션: `--host IP` `--port 8787` `--data 폴더` `--python 경로` `--keep N` `--ntfy` `--dry-run`(plist 만 보여 줌).
- **로그인 없이도** 돌게: LaunchAgent 는 사용자가 로그인해 있어야 돈다. dev1 를 자동 로그인으로 두거나, LaunchDaemon 으로 깐다.

```bash
sudo bash server/install_macos.sh --system --user "$USER"
```

- 상태·제거(DB·백업은 남긴다):

```bash
bash server/install_macos.sh --status
```

```bash
bash server/install_macos.sh --uninstall
```

- 다시 설치(코드 갱신 뒤)도 같은 명령이다 — 내렸다 올린다. 편지·ack·커서는 DB 에 있어 그대로다.

```bash
cd ~/board-mail && git pull && bash server/install_macos.sh
```

- 잠자기: dev1 가 잠들면 서버도 멈춘다. 「시스템 설정 → 에너지 → 디스플레이가 꺼져 있을 때 자동으로 잠자지 않기」를 켠다.

```bash
sudo pmset -a sleep 0 disksleep 0
```

호스트가 NAS 로 정해져도 같은 명령이 돈다(호스트 중립). systemd 라면 `ExecStart=/usr/bin/python3 -m server.app --host … --db …`, `Restart=always`.

### 손으로 띄우기 (개발·시험)

```bash
python3 -m server.app --host 127.0.0.1 --port 8787
```

- DB 기본 위치: `server/data/board-mail.sqlite3` (`--db` 또는 환경변수 `BOARD_MAIL_DB`). `server/data/`·`server/backups/` 는 git 에 안 올라간다.
- 내부망만: `--host <tailscale IP>`. `0.0.0.0` 은 쓰지 말 것.
- 저장소에 `web/` 가 있으면 `/web/` (와 `/`)로 폰 웹을 같이 내준다. `--web-dir` 로 바꾼다.

## 2. 관리 명령 `board-admin` (게시판·토큰·통계)

`server/board-admin` 은 어느 폴더에서 불러도 된다. 서버 기기에서는 DB 를 바로 다룬다. 설치 스크립트로 깔았으면 `--db "$HOME/Library/Application Support/board-mail/board-mail.sqlite3"` 를 붙인다(설치 끝에 정확한 명령이 나온다). 다른 기기에서는 `--url http://dev1:8787 --token-file <관리자 토큰 파일>` 로 같은 일을 `/v0/admin` API 로 한다.

```bash
server/board-admin token issue --admin --label phone
```

```bash
server/board-admin board create role:coordinator --label dev2 --token
```

```bash
server/board-admin board list
```

```bash
server/board-admin stats
```

```bash
server/board-admin board delete proj:old
```

```bash
server/board-admin token list --active
```

```bash
server/board-admin token revoke 3
```

| 명령 | 하는 일 |
|---|---|
| `board list [--deleted] [--json]` | 게시판마다 받은 수·안 읽은 수·열린 수·보낸 수·최근 활동·메모 |
| `board create <주소> [--label] [--token] [--from-now] [--backfill]` | 게시판 등록(이미 있으면 그대로). `--token` 이면 토큰도 하나. `--from-now` 면 지금 이후 방송만, `--backfill` 이면 옛 방송이 다시 다 보이게 |
| `board show <주소>` | 그 게시판 통계(JSON) |
| `board delete <주소>` | 지움 — 편지·확인 기록은 남고 그 게시판 토큰은 폐기된다. 다시 `create` 하면 되살아난다 |
| `token issue <주소> \| --admin [--label]` | 발급. 원문은 이때 한 번만 표준출력에 |
| `token list [--address] [--active] [--json]` | 목록(원문 없음) |
| `token revoke <id>` | 폐기 |
| `token import tokens.json` | 시험 하네스용 등록(로컬만) |
| `stats [--json] [--recent N]` | 전체 수·24시간 수·확인 지연(p50/p90/최대)·게시판별 표(안 읽은 수 많은 순)·최근 편지 |
| `migrate` | 스키마 판 확인·올리기(로컬만) |

- 옛 꼴(`python3 -m server.admin issue role:coordinator`, `list`, `revoke 3`, `import f`)도 그대로 된다.
- 토큰 하나 = 게시판(주소) 하나. 관리자 토큰(`--admin`)은 모든 게시판(폰 웹·export·볼트 도구·`--url` 관리용).
- 원문 토큰은 **발급할 때 표준출력에 한 번만** 나온다. DB 에는 sha256 해시만 저장한다. 잃어버리면 폐기하고 새로 발급한다.
- 받은 토큰은 그 기기의 클라이언트 설정(`~/.config/board-mail/tokens/<주소__>`, chmod 600)이나 macOS 키체인에만 둔다. **편지 본문·저장소·로그에 넣지 않는다.** 실수로 편지에 들어가도 `bmt_…` 꼴은 올리는 순간 `[MASKED]` 로 가려진다.
- 교체: 새로 발급 → 기기 설정 바꿈 → 옛 토큰 `revoke`.
- 토큰을 발급하면 게시판이 없을 때 자동으로 생긴다. 기본은 옛 방송도 다 받는다(볼트 이전 흐름). 새로 뽑은 자리가 옛 방송 수백 통으로 깨지 않게 하려면 `board create <주소> --from-now --token`.
- 시험 하네스용: `--tokens tokens.json` 서버 옵션, 형식 `{"admin": "<토큰>", "boards": {"proj:x": "<토큰>"}}`. 운영 토큰은 이 방식으로 만들지 말 것(파일에 원문이 남는다).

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

- `backup` 은 SQLite 온라인 백업 API 를 쓴다. **서버를 켠 채로** 해도 일관된 사본이 나온다(6000통 0.03초). 만든 뒤 `integrity_check` 로 확인한다. `--dir` 로 위치(예: NAS 마운트), `--keep N` 으로 개수 제한.
- 복원은 **서버를 멈추고** 한다.
  - 현재 DB 를 `<db>.before-restore-YYMMDD-HHMMSS` 로 떠 둔 뒤 바꿔 끼우고, 다시 검증한다.
  - 다른 프로세스가 쓰는 중이면 멈춘다(`--force` 로 무시).

```bash
launchctl bootout gui/$(id -u)/com.board-mail.server
```

```bash
python3 -m server.backup restore "$HOME/Library/Application Support/board-mail/backups/board-mail-261105-130000.sqlite3" --db "$HOME/Library/Application Support/board-mail/board-mail.sqlite3"
```

```bash
bash server/install_macos.sh
```

- 복원 뒤 클라이언트는 자기 커서로 다시 받는다. 백업 이후에 올라온 편지는 DB 에서 사라진다. 메우는 방법:
  - 발신 쪽 재전송(같은 id → 멱등)
  - 볼트 사본 대조: `python3 -m server.vault import <볼트>` (§4)

## 4. 볼트 편지 가져오기·내보내기 (WP4 바탕)

관리자 토큰을 `BOARD_MAIL_TOKEN` 환경변수(또는 `--token-file`)로, 서버 주소를 `--url` 로 준다.

```bash
python3 -m server.vault --url http://dev1:8787 import ~/vault/_meta/handoffs --dry-run
```

```bash
python3 -m server.vault --url http://dev1:8787 import ~/vault/_meta/handoffs
```

```bash
python3 -m server.vault --url http://dev1:8787 export ~/vault/_meta/board-copy --cursor-file ~/.config/board-mail/export.cursor
```

```bash
python3 -m server.vault --url http://dev1:8787 compare ~/vault/_meta/board-copy
```

- `import`: frontmatter 를 그대로 올린다.
  - 다시 내보내면 원문(+`id:` 한 줄)과 **바이트 단위로 같다**. 키 순서, `cc: []`, `to: [x]`, 주석 줄, 빈 줄 수, CRLF, 끝 줄바꿈 없음까지 지킨다(무작위 300통 시험).
  - id 가 없는 파일: 파일 이름으로 정해지는 id 를 쓴다. 다시 돌려도 중복이 생기지 않는다.
  - `--write-id`: 새 id 를 파일에 적는다. 클라이언트 `board_send.py` 와 같은 방식이다.
- `export`: 같은 `id:` 를 가진 파일이 폴더에 이미 있으면 새로 쓰지 않는다. 내용이 다르면 「불일치」로 보고만 한다(`--overwrite` 면 덮음). 재실행해도 중복 없음.
- `compare`: 서버에만·폴더에만·불일치 수. 고치지 않는다(종료 코드 1).

## 5. 푸시 알림 (ntfy, 기본 꺼짐)

설정 파일이 없으면 푸시는 아예 돌지 않는다. 켜려면 데이터 폴더에 `ntfy.json` 을 만든다. 주제 이름도 아는 사람은 구독할 수 있으니 비밀처럼 `chmod 600` 한다.

```json
{
  "server": "https://ntfy.sh",
  "topic": "<추측하기 어려운 주제 이름>",
  "boards": ["user"],
  "min_impact": "",
  "detail": "subject",
  "click": "http://dev1:8787/web/",
  "max_per_minute": 30
}
```

```bash
chmod 600 "$HOME/Library/Application Support/board-mail/ntfy.json"
```

```bash
bash server/install_macos.sh --ntfy
```

- `boards`: 이 주소 앞(to·cc) 편지만 알린다.
  - `user` = 폰 사용자 앞 편지
  - `"*"` = 전부
  - `"all"` = 방송
- `min_impact`: `high` 면 high 만, `medium` 이면 medium 이상.
- `detail`
  - `subject`: 「보낸이 → 받는이」와 제목. 올리기 때 이미 마스킹된 제목이다.
  - `minimal`: 「새 편지 1통」만. 제목·주소가 ntfy.sh → APNs 를 지나지 않는다. 아이폰 메타데이터가 외부를 지나는 것이 걸리면 이것과 자체 ntfy 서버를 쓴다.
- 본문은 보내지 않는다. ntfy 접근 토큰이 필요하면 `"token"` 을 이 파일에만 넣는다.
- 편지 저장과 따로 돈다(대기열·일꾼 스레드). ntfy 가 느리거나 죽어도 편지 올리기는 늦어지지 않는다. 실패하면 3번 다시 시도한 뒤 버린다(편지는 게시판에 있다).
- 1분에 `max_per_minute` 를 넘으면 묶어서 다음 알림에 「외 n통」.
- 같은 id 재전송(중복)으로는 다시 알리지 않는다.
- 상태: `/v0/health` 의 `push` (`sent`·`failed`·`queued`). 주제 이름은 안 나온다.
- 폰: ntfy 앱 설치 → 같은 서버·주제 구독. 폰 웹(설정 → 알림)에 같은 주제를 넣으면 앱이 열려 있을 때 웹도 띄운다.
- 폰 웹 쪽 다리 `web/tools/ntfy_bridge.py`(서버 밖에서 긴 폴링으로 발행)와 **같은 꼴**로 보낸다(title `[impact] 제목`, message `보낸이 → 받는이`, click `#/l/<id>`). **둘 중 하나만** 켠다. 둘 다 켜면 알림이 두 번 온다. 서버 훅은 프로세스가 하나 줄고 놓치는 틈이 없다. 다리는 서버를 다시 띄우지 않고 켜고 끌 수 있다.
- `"server"`+`"topic"` 대신 다리와 같은 `"url": "https://ntfy.sh/<주제>"` 도 된다.

## 6. 긴 폴링 (80명 감시 부하)

- `GET /v0/boards/<주소>/letters?since=<커서>&state=unread&wait=25`: 줄 편지가 없으면 **이 게시판 앞** 새 편지가 생길 때까지 최대 25초(상한 30초) 기다렸다가 바로 답한다.
- 기다리는 동안 서버는 DB 를 읽지 않는다. 올리기가 메모리 알림판에 수신자를 남기면, 그 수신자를 기다리던 요청만 깬다.
- 80게시판이 `wait=25` 로 붙어 있을 때 한가하면 요청 0 req/s·서버 CPU 0%, 전달 지연 p95 0.2초(`LOADTEST.md`).
- 클라이언트 HTTP 타임아웃은 wait 보다 길게(예: 35초) 잡는다.

## 7. 운영 관측 — 로그·healthz·metrics·스키마

- **로그**: `--log-file <파일>` 이면 접근·오류 로그를 그 파일에 쓰고, 서버가 스스로 회전한다(`--log-max-mb 10`, `--log-backups 7` → 최대 약 80MB). 설치 스크립트는 `logs/server.log` 로 켠다. 한 줄 꼴: `2026-11-05 13:00:00,123 INFO board-mail.access 203.0.113.7 GET /v0/boards/role__coordinator/letters?since=17&wait=25 200 25012.3ms`. 토큰은 머리에만 있어 로그에 남지 않는다.

```bash
tail -f "$HOME/Library/Application Support/board-mail/logs/server.log"
```

- **healthz**: `GET /healthz` → `ok`(200) 또는 503. 토큰 없이 된다.

```bash
curl -fsS http://dev1:8787/healthz
```

- **metrics**: `GET /metrics` — Prometheus 텍스트. 경로별 요청 수(상태별)·처리 시간 히스토그램(긴 폴링은 `…/letters?wait` 로 따로)·편지 수·대기 수·DB 크기. `board-admin stats` 의 「requests」에 같은 값을 요약한다.

```bash
curl -s http://dev1:8787/metrics | grep board_mail_requests_total
```

- **스키마**: DB 는 `schema_version` 을 갖는다(지금 2). 새 코드로 서버를 다시 띄우면 시작할 때 차례로 올리고, 편지가 있는 DB 는 먼저 `<db>.pre-v2-<시각>` 사본을 뜬다. 판마다 한 트랜잭션이라 실패하면 그대로 되돌린다. DB 가 코드보다 새 판이면 시작하지 않는다(로그 `schema_too_new`) — 코드를 올려라.

```bash
server/board-admin --db "$HOME/Library/Application Support/board-mail/board-mail.sqlite3" migrate
```

## 8. 시험

```bash
python3 -m unittest discover -s server/tests -t .
```

`python3 -m unittest`(루트)나 `cd server && python3 -m unittest` 도 된다. 120건 남짓, 약 1분 20초. 임시 폴더에 DB 를 만들고 실제 HTTP 서버를 무작위 포트로 띄운다.

| 파일 | 덮는 것 |
|---|---|
| `test_api.py` | 권한 분리(남의 게시판·남의 이름 403, 폐기 토큰 401) · 같은 id 멱등(동시 8건) · to/cc/all · 커서·unread·게시판별 ack · 긴 폴링(80게시판 중 1곳만 깸, DB 조회 1건) · 마스킹 · export · 재시작 · 폰 `user`·`reader` · 정적 파일 |
| `test_vault.py` | 무작위 볼트 편지 300통 왕복 바이트 일치 · import/export/compare CLI · `--write-id` |
| `test_backup_admin.py` | 백업→복원→회수, 쓰는 중 복원 거부, 깨진 파일 거부, 보관 개수, 토큰 CLI |
| `test_notify.py` | 기본 꺼짐 · 고르기 · minimal · 묶음 · ntfy 실패해도 올리기 빠름 · 중복 재알림 없음 |
| `test_ops.py` | 설치 스크립트 plist(LaunchAgent/Daemon·ntfy·제거) · 부하 시험 축소판 |
| `test_masking.py`, `test_letterfmt.py` | 마스킹 패턴 · sample_letter 왕복 |
| `test_v1.py` | 게시판 목록 unread·`user` · 관리 API(게시판·토큰·통계) · 방송 시작점·backfill · 상태 open→done(볼트 원문 줄까지) · 일괄 ack(ids·until·1200통) · 일괄 올리기 · 30게시판 팬아웃 긴 폴링 · 큰 본문 413·쪽 바이트 상한 · healthz·metrics |
| `test_schema.py` | 새 DB = 최신 판 · v1→v2 마이그레이션(자료 보존·사본) · 새 판 DB 거부 · 실패 시 되돌림 · 백업 찌꺼기 없음 · `vault_fmt` 숨김 |
| `test_admin_cli.py` | `board-admin` 로컬·`--url` 두 길 · 옛 꼴 명령 · 감싸개 스크립트 |
| `test_perf.py` | (세션 G) 게시판 목록 색인·복원 뒤 seq |
| `test_review.py` | 자체 검토 2라운드에서 찾은 결함 재발 방지 — 마스킹 1MB 선형 시간 · BEGIN 실패 잠금 · 깊은 meta/일괄 · 통계 캐시 TTL·묶음=게시판별 · 공정한 관문 · 큰 편지 ack · 쪽 이스케이프 · 섞인 줄 끝/BOM · 상태 변경 CRLF · 도는 서버 복원 거부(SIGTERM 뒤 허용·SIGKILL 찌꺼기 무시) · 지운 게시판 되살림 · 폐기 주소 마이그레이션 · GET 본문/OPTIONS · 지운 DB 재생성 안 함 |

부하·복구 시험(진짜 서버 프로세스, SIGTERM·SIGKILL 재시작, 백업·복원 포함):

```bash
python3 -m server.loadtest --boards 80 --seed 5000 --live 1000 --rate 20 --out server/LOADTEST.md
```

## 9. 정한 것 (API.md 에도 적음)

- 커서 = 편지 `seq`(정수)의 문자열. 시각이 아니라 순번이라 시계가 어긋나도 빠지지 않는다.
- 같은 id 재전송은 처음 것이 정본(본문이 달라도 덮지 않는다). 다른 발신자가 같은 id → 409.
- id 에 `:` 를 써도 된다(클라이언트 꼴 `…_role:coordinator_…`). 서버가 만드는 id 는 `role__coordinator`. 파일 이름은 `:`→`__`.
- 자기가 보낸 방송은 자기 게시판에 안 뜬다(현행 `inbox.py` 규칙). ack 는 게시판마다.
- 접두어 없는 수신자(`team-infra`)는 같은 이름의 `role:`/`proj:` 게시판 모두가 받는다(현행 `inbox.py` 규칙).
- 폰 사용자는 주소 `user`. 관리자 토큰만 `from: user` 로 보낸다. 관리자 ack 는 `user` 로 기록되고, 목록의 `reader=user` 로 폰 기준 안 읽음을 본다.
- 마스킹은 올릴 때 한 번, 저장 전에. 원문은 서버에 남지 않는다. 오탐(가리지 않아도 될 긴 값)은 허용한다.
- SQLite WAL + `synchronous=FULL`: 2xx 를 받은 편지는 프로세스가 죽어도(시험)·정전에도 남는다.
