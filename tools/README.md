# tools/ — 이전·운영 도구 (세션 H)

Python 3.8+ 표준 라이브러리만. 저장소 루트에서 돌린다. 서버 모듈(`server/letterfmt.py`·`store.py`·`masking.py`)을 그대로 가져다 쓰므로 서버와 규칙이 어긋나지 않는다.

| 파일 | 하는 일 | 토큰 |
|---|---|---|
| `vault_import.py DIR` | 볼트 편지 폴더 → 게시판 일괄 가져오기 | 관리자 |
| `vault_export.py OUT` | 게시판 편지 → 볼트 형식 `.md` (증분·대조 가능) | 관리자 |
| `assign_boards.py` | 직원 명단 → 주소별 토큰 일괄 발급·기기별 꾸러미 | 서버 DB 직접(호스트에서) |
| `vaultfmt.py` | 바이트 왕복 규칙(`meta.vault_fmt`) | — |
| `boardhttp.py` | 서버 URL·토큰 찾기, 재시도 HTTP | — |

서버·토큰 찾는 순서: `--server` > `BOARD_MAIL_URL` > `BOARD_URL` > `~/.config/board-mail/server` > `http://127.0.0.1:8787`,
`--token` > `BOARD_MAIL_ADMIN_TOKEN` > `BOARD_MAIL_TOKEN` > `BOARD_TOKEN` > `~/.config/board-mail/admin_token`.

## 가져오기

```bash
python3 tools/vault_import.py ~/vault/_meta/handoffs --dry-run
```

```bash
python3 tools/vault_import.py ~/vault/_meta/handoffs --report import-report.json
```

- id: frontmatter `id:` → 없으면 파일 이름(확장자 뺀 것, 못 쓰는 글자는 `-` 로 바꾸고 해시 10자리를 붙임).
- 같은 id: 이번 실행 안에서는 첫 파일만 올리고(`폴더 안 같은 id`), 서버에 이미 있으면 서버가 무시(`서버 중복 무시`). 몇 번 돌려도 안전하다.
- 게시판 배정: `to`·`cc` 주소마다, `to: all` 은 방송. 접두어 없는 `team-infra` 는 `role:lead`·`proj:team-infra` 둘 다. `to` 가 비면 `for_program` 앞, 그것도 없으면 `--orphan-to`(기본 `user`=폰). `all` 과 다른 주소가 섞이면 to=all, 나머지 cc.
- 접두어 없는 `from` 은 `--from-prefix`(기본 `role`)를 붙인다. `impact` 가 low/medium/high 밖이면 빈 값(원문은 보존).
- 끝에 토큰이 없던 주소를 알려 준다 → `assign_boards.py`.
- 종료 코드 0 성공 · 1 오류 있음 · 2 설정 오류.

## 내보내기

```bash
python3 tools/vault_export.py ~/vault/_meta/handoffs-board --state ~/.config/board-mail/export-state.json
```

```bash
python3 tools/vault_export.py ~/vault/_meta/handoffs --check
```

- 가져온 편지는 원본 파일 이름·바이트 그대로, 게시판에서 처음 쓴 편지는 `<id>.md`(서버 형식, 끝에 `id:`).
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
python3 tools/assign_boards.py roster --from-vault ~/vault/_meta/handoffs > roster.csv
```

```bash
python3 tools/assign_boards.py plan roster.csv
```

```bash
python3 tools/assign_boards.py issue roster.csv --stage P2 --out ~/board-mail-tokens --url http://dev1:8787
```

자세한 절차는 `docs/MIGRATION.md` §6.

## 시험

```bash
python3 -m unittest discover -s tests/roundtrip -t . -v
```

합성 편지 240통(`tests/roundtrip/gen_letters.py`, 꼴 29가지)을 실제 서버로 가져오고 내보내 **원본과 바이트 비교**, 재가져오기 중복 0, `--check` 전부 같음, 게시판별(to·cc·방송·접두어 없는 이름) 배정이 서버 목록과 일치, 폴더 안 같은 id·frontmatter 없는 파일·비밀 마스킹, 게시판 출신 편지 형식을 본다.
