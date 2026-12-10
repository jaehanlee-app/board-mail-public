# tools/ — 이전·운영 도구 (세션 H)

Python 3.8+ 표준 라이브러리만. 저장소 루트에서 돌린다. 서버 모듈(`server/letterfmt.py`·`store.py`·`masking.py`)을 그대로 가져다 쓰므로 서버와 규칙이 어긋나지 않는다.

| 파일 | 하는 일 | 토큰 |
|---|---|---|
| `vault_import.py DIR` | 볼트 편지 폴더 → 게시판 일괄 가져오기 | 관리자 |
| `vault_export.py OUT` | 게시판 편지 → 볼트 형식 `.md` (증분·대조 가능) | 관리자 |
| `provision.py` | 팀 명단 → 게시판·직원별 토큰 일괄 발급, 직원별·기기별 배포 파일(`~/.config/board-mail/tokens/<주소>` 꼴), 로그인 확인 | 서버 DB 직접(호스트에서) |
| `assign_boards.py` | 옛 이름 — `provision.py` 로 넘긴다(`plan`→`check`, `issue`→`run`) | — |
| `session_hook/board_session.py` | 세션 감시 래퍼(주소당 하나)·Claude Code SessionStart/Stop 훅 — `docs/POLICY_DRAFT.md` | 게시판 토큰 |
| `measure.py` | 단계 판정 측정: 지연 중앙값/p90/최대, 미확인·누락 후보, 의심 중복 | 관리자 |
| `vaultfmt.py` | 바이트 왕복 규칙(`meta.vault_fmt`) | — |
| `boardhttp.py` | 서버 URL·토큰 찾기, 재시도 HTTP | — |

서버·토큰 찾는 순서: `--server` > `BOARD_MAIL_URL` > `BOARD_URL` > `~/.config/board-mail/server` > `http://127.0.0.1:8787`,
`--token` > `BOARD_MAIL_ADMIN_TOKEN` > `BOARD_MAIL_TOKEN` > `BOARD_TOKEN` > `~/.config/board-mail/admin_token`.

## 가져오기

```bash
python3 tools/vault_import.py ~/vault/_meta/handoffs --recursive --dry-run
```

```bash
python3 tools/vault_import.py ~/vault/_meta/handoffs --recursive --report import-report.json
```

- id: frontmatter `id:` → 없으면 파일 이름(확장자 뺀 것, 못 쓰는 글자는 `-` 로 바꾸고 해시 10자리를 붙임). **폴더 경로는 넣지 않는다** — `archive/` 로 옮겨도 같은 id 라 내보내기가 되살리지 않고 다시 가져와도 중복이다. 이름이 같은 **다른** 편지(하위 폴더 등)는 이번 실행 안·`--state` 기록·서버 중복 대조로 찾아 `<이름>-<경로 해시 8자>` id 로 따로 올린다(내용까지 같으면 사본 — 하나만). 맨 위 폴더만 보는 실행과 `--recursive` 실행을 섞어도 id 가 같다.
- 같은 id: 이번 실행 안에서는 첫 파일만 올리고(`폴더 안 같은 id`), 서버에 이미 있으면 서버가 무시(`서버 중복 무시`). 몇 번 돌려도 안전하다.
- 게시판 배정: `to`·`cc` 주소마다, `to: all` 은 방송. 접두어 없는 `team-infra` 는 `role:lead`·`proj:team-infra` 둘 다. `to` 가 비면 `for_program` 앞, 그것도 없으면 `--orphan-to`(기본 `user`=폰). `all` 과 다른 주소가 섞이면 to=all, 나머지 cc.
- 접두어 없는 `from` 은 `--from-prefix`(기본 `role`)를 붙인다. `impact` 가 low/medium/high 밖이면 빈 값(원문은 보존).
- 끝에 토큰이 없던 주소를 알려 준다 → `provision.py`.
- `--ack closed|all`: 받는 게시판마다 읽음 처리(관리자 대리 ack, 멱등).
  - `closed` = status 가 open 이 아닌 편지 **전부**(이번에 새로 든 것 + 이미 있던 것). 전환 때 묵은 편지로 80명이 깨지 않게 하고, 그때 없던 게시판(나중에 발급한 주소 — 특히 방송 `all`)과 볼트에서 뒤늦게 닫은 편지까지 맞춘다.
  - `all` = **이번에 새로 든** 편지 전부(장애 중 볼트로 이미 전달된 편지 메우기). 이미 있던 열린 편지는 건드리지 않는다.
  - 주의: `--state` 와 같이 쓰면 바뀌지 않은 파일은 읽지 않는다 → **새 게시판을 발급한 뒤에는 `--state` 없이 `--ack closed` 를 한 번** 돌린다(리허설이 찾은 함정 — `docs/REHEARSAL_REPORT.md`).
- `--state FILE`: 파일 mtime·크기를 기록해 다음엔 바뀐 파일만 읽는다(주기 실행 — `deploy/macos` 의 import 작업).
- `--status open`: 열린 편지만.
- 종료 코드 0 성공 · 1 오류 있음 · 2 설정 오류.

