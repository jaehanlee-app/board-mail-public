# API 계약 v1 (P1 시제품 — 통합 담당 F 가 v0 를 서버·클라이언트·폰 웹 실제 동작에 맞춰 고정)

> **경로 접두어는 `/v0/` 그대로다.** v1 은 *계약 문서* 판이다 — v0 표가 비워 둔 부분을 서버(WP1) 구현대로 확정하고,
> 클라이언트(WP2)·폰 웹(WP3)이 그대로 따르도록 맞췄다. 기존 요청은 모두 그대로 동작한다(깨지는 변경 없음).
> 계약 시험: `tests/contract/` (실제 서버를 띄워 `board_send`·`board_inbox`·`board_watch`·`web/` 를 돌린다).
> 바꾸면 이 파일과 변경점 표를 고치고 PR 에 적는다.

## v0 → v1 변경점

| # | 항목 | v0 (처음 표) | v1 (확정) | 고친 곳 |
|---|---|---|---|---|
| 1 | 편지 목록 응답 | 「`next_cursor` 포함」만 | `{board, letters:[…], next_cursor:"<문자열>", has_more}`. 오래된 순, 빈 쪽이면 `next_cursor` = 받은 `since` | 클라이언트: `has_more:false` 면 쪽 넘김 멈춤 |
| 2 | 같은 id 재전송 | 「중복으로 무시」 | 새로 저장 **201** `duplicate:false`, 같은 id 재전송 **200** `duplicate:true` + 처음 것의 `id`·`created_at`(본문이 달라도 처음 것이 정본). 같은 id·다른 `from` 은 **409** `id_conflict` = 성공 아님 | 클라이언트: 200 `duplicate` = 「중복 무시」 성공(코드 0), 409 = 충돌 오류(코드 2). 웹: 같은 화면 재전송은 같은 id |
| 3 | 게시판 목록 | 없음 | **`GET /v0/boards`** → `{boards:[{address, url}]}`. 관리자 = 전부, 게시판 토큰 = 자기 것 | 웹: 로그인 때 토큰 확인을 `/v0/boards` 로(이전: 설정의 첫 게시판 목록) |
| 4 | 편지 id 안 `:` | `YYMMDD-HHMMSS_<from>_<6자리>` (`<from>` 표기 미정) | **새 id** 의 `<from>` 은 `:`→`__` (`261105-122210_role__coordinator_119658`) — 서버·클라이언트·웹 모두. 서버는 `:` 가 든 **옛 id 도 받는다**(`[A-Za-z0-9_.:@-]`). 같은 id 는 바꾸지 않고 그대로 보낸다(바꿔 다시 올리면 두 통이 된다). URL 에서는 `%3A`. export `filename` 은 `:`→`__`(Windows 안전), frontmatter `id:` 는 원래 값 | 클라이언트·웹: 새 id 를 `role__coordinator` 꼴로. 서버: `:` id 수용·파일명 변환(세션 A 68adbee) |
| 5 | 토큰 오류 | 없음 | 토큰 없음·틀림·폐기 **401** `unauthorized`, 남의 게시판·남의 `from` **403** `forbidden`. `/v0/health` 만 토큰 없이 | 클라이언트: 401/403 을 구분해 알리고 코드 2(폴백 안 함). ASCII 아닌 토큰은 죽지 않고 401 과 같이. 웹: 403 문구 |
| 6 | 장기 폴링 | 없음(몇 초 폴링) | 목록에 **`wait=<초>`**(최대 30): 줄 편지가 없으면 그 게시판 앞 새 편지가 생길 때까지 붙들었다 답한다. 시간이 다 되면 빈 목록 | 클라이언트 `board_watch --wait`(기본 25, 0=끔). 장기 폴링 중엔 `--interval` 만큼 쉬지 않음. 서버가 `wait` 를 무시하면 간격 폴링으로. `--baseline` 첫 폴링은 장기 폴링 안 함(기다리는 사이 온 편지가 기준에 묻히던 결함) |
| 7 | 기본 포트 | 없음 | **8787** | 클라이언트 기본값 8765 → 8787 |
| 8 | 폰 ack·읽음 | 없음 | 관리자 토큰 ack 는 `{"board": …}` 가 없으면 board **`user`** 로 기록. 세션 게시판의 안 읽음은 그대로 남는다(폰이 읽어도 세션은 깬다). 목록에 ⊕ `reader=<주소>`(관리자만): 읽음 판정·`acked_at` 을 그 주소 ack 로 — 폰은 `reader=user` | 서버: `reader`(세션 A 68adbee). 웹: 편지 `acks[]` 의 `user` 로 「읽음」 유지 |
| 9 | 편지 객체 | 없음 | 아래 「편지 객체」 — 목록 원소엔 `why`·`acked_at` 추가 | 변경 없음 |
| 10 | 클라이언트 토큰 환경변수 | 없음 | `$BOARD_TOKEN` 과 `$BOARD_MAIL_TOKEN`(서버 README 이름) 둘 다 | 클라이언트(세션 B c973852) |
| 11 | meta 전송 | 없음 | `board_send` 는 나머지 frontmatter 를 기본으로 `meta` 에 실어 보낸다(`--no-meta` 로 끔) → export 가 원문 + `id:` 와 같다 | 클라이언트(세션 B c973852) |
| 12 | 푸시 | 없음(결정 대기) | ⊕ ntfy 발행(서버 `--ntfy-config`, 기본 꺼짐). 제목만(마스킹), 본문 없음. `/v0/health` 에 `waiting`·`push` | 서버(세션 A 510948b·795823d), 폰 웹 다리 `web/tools/ntfy_bridge.py` 와 같은 꼴(세션 C) |
| 13 | 커서 연속성 | 없음 | 단조 증가만, **연속 아님**(빈 번호 가능) | 클라이언트 시험의 「커서 = 1000」 가정을 바로잡음(통합 F) |
| 14 | 목록 `has_more` | `len ≥ limit` (마지막 쪽이 꽉 차면 true) | limit+1 로 읽어 **정확히**: 마지막 쪽이면 false | 서버(통합 F 검토) |
| 15 | `wait` | 정수 초만(소수면 400) | **수**(소수 허용), 최대 30 | 서버 |
| 16 | 커서가 서버보다 앞 | 빈 목록·`next_cursor`=since (감시가 영영 조용히 놓침) | **409 `cursor_ahead`** `{cursor:"<서버 마지막>"}` — 새 DB·seq-floor 없는 복원 뒤. 받으면 커서를 버리고 처음부터(알린 id 로 중복 거름) | 서버·클라이언트 `board_watch` |
| 17 | `GET /v0/boards` 안 읽은 수 | 없음(폰이 게시판마다 목록을 끝까지 받아 셈 = 80게시판에 요청 260·760MB) | ⊕ **`?reader=<주소>`** 면 원소마다 `unread`(그 주소 ack 기준). `reader=user` 로 물으면 `user` 게시판도 늘 함께 | 서버·웹(요청 1개) |
| 18 | `user` 의 접두어 없는 이름 매칭 | `to:["user"]` 가 `role:user` 게시판에도 뜸 | `user` 는 stem 매칭에서 뺀다 | 서버 |
| 19 | 5xx | 웹: 오류로 보고 보낼 편지함 항목을 버림 | **5xx·408·429 = 다시 시도**(파이썬 클라이언트와 같다). 웹 보낼 편지함은 남겼다가 다시 보냄 | 웹 |
| 20 | 운영 | — | 서버는 떠 있는 동안 `<DB>.server.lock` flock — `server.backup restore` 는 서버가 떠 있으면 거절. 백업 사본은 파일 하나(WAL 아님). 긴 폴링은 기다리는 동안 DB 연결을 놓는다(대기 1건 = fd 1개). 서버는 시작 때 열린 파일 상한을 4096 으로 올린다 | 서버·`server/install_macos.sh` |

