# API 계약 v0 (시제품 — 세션 A가 구현, 바꾸면 이 파일을 고치고 PR에 적는다)

인증: `Authorization: Bearer <board token>` — 토큰 하나 = 게시판(주소) 하나. 관리자 토큰은 모든 게시판(폰 웹용).
주소 예: `role:coordinator`, `proj:server-tools`. URL에서는 `:`를 `__`로.

| 메서드 | 경로 | 하는 일 |
|---|---|---|
| POST | `/v0/letters` | 편지 올리기. 본문 JSON `{id?, from, to:[...], cc:[...], subject, body_md, impact, for_program}` → `{id, created_at}`. `id`를 주면 같은 id 재전송은 중복으로 무시(멱등). |
| GET | `/v0/boards/<주소>/letters?since=<cursor>&state=unread` | 내 앞 편지(to·cc·방송 `all`) 목록, `next_cursor` 포함 |
| POST | `/v0/letters/<id>/ack` | 수신 확인(읽음). 지연 측정 기준점 |
| GET | `/v0/letters/<id>` | 편지 한 통 |
| GET | `/v0/export?since=<cursor>` | 볼트 사본 내보내기용(같은 id, 마크다운+frontmatter 그대로 재구성 가능해야 함) |
| GET | `/v0/health` | 상태 |

편지 id 형식: `YYMMDD-HHMMSS_<from>_<6자리 난수>`. 시간은 Asia/Seoul.
비밀 마스킹: 올리기 시점에 키·토큰 패턴을 가리고 `masked_count` 기록.

---

## v0 상세 (세션 A 구현 `server/` 기준 — 위 표와 어긋나지 않게 **채우기만** 했다)

위 표가 계약이고, 아래는 표가 비워 둔 부분을 정한 것이다. 표에 없는 것은 **추가**(⊕)로 표시했다. 추가는 안 써도 표대로 동작한다.

### 공통
- 요청·응답 본문은 UTF-8 JSON. 본문 상한 1MB.
- 시각은 모두 ISO 8601, 밀리초, `+09:00` (예: `2026-11-05T12:22:10.710+09:00`).
- 오류는 `{"error": "<코드>", "message": "<사람용 설명>"}`.
  `400 bad_request|bad_json|bad_address|bad_id`, `401 unauthorized`, `403 forbidden`, `404 not_found`, `409 id_conflict`, `413 too_large`.
- CORS 허용(`*`), `OPTIONS` 응답. `/v0/health` 만 토큰 없이 된다.
- **커서**: 서버가 편지에 매기는 단조 증가 정수 `seq` 를 **문자열**로 준 것. 처음엔 `since` 를 비우거나 `0`. `since` 보다 큰 것만 오래된 순으로 준다. 비어 있으면 `next_cursor` 는 받은 `since` 그대로.
- **쪽 크기**: `limit` (기본 100, 최대 500). 응답 `has_more: true` 면 `next_cursor` 로 이어 받는다.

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
- ⊕ `ack_for`: 주소 목록(관리자만, 아니면 403). 저장과 **같은 트랜잭션**에서 그 게시판들의 ack 를 편지 생성 시각으로 기록한 뒤 감시를 깨운다 → 이미 닫힌 볼트 편지를 가져올 때 긴 폴링 감시가 깨지 않는다. 같은 id 가 이미 있으면(중복) 무시한다. 이렇게 들어온 편지는 푸시 훅을 부르지 않는다. 응답에 `acked_for`. (세션 H, `tools/vault_import.py --ack`)
- `id`: 영숫자·`_`·`.`·`:`·`@`·`-` 만, 200자 이하(URL 경로에서는 그대로 또는 `%3A`). 없으면 서버가 `YYMMDD-HHMMSS_<from>_<6자리>` 로 만든다. `<from>` 은 `:` → `__` (예: `261105-122210_role__coordinator_119658`).
- 멱등: 같은 `id` 가 이미 있으면 **저장하지 않고** 처음 것의 `id`·`created_at` 을 준다(본문이 달라도 처음 것이 정본). 같은 id 를 다른 `from` 이 보내면 409.
- 마스킹: `subject`·`body_md`·`meta` 의 문자열에서 키·토큰 패턴을 `[MASKED]` 로 바꾸고 개수를 센다.
- 응답: 새로 저장 `201`, 중복 `200`.
```json
{"id": "...", "created_at": "...", "masked_count": 0, "duplicate": false, "cursor": "17"}
```

### GET /v0/boards/<주소>/letters
- 권한: 그 주소의 게시판 토큰 또는 관리자.
- 쿼리: `since`, `state=unread|all`(기본 all), `limit`, ⊕ `reader=<주소>`(관리자만: 읽음 판정과 `acked_at` 을 그 주소의 ack 로 — 폰은 `reader=user`), ⊕ `wait=<초>`(최대 30, 긴 폴링: 줄 편지가 없으면 **이 게시판 앞** 새 편지가 생길 때까지 기다렸다 바로 답한다. 시간이 다 되면 빈 목록. 기다리는 동안 서버는 DB 를 읽지 않는다 — 80게시판이 `wait=25` 로 붙어도 한가할 때 부하가 거의 없다. 클라이언트 HTTP 타임아웃은 wait 보다 길게).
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
`{"boards": [{"address": "role:coordinator", "url": "role__coordinator"}]}`

### ⊕ GET /v0/letters?since=&limit=
관리자 전용 전체 편지 목록(폰 웹의 「전체」 화면용). 응답 꼴은 게시판 목록과 같다(`why`·`acked_at` 없음).

### ⊕ 정적 파일
서버를 `--web-dir web` (기본: 저장소 `web/` 가 있으면 그것)로 띄우면 `/v0/` 밖의 GET 은 그 폴더 파일을 준다(`/` 와 `/web/` 모두 → `index.html`, `/web/app.js` = `web/app.js`). 폰 웹을 API 와 같은 출처에서 연다.