## 내보내기

```bash
python3 tools/vault_export.py ~/vault/_meta/handoffs-board --state ~/.config/board-mail/export-state.json
```

```bash
python3 tools/vault_export.py ~/vault/_meta/handoffs --check

`--sync-status`(받는 이가 하나이고 cc·방송이 아닌 편지만 — 여럿이면 한 명의 done 이 가져오기 ack 연쇄로 다른 수신자 편지를 지운다): 서버가 닫은 편지(done 등)의 볼트 파일 `status: open` 한 줄만 서버 상태로 맞춘다(`--check`와 같이 쓰면 쓰지 않고 「맞출 편지 N건」만 센다).
**되열기 규칙**: 볼트에서 편지를 다시 open으로 되돌릴 땐 서버에서도 `board_inbox.py <주소> --set-status open <id>` 를 같이 한다 — 안 그러면 서버 done 이 다음 `--sync-status` 때 파일을 다시 닫는다.
옛 편지의 상태 변경은 증분(`--state`)으로는 안 보이니 전체 패스(`--state` 없이)를 가끔 한 번 — iCloud 에서 내려받는 중이면 느릴 수 있어 시간 여유를 둔다.
```

- 가져온 편지는 원본 파일 이름·바이트 그대로, 게시판에서 처음 쓴 편지는 `<id>.md`(서버 형식, 끝에 `id:`).
- 같은 id 의 편지가 볼트에 **다른 이름으로** 이미 있으면(예: `client/board_send.py` 가 쓰고 올린 원본) 사본을 만들지 않는다(「다른 이름으로 있음」).
- 기존 파일과 내용이 다르면 기본은 덮지 않고 `≠` 로 보고(볼트가 정본). `--overwrite` 로 바꿔 쓴다.
- `--state` 파일에 커서를 남겨 다음엔 새 편지만. launchd 로 주기 실행 예: `deploy/macos/com.board-mail.export.plist.in`.

## 바이트 왕복 규칙 (`meta.vault_fmt`)

- 본문은 frontmatter 닫는 줄 바로 뒤 바이트 전부를 그대로 올린다.
- frontmatter 를 서버 형식으로 다시 그려 원문과 같으면 `vault_fmt: 1`(원문 끝에 `id:` 가 있었으면 `1i`)만 남긴다.
- 다르면(키 순서, `[a,b]`, CRLF, 줄 끝 공백, 방송 섞임, 빈 to, 한글 키, 여러 줄 값, created 없음 …) 원문 frontmatter 를 `vault_fmt: 1:<hex(zlib(json))>` 에 담는다. 파일 이름이 `<id>.md` 가 아니면(한글 이름·하위 폴더) 이름도 담는다. hex 는 서버 마스킹 패턴에 걸리지 않는다.
- 비밀이 들어 있던 편지는 서버가 `[MASKED]` 로 가리므로 그 부분만 원본과 다르다(의도). 가져오기 보고의 `마스킹` 수로 보인다.
- 서버 `/v0/export` 의 마크다운에는 `vault_fmt:` 줄이 보인다. 볼트 사본은 `vault_export.py` 로 만든다.

## 주소 배정

```bash
python3 tools/provision.py roster --from-vault ~/vault/_meta/handoffs > roster.csv
```

```bash
python3 tools/provision.py check roster.csv
```

```bash
python3 tools/provision.py run roster.csv --stage P2 --out ~/board-mail-tokens --url http://dev1:8787 --verify http://dev1:8787
```

자세한 절차는 `docs/MIGRATION.md` §6.

## 측정

```bash
python3 tools/measure.py --since-time 2026-11-06T09:00 --late 600
```
지연 = 수신 게시판 `acked_at − created_at`(서버 시계). 10분(`--late`) 넘게 미확인이면 누락 후보. 내용 같고 id 다른 편지는 의심 중복. 종료 코드 0 = 누락 후보·의심 중복 0.

## 시험

```bash
python3 -m unittest discover -s tests/roundtrip -t . -v
```

합성 편지 240통(`tests/roundtrip/gen_letters.py`, 꼴 29가지)을 실제 서버로 가져오고 내보내 **원본과 바이트 비교**, 재가져오기 중복 0, `--check` 전부 같음, 게시판별(to·cc·방송·접두어 없는 이름) 배정이 서버 목록과 일치, 폴더 안 같은 id·frontmatter 없는 파일·비밀 마스킹, 게시판 출신 편지 형식, `--ack closed`(cc 게시판·나중에 생긴 게시판·뒤늦게 닫은 편지 포함), `--state`(바뀐 파일만), `board_send` 꼴 원본이 있으면 사본을 안 만듦, `measure.py` 를 본다. `test_with_client.py` 는 `client/`(PR #1)가 있으면 실제 `board_watch.py`·`board_send.py` 와 함께 돈다(없으면 건너뜀).