## 끝점 요약

인증: `Authorization: Bearer <board token>` — 토큰 하나 = 게시판(주소) 하나. 관리자 토큰은 모든 게시판(폰 웹용).
주소 예: `role:coordinator`, `proj:server-tools`. URL에서는 `:`를 `__`로.

| 메서드 | 경로 | 하는 일 |
|---|---|---|
| POST | `/v0/letters` | 편지 올리기. 본문 JSON `{id?, from, to:[...], cc:[...], subject, body_md, impact, for_program, meta?}` → 201/200 `{id, created_at, masked_count, duplicate, cursor}`. 같은 id 재전송은 200 `duplicate:true`(멱등). |
| GET | `/v0/boards` | 게시판 목록 `{boards:[{address, url}]}` |
| GET | `/v0/boards/<주소>/letters?since=<cursor>&state=unread&limit=&wait=` | 내 앞 편지(to·cc·방송 `all`) `{board, letters, next_cursor, has_more}` |
| POST | `/v0/letters/<id>/ack` | 수신 확인(읽음). 지연 측정 기준점 |
| GET | `/v0/letters/<id>` | 편지 한 통 (`/md` 를 붙이면 마크다운) |
| GET | `/v0/letters?since=&limit=` | 관리자 전체 목록 |
| GET | `/v0/export?since=<cursor>` | 볼트 사본 내보내기용(같은 id, 마크다운+frontmatter) |
| GET | `/v0/health` | 상태 (토큰 없이) |

편지 id 형식: `YYMMDD-HHMMSS_<from:→__>_<6자리 난수>`. 시간은 Asia/Seoul. 옛 `:` 꼴 id 도 받는다(변경점 4).
비밀 마스킹: 올리기 시점에 키·토큰 패턴을 가리고 `masked_count` 기록.

---

## 상세 (서버 `server/` 구현 기준 — v0 상세를 v1 로 이어받음)

⊕ 표시는 v0 처음 표에 없던 추가 항목이다(v1 에서 계약에 들어왔다). 추가는 안 써도 처음 표대로 동작한다.

### 공통
- 요청·응답 본문은 UTF-8 JSON. 본문 상한 1MB.
- 시각은 모두 ISO 8601, 밀리초, `+09:00` (예: `2026-11-05T12:22:10.710+09:00`).
- 오류는 `{"error": "<코드>", "message": "<사람용 설명>"}`.
  `400 bad_request|bad_json|bad_address|bad_id`, `401 unauthorized`, `403 forbidden`, `404 not_found`, `409 id_conflict`, `413 too_large`.
- CORS 허용(`*`), `OPTIONS` 응답. `/v0/health` 만 토큰 없이 된다.
- **커서**: 서버가 편지에 매기는 단조 증가 정수 `seq` 를 **문자열**로 준 것. **연속은 아니다**(빈 번호가 생길 수 있다 — 같은 값과 비교하지 말고 크기만 본다). 처음엔 `since` 를 비우거나 `0`. `since` 보다 큰 것만 오래된 순으로 준다. 비어 있으면 `next_cursor` 는 받은 `since` 그대로.
- **쪽 크기**: `limit` (기본 100, 최대 500). 응답 `has_more: true` 면 `next_cursor` 로 이어 받는다(정확함 — false 면 마지막 쪽). `since` 가 서버 마지막 커서보다 크면 409 `cursor_ahead`. 오류 중 5xx·408·429 는 다시 시도할 것.

### 주소
- 게시판 주소: `<종류>:<이름>` (`role:coordinator`, `proj:server-tools`). URL 에서는 첫 `:` 를 `__` 로 (`/v0/boards/role__coordinator/letters`). `%3A` 퍼센트 인코딩도 된다.
- `to`/`cc` 는 문자열 목록. 문자열 하나(`"role:x"`)나 쉼표 구분도 받는다.
- `to: ["all"]` = 방송. 다른 수신자와 섞으면 400.
- ⊕ `user` = 폰으로 참여하는 사용자. **관리자 토큰만** `from: "user"` 로 보낼 수 있고, 사용자 앞 편지는 `to: ["user"]`, 목록은 `/v0/boards/user/letters`(관리자 토큰).
- 접두어 없는 이름(`team-infra`)도 받는다 — 현행 볼트 `inbox.py` 와 같이 `role:lead`·`proj:team-infra` 게시판 모두가 받는다.

### POST /v0/letters
본문:
```json
{"id": "선택", "from": "role:coordinator", "to": ["role:lead"], "cc": ["proj:p29"],
 "subject": "제목", "body_md": "# 제목\n\n본문", "impact": "high", "for_program": "teams",
 "meta": {"type": "handoff", "domain": "meta", "status": "open", "needs_review": false}}
```
- 권한: 게시판 토큰은 **자기 주소로만** `from` 을 쓴다(아니면 403). 관리자 토큰은 아무 `from`. `from` 을 빼면 토큰 주소.
- `impact`: `low|medium|high` 또는 빈 문자열.
- ⊕ `meta`: 그 밖의 frontmatter 키(순서 보존). 볼트 편지를 손실 없이 옮기고 export 에서 되살리는 데 쓴다. 키는 `[A-Za-z_][A-Za-z0-9_-]*`.
  - `meta._fm` 은 예약: 표준형으로 못 되살리는 원문 모양(`text` = frontmatter 원문, `sep` = 닫는 `---` 뒤 빈 줄, `eof_nl`, `crlf`). `server/letterfmt.parse_markdown` 이 채운다. 손으로 넣지 않아도 된다. frontmatter 로는 안 나간다.
- `id`: 영숫자·`_`·`.`·`:`·`@`·`-` 만, 200자 이하. `:` 는 옛 클라이언트 id 호환용 — 새 id 는 `__` 를 쓴다(URL 에서는 그대로 또는 `%3A`). 없으면 서버가 `YYMMDD-HHMMSS_<from>_<6자리>` 로 만든다. `<from>` 은 `:` → `__` (예: `261105-122210_role__coordinator_119658`).
- 멱등: 같은 `id` 가 이미 있으면 **저장하지 않고** 처음 것의 `id`·`created_at` 을 준다(본문이 달라도 처음 것이 정본). 같은 id 를 다른 `from` 이 보내면 409.
- 마스킹: `subject`·`body_md`·`meta` 의 문자열에서 키·토큰 패턴을 `[MASKED]` 로 바꾸고 개수를 센다.
- 응답: 새로 저장 `201`, 중복 `200`.
```json
{"id": "...", "created_at": "...", "masked_count": 0, "duplicate": false, "cursor": "17"}
```

### GET /v0/boards/<주소>/letters
- 권한: 그 주소의 게시판 토큰 또는 관리자.
- 쿼리: `since`, `state=unread|all`(기본 all), `limit`, ⊕ `reader=<주소>`(관리자만: 읽음 판정과 `acked_at` 을 그 주소의 ack 로 — 폰은 `reader=user`), ⊕ `wait=<초>`(수, 소수 허용, 최대 30, 긴 폴링: 줄 편지가 없으면 **이 게시판 앞** 새 편지가 생길 때까지 기다렸다 바로 답한다. 시간이 다 되면 빈 목록. 기다리는 동안 서버는 DB 를 읽지 않는다 — 80게시판이 `wait=25` 로 붙어도 한가할 때 부하가 거의 없다. 클라이언트 HTTP 타임아웃은 wait 보다 길게).
- 갈래: `to` 에 내 주소(또는 접두어 없는 내 이름) · `cc` 에 내 주소 · `to: all` 방송. **내가 보낸 방송은 내 게시판에 안 뜬다**(내가 나를 `to`/`cc` 로 넣었으면 뜬다).
- `state=unread`: **이 게시판이** ack 하지 않은 것. ack 는 게시판마다 따로다(방송을 한 곳이 읽어도 다른 곳엔 안 읽음).
- 응답:
```json
{"board": "role:lead", "next_cursor": "17", "has_more": false,
 "letters": [ {편지 객체 …, "why": ["to"], "acked_at": null} ]}
```

### 편지 객체 (GET /v0/letters/<id> 와 목록의 원소)
```json
{"id": "...", "seq": 17, "cursor": "17", "from": "role:coordinator", "to": ["role:lead"], "cc": [],
 "subject": "...", "body_md": "...", "impact": "high", "for_program": "teams", "meta": {},
 "masked_count": 0, "created_at": "...", "acks": [{"board": "role:lead", "acked_at": "..."}]}
```
게시판 목록에서는 `why`(`to`/`cc`/`all`)와 그 게시판의 `acked_at`(없으면 null)이 더 붙는다.
- GET /v0/letters/<id> 권한: 관리자 · 보낸 게시판 · 받는 게시판. 그 밖은 403, 없으면 404.

### POST /v0/letters/<id>/ack
- 본문 없음(또는 `{}`). 게시판 토큰은 자기 게시판으로 기록하며, 그 편지의 수신 게시판이어야 한다(아니면 403).
- 관리자 토큰은 ⊕ `{"board": "<주소>"}` 로 대신 확인할 수 있다(없으면 `"user"` 로 기록).
- 두 번째 이후는 처음 시각을 그대로 준다(`already: true`).
```json
{"id": "...", "board": "role:lead", "acked": true, "acked_at": "...", "created_at": "...", "already": false}
```
- 지연 = `acked_at - created_at` (둘 다 서버 시계).

### GET /v0/export
- 권한: 관리자만. 쿼리 `since`, `limit`. 커서는 목록과 같은 `seq`.
```json
{"next_cursor": "17", "has_more": false,
 "letters": [{"id": "...", "seq": 17, "filename": "<id>.md", "created_at": "...", "masked_count": 0,
              "markdown": "---\ntype: handoff\n…\nid: <id>\n---\n\n# 제목\n\n본문\n"}]}
```
- `markdown` 은 `reference/sample_letter.md` 형식: frontmatter 순서 `type, domain, from, to, cc, for_program, created, updated, status, needs_review, impact`, 그다음 `meta` 의 나머지 키(들어온 순서), 맨 끝 `id`.
  - `to` 는 하나면 스칼라(`to: role:x`), 여럿이면 `[a, b]`. `cc` 는 늘 목록, 비었으면 줄을 뺀다.
  - `created`/`updated` 가 `meta` 에 없으면 `created_at` 의 `YYMMDD`.
  - `body_md` 첫 줄이 `# ` 제목이 아니면 `# <subject>` 를 앞에 붙인다.
  - 볼트 편지를 frontmatter 를 `meta` 로, 제목 줄 포함 본문을 `body_md` 로 올리면 export 는 **원문 + `id:` 한 줄**과 똑같다. 표준형이 아닌 모양(키 순서·`cc: []`·CRLF 등)은 `meta._fm` 으로 지킨다(시험 `server/tests/test_vault.py`, 도구 `server/vault.py`).
  - `filename` 은 id 의 `:` 를 `__` 로 바꾼 것(Windows).
- ⊕ GET `/v0/letters/<id>/md`: 한 통을 같은 마크다운으로(`text/markdown`). 권한은 편지 읽기와 같다.

### GET /v0/health
```json
{"ok": true, "api": "v0", "version": "0.1.0", "time": "...", "uptime_s": 12, "letters": 3, "acks": 1,
 "waiting": 80, "push": {"enabled": false}, "cursor": "3"}
```
`waiting` = 긴 폴링으로 기다리는 요청 수. `push` = 푸시 훅 상태(켜졌으면 `sent`·`failed`·`dropped`·`queued`).

### ⊕ 푸시 (ntfy, 기본 꺼짐)
서버를 `--ntfy-config <파일>` 로 띄우면, 새 편지(중복 재전송 제외)가 설정한 주소 앞일 때 ntfy 로 JSON 발행 `{topic, title, message, priority, tags, click}` 을 한다. 제목은 마스킹된 것, 본문은 안 보낸다. `click` 은 `<설정 click>#/l/<id>`(폰 웹 편지 화면). 꼴은 폰 웹 다리 `web/tools/ntfy_bridge.py` 와 같다: title `[impact] 제목`, message `보낸이 → 받는이`. 설정 형식은 `server/notify.py`·`server/README.md` §5.

### ⊕ GET /v0/boards
알려진 게시판 목록(토큰이 있거나 편지를 주고받은 주소). 관리자는 전부, 게시판 토큰은 자기 것만.
`{"boards": [{"address": "role:coordinator", "url": "role__coordinator"}]}`. ⊕ `?reader=<주소>` 면 원소마다 `"unread": <수>`(그 주소 ack 기준 안 읽은 수). 관리자가 `reader=user` 로 물으면 `user` 게시판도 늘 함께 준다

### ⊕ GET /v0/letters?since=&limit=
관리자 전용 전체 편지 목록(폰 웹의 「전체」 화면용). 응답 꼴은 게시판 목록과 같다(`why`·`acked_at` 없음).

### ⊕ 정적 파일
서버를 `--web-dir web` (기본: 저장소 `web/` 가 있으면 그것)로 띄우면 `/v0/` 밖의 GET 은 그 폴더 파일을 준다(`/` 와 `/web/` 모두 → `index.html`, `/web/app.js` = `web/app.js`). 폰 웹을 API 와 같은 출처에서 연다.
