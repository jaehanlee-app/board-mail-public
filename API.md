# API 계약 v1 (P1 시제품 — 통합 담당 F 가 v0 를 고정, 세션 A 가 v1 추가분 14~25 를 구현·기록)

> **경로 접두어는 `/v0/` 그대로다.** v1 은 *계약 문서* 판이다 — v0 표가 비워 둔 부분을 서버(WP1) 구현대로 확정하고,
> 클라이언트(WP2)·폰 웹(WP3)이 그대로 따르도록 맞췄다. 기존 요청은 모두 그대로 동작한다(깨지는 변경 없음).
> 계약 시험: `tests/contract/` (실제 서버를 띄워 `board_send`·`board_inbox`·`board_watch`·`web/` 를 돌린다).
> 바꾸면 이 파일과 변경점 표를 고치고 PR 에 적는다.

## v0 → v1 변경점

| # | 항목 | v0 (처음 표) | v1 (확정) | 고친 곳 |
|---|---|---|---|---|
| 1 | 편지 목록 응답 | 「`next_cursor` 포함」만 | `{board, letters:[…], next_cursor:"<문자열>", has_more}`. 오래된 순, 빈 쪽이면 `next_cursor` = 받은 `since` | 클라이언트: `has_more:false` 면 쪽 넘김 멈춤 |
| 2 | 같은 id 재전송 | 「중복으로 무시」 | 새로 저장 **201** `duplicate:false`, 같은 id 재전송 **200** `duplicate:true` + 처음 것의 `id`·`created_at`(본문이 달라도 처음 것이 정본). 같은 id·다른 `from` 은 **409** `id_conflict` = 성공 아님 | 클라이언트: 200 `duplicate` = 「중복 무시」 성공(코드 0), 409 = 충돌 오류(코드 2). 웹: 같은 화면 재전송은 같은 id |
| 3 | 게시판 목록 | 없음 | **`GET /v0/boards`** → `{boards:[{address, url}]}`. 관리자 = 전부, 게시판 토큰 = 자기 것 | 웹: 로그인 때 토큰 확인은 `GET /v0/boards/user/letters?limit=1`(관리자만 200) |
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
| 14 | 게시판 목록 내용 | `{address, url}` | `{address, url, label, registered, unread, letters, open, last_activity}`. `?user=1` 이면 폰 `user` 를 (편지가 없어도) 맨 위에. `?stats=0` 이면 수 없이, 관리자 `?reader=user` 면 안 읽은 수를 폰 기준으로, `?deleted=1` 이면 지운 것도 | 웹: 게시판마다 `state=unread` 를 따로 부르지 않아도 된다(세션 C 요청) |
| 15 | 게시판 하나 | 없음 | ⊕ `GET /v0/boards/<주소>` → 받은 수·안 읽은 수·열린 수·보낸 수·최근 받음/보냄/확인·토큰 수 | 없음 |
| 16 | 게시판 생성·삭제 | 토큰 발급 = 암묵 생성 | ⊕ 게시판 표. `POST /v0/admin/boards` 생성, `DELETE /v0/admin/boards/<주소>` 삭제(편지는 남기고 그 게시판 토큰 폐기). 토큰을 발급하면 게시판이 없을 때 자동 생성 | CLI `board-admin board …` |
| 17 | 방송 시작점 | 모든 방송이 모든 게시판에 | 기본은 그대로(나중에 만든 게시판도 옛 방송을 다 받는다 — 볼트 이전 뒤 게시판을 만드는 흐름, 세션 H). 게시판을 만들 때 `from_now: true` 면 **그 뒤의** 방송만(새 자리가 옛 방송 수백 통으로 깨지 않게). `backfill: true` 는 다시 옛 방송까지 | 클라이언트·웹 변경 없음 |
| 18 | 토큰 관리 API | CLI 만 | ⊕ `GET/POST /v0/admin/tokens`, `DELETE /v0/admin/tokens/<id>` | CLI `board-admin token …` |
| 19 | 통계 | 없음 | ⊕ `GET /v0/admin/stats` — 전체 수·24시간 수·확인 지연(p50/p90/최대)·게시판별 수·최근 편지·경로별 요청 수/지연 | CLI `board-admin stats` |
| 20 | 편지 상태 | frontmatter `status` 글자일 뿐 | 편지 객체에 `status`(기본 `open`, 볼트 편지는 frontmatter 값)·`status_at`·`status_by`, ⊕ `POST /v0/letters/<id>/status {"status":"done"}`(관리자·보낸·받는 게시판), 목록에 `?status=`, 한 통 조회에 `status_history`. export 의 `status:` 줄도 바뀐다 | 클라이언트·웹: 「처리 완료」 단추에 쓸 수 있다 |
| 21 | 일괄 확인 | 한 통씩 | ⊕ `POST /v0/boards/<주소>/ack {"ids":[…]}` 또는 `{"until":"<커서>"}`(그때까지 안 읽은 것 전부). 한 트랜잭션 | 클라이언트 `--ack-all` 을 한 요청으로 |
| 22 | 일괄 올리기 | 한 통씩 | ⊕ `POST /v0/letters/batch {"letters":[…]}` (200통까지). 한 통씩 저장·결과를 통마다 | 볼트 가져오기·이전(H) |
| 23 | 크기 상한 | 「1MB」 | 요청 본문 8MB(한글 `\uXXXX` 이스케이프 여유), `body_md` 는 UTF-8 **1MB**, 넘으면 413(16MB 까지는 읽어 버리고 답한다). 목록·export **한 쪽은 8MB** 를 넘지 않게 앞에서 자르고 `has_more: true` | 클라이언트: `has_more` 를 끝까지 따라간다(이미 그렇게 함) |
| 24 | 상태·지표 | `/v0/health` | ⊕ `GET /healthz` → `ok`(DB 를 읽을 수 있으면 200, 아니면 503), ⊕ `GET /metrics`(=`/v0/metrics`) Prometheus 텍스트(경로별 요청 수·지연 히스토그램·편지 수·대기 수). health 에 `schema_version`·`contract` | 운영(H): launchd·감시에 healthz |
| 25 | 스키마 | 판 없음 | DB `meta.schema_version` = **2**. 서버가 시작할 때 차례로 올린다(편지가 있으면 먼저 `<db>.pre-v2-<시각>` 사본). DB 가 코드보다 새 판이면 시작하지 않는다 | 운영: `board-admin migrate` |
| 26 | 목록 `has_more` | `len ≥ limit` (마지막 쪽이 꽉 차면 true) | limit+1 로 읽어 **정확히**: 마지막 쪽이면 false(바이트 상한으로 잘렸으면 true) | 서버(통합 F 검토) |
| 27 | `wait` | 정수 초만(소수면 400) | **수**(소수 허용), 최대 30 | 서버(통합 F) |
| 28 | 커서가 서버보다 앞 | 빈 목록·`next_cursor`=since (감시가 영영 조용히 놓침) | **409 `cursor_ahead`** `{cursor:"<서버 마지막>"}` — 새 DB·seq-floor 없는 복원 뒤. 받으면 커서를 버리고 처음부터(알린 id 로 중복 거름) | 서버·`board_watch`(통합 F) |
| 29 | `user` 의 접두어 없는 이름 매칭 | `to:["user"]` 가 `role:user` 게시판에도 뜸 | `user` 는 stem 매칭에서 뺀다 | 서버(통합 F) |
| 30 | 5xx | 웹: 오류로 보고 보낼 편지함 항목을 버림 | **5xx·408·429 = 다시 시도**(파이썬 클라이언트와 같다). 웹 보낼 편지함은 남겼다가 다시 보냄, flush 중 새 항목 보존 | 웹(통합 F) |
| 31 | 운영 | — | 서버는 떠 있는 동안 `<DB>.server.lock` flock — `restore` 는 그것으로 판단(죽은 뒤 남은 `-shm` 에 안 속음). 긴 폴링은 기다리는 동안 DB 연결을 놓는다(대기 1건 = fd 1). 서버는 시작 때 열린 파일 상한을 4096 으로 | 서버·`server/install_macos.sh`(통합 F) |
| 32 | 폰 게시판 목록 | 게시판마다 목록을 끝까지 받아 셈(80게시판 요청 260·760MB) | `GET /v0/boards?reader=user&user=1` 한 번(14번의 `unread`) | 웹(통합 F) |
| 33 | 대신 읽는 이의 안 읽음 | `reader=user` 면 폰이 보낸 답장도 「안 읽음」 | `reader` 가 그 게시판이 아니면 **reader 가 보낸 편지는 안 읽음에서 뺀다**(목록 `state=unread`·통계 `unread` 둘 다) | 서버·웹(통합 F 2라운드) |
| 34 | 게시판 목록의 접두어 없는 이름 | `to: staff-29` 가 게시판 `staff-29` 로 따로 나옴(80명 → 목록 160개) | 받는 이 중 `<종류>:<이름>` 과 `user` 만 게시판으로 센다(접두어 없는 이름은 `role:`·`proj:` 게시판이 받는다) | 서버(통합 F 2라운드) |
| 35 | 커서가 서버보다 앞(전체·내보내기) | `/v0/letters`·`/v0/export` 는 검사 없음 | 28번과 같은 **409 `cursor_ahead`** — `vault_export --state` 는 처음부터 다시, ntfy 다리는 서버 커서로 맞춤 | 서버·tools·web/tools(통합 F 2라운드) |
| 36 | 옛 DB 없이 복원 | `--seq-floor` 를 안 주면 백업의 seq 에서 이어 매김 → 감시 커서 이하 번호라 새 편지를 조용히 놓침 | 옛 DB 가 없고 `--seq-floor` 도 없으면 다음 번호를 **백업 최대 + 1,000,000** 으로 띄운다 | `server.backup restore`(통합 F 2라운드) |
| 37 | 클라이언트 운영 | — | `board_watch --check`(설치 확인: 알린 것으로 안 적음), 첫 실행 회수분은 지연 기록에서 뺌(`backlog: true`), 깨진 상태 파일 경고·꼴 검사·fsync, 폴백 깨움은 볼트 편지 frontmatter id 도 알린 것으로, 복구 직전 볼트 한 번 더, `board_inbox --ack` 는 그 편지 초인종을 지움, 초인종 열쇠 `:`→`__`, 없는 파일 보내기 = 코드 2 | 클라이언트(통합 F 2라운드) |
| 38 | 볼트 가져오기 | `--ack closed` 만 | ⊕ `--ack closed+broadcast` — 열린 방송도 읽음(P3 첫날 80명이 묵은 방송으로 깨지 않게). 접두어 없는 `from` 은 서버 게시판 중 이름이 같은 것이 하나면 그 주소 | tools(통합 F 2라운드) |

## 끝점 요약

인증: `Authorization: Bearer <board token>` — 토큰 하나 = 게시판(주소) 하나. 관리자 토큰은 모든 게시판(폰 웹용).
주소 예: `role:coordinator`, `proj:server-tools`. URL에서는 `:`를 `__`로.

| 메서드 | 경로 | 하는 일 |
|---|---|---|
| POST | `/v0/letters` | 편지 올리기. 본문 JSON `{id?, from, to:[...], cc:[...], subject, body_md, impact, for_program, meta?}` → 201/200 `{id, created_at, masked_count, duplicate, cursor}`. 같은 id 재전송은 200 `duplicate:true`(멱등). |
| POST | `/v0/letters/batch` | 여러 통 한 번에 `{letters:[…]}` → 통마다 결과 |
| GET | `/v0/boards` | 게시판 목록 `{boards:[{address, url, label, registered, unread, letters, open, last_activity}]}` |
| GET | `/v0/boards/<주소>` | 게시판 하나의 통계 |
| GET | `/v0/boards/<주소>/letters?since=<cursor>&state=unread&limit=&wait=&status=` | 내 앞 편지(to·cc·방송 `all`) `{board, letters, next_cursor, has_more}` |
| POST | `/v0/boards/<주소>/ack` | 한꺼번에 확인 `{ids:[…]}` 또는 `{until:"<커서>"}` |
| POST | `/v0/letters/<id>/ack` | 수신 확인(읽음). 지연 측정 기준점 |
| POST | `/v0/letters/<id>/status` | 상태 바꾸기 `{status:"done"}` |
| GET | `/v0/letters/<id>` | 편지 한 통 (`/md` 를 붙이면 마크다운) |
| GET | `/v0/letters?since=&limit=&status=` | 관리자 전체 목록 |
| GET | `/v0/export?since=<cursor>` | 볼트 사본 내보내기용(같은 id, 마크다운+frontmatter) |
| GET·POST·DELETE | `/v0/admin/boards`, `/v0/admin/boards/<주소>` | 게시판 목록(통계 포함)·생성·조회·삭제 (관리자) |
| GET·POST·DELETE | `/v0/admin/tokens`, `/v0/admin/tokens/<id>` | 토큰 목록·발급·폐기 (관리자) |
| GET | `/v0/admin/stats` | 전체·게시판별 통계, 최근 편지, 요청 지표 (관리자) |
| GET | `/v0/health` | 상태 (토큰 없이) |
| GET | `/healthz`, `/metrics` | 살아 있음 확인(텍스트 `ok`), Prometheus 지표 (토큰 없이) |

편지 id 형식: `YYMMDD-HHMMSS_<from:→__>_<6자리 난수>`. 시간은 Asia/Seoul. 옛 `:` 꼴 id 도 받는다(변경점 4).
지휘 계통 라벨(261220): 편지를 읽어 주는 응답마다 `chain: {받는 주소: "적합"|"부적합"|"허가:<범위>"}`가 붙는다(to·cc 전부). 같은 팀·상대 팀장 → 적합, 다른 팀 팀원 → 부적합, 허가 표(`BOARD_MAIL_CHAIN_PERMITS`, 기본 `_meta/teams/chain-permits.tsv`: 보내는 쪽·받는 쪽·범위, 탭 구분, 칸은 주소·`team:팀`·`*`)에 있는 쌍 → 허가. 예외 적합: user·all·role:coordinator·조직 정보 없는 주소·회신(`in_reply_to` 로 받은 편지의 보낸 이). **막지 않는다** — 라벨만 붙는다. 읽을 때 계산하므로 명부(board_meta)가 바뀌면 따라 바뀐다. 최상위 `in_reply_to` 는 `meta.in_reply_to` 로 남는다.

병존 시범 「그림자 주소」(261221, 관리자): `POST /v0/admin/shadows {entries:[{source, shadow?, hours?}], hours?}`(shadow 기본 `<source>-codex`, 살아 있는 게시판이어야 함, 기한 기본 48시간·최대 14일, 지나면 저절로 해제) · `GET /v0/admin/shadows` · `POST /v0/admin/shadows/delete {sources?}`(비우면 전부). source 앞 새 편지는 shadow 게시판에도 복사 배달된다 — 남이 보는 to·cc·내보내기에는 안 나오고, shadow 쪽 응답에만 `shadow: true`(`meta.shadow`·`why:["shadow"]`). shadow 가 보내는 편지는 받는 쪽이 `role:lead` 하나로 바뀌고(`meta.shadow_reply`), shadow 는 편지 상태를 바꾸지 못한다(ack 는 자기 몫만).

비밀 마스킹: 올리기 시점에 키·토큰 패턴을 가리고 `masked_count` 기록.

---

## 상세 (서버 `server/` 구현 기준 — v0 상세를 v1 로 이어받음)

⊕ 표시는 v0 처음 표에 없던 추가 항목이다(v1 에서 계약에 들어왔다). 추가는 안 써도 처음 표대로 동작한다.

### 공통
- 요청·응답 본문은 UTF-8 JSON. 본문 상한 1MB.
- 시각은 모두 ISO 8601, 밀리초, `+09:00` (예: `2026-11-05T12:22:10.710+09:00`).
- 오류는 `{"error": "<코드>", "message": "<사람용 설명>"}`.
  `400 bad_request|bad_json|bad_address|bad_id`, `401 unauthorized`, `403 forbidden`, `404 not_found`, `409 id_conflict`, `411 length_required`(chunked), `413 too_large`, `500 internal|schema_too_new`.
- CORS 허용(`*`), `OPTIONS` 응답(`GET, POST, DELETE`). `/v0/health`·`/healthz`·`/metrics` 만 토큰 없이 된다.
- 요청 본문 상한 8MB, `body_md` 상한 UTF-8 1MB(변경점 23). 상한을 넘거나 Content-Length 가 틀리면 그 연결은 응답 뒤 닫힌다(16MB 이하 초과분은 읽어 버리고 keep-alive 유지).
- **커서**: 서버가 편지에 매기는 단조 증가 정수 `seq` 를 **문자열**로 준 것. **연속은 아니다**(빈 번호가 생길 수 있다 — 같은 값과 비교하지 말고 크기만 본다). 처음엔 `since` 를 비우거나 `0`. `since` 보다 큰 것만 오래된 순으로 준다. 비어 있으면 `next_cursor` 는 받은 `since` 그대로.
- **쪽 크기**: `limit` (기본 100, 최대 500). 응답 `has_more: true` 면 `next_cursor` 로 이어 받는다. 큰 본문이 몰리면 한 쪽이 8MB 를 넘지 않게 `limit` 보다 적게 줄 수 있다(그때도 `has_more: true`).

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
- `id`: 영숫자·`_`·`.`·`:`·`@`·`-` 만, 200자 이하. `:` 는 옛 클라이언트 id 호환용 — 새 id 는 `__` 를 쓴다(URL 에서는 그대로 또는 `%3A`). 없으면 서버가 `YYMMDD-HHMMSS_<from>_<6자리>` 로 만든다. `<from>` 은 `:` → `__` (예: `261105-122210_role__coordinator_119658`).
- 멱등: 같은 `id` 가 이미 있으면 **저장하지 않고** 처음 것의 `id`·`created_at` 을 준다(본문이 달라도 처음 것이 정본). 같은 id 를 다른 `from` 이 보내면 409.
- 주소 가드(261114, 새 편지에만 적용 — 같은 id·같은 발신자의 이미 있는 편지는 검사 없이 「중복」): 꼬리 없는 `to`/`cc`/`ack_for` 주소는 그 기기 게시판이 하나뿐이면 거기로 돌리고(응답 `redirected`), 여럿이면 409 `ambiguous_address`(후보 목록). 이미 꼬리 없는 짝이 있는 새 게시판은 `address_pair` 로 거부. `in_reply_to` 가 가리키는 편지의 보낸 사람이 새 편지의 받는 쪽(to·cc)에 없으면 409 `reply_target_mismatch`.
  - `force: true`(본문 최상위 또는 `meta.force`)는 `reply_target_mismatch` 만 건너뛴다. **실수 방지용 안전핀이지 보안 장치가 아니다** — 일부러 다른 사람에게 답하려는 호출자가 쓰라고 있는 것이고, 막을 이유가 없으니 토큰이 있으면 누구나 쓸 수 있다(지금 그대로 둔다 · team-infra 261211). `ambiguous_address`·`id_conflict` 는 force 로 못 건너뛴다.
- 마스킹: `subject`·`body_md`·`meta` 의 문자열에서 키·토큰 패턴을 `[MASKED]` 로 바꾸고 개수를 센다.
- 응답: 새로 저장 `201`, 중복 `200`.
```json
{"id": "...", "created_at": "...", "masked_count": 0, "duplicate": false, "cursor": "17"}
```

### GET /v0/boards/<주소>/letters
- 권한: 그 주소의 게시판 토큰 또는 관리자.
- 쿼리: `since`, `state=unread|all`(기본 all), `limit`, ⊕ `status=<상태>`(예: `open`), ⊕ `reader=<주소>`(관리자만: 읽음 판정과 `acked_at` 을 그 주소의 ack 로 — 폰은 `reader=user`), ⊕ `wait=<초>`(최대 30, 긴 폴링: 줄 편지가 없으면 **이 게시판 앞** 새 편지가 생길 때까지 기다렸다 바로 답한다. 시간이 다 되면 빈 목록. 기다리는 동안 서버는 DB 를 읽지 않는다 — 80게시판이 `wait=25` 로 붙어도 한가할 때 부하가 거의 없다. 클라이언트 HTTP 타임아웃은 wait 보다 길게).
- 갈래: `to` 에 내 주소(또는 접두어 없는 내 이름) · `cc` 에 내 주소 · `to: all` 방송. **내가 보낸 방송은 내 게시판에 안 뜬다**(내가 나를 `to`/`cc` 로 넣었으면 뜬다). `from_now` 로 만든 게시판은 그 뒤 방송만(변경점 17).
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
 "masked_count": 0, "created_at": "...", "status": "open", "status_at": null, "status_by": null,
 "acks": [{"board": "role:lead", "acked_at": "..."}]}
```
게시판 목록에서는 `why`(`to`/`cc`/`all`)와 그 게시판의 `acked_at`(없으면 null)이 더 붙는다. 한 통 조회(`GET /v0/letters/<id>`)에는 `status_history: [{status, by, at}]` 가 더 붙는다.
- GET /v0/letters/<id> 권한: 관리자 · 보낸 게시판 · 받는 게시판. 그 밖은 403, 없으면 404.

### POST /v0/letters/<id>/ack
- 본문 없음(또는 `{}`). 게시판 토큰은 자기 게시판으로 기록하며, 그 편지의 수신 게시판이어야 한다(아니면 403).
- 관리자 토큰은 ⊕ `{"board": "<주소>"}` 로 대신 확인할 수 있다(없으면 `"user"` 로 기록).
- 두 번째 이후는 처음 시각을 그대로 준다(`already: true`).
```json
{"id": "...", "board": "role:lead", "acked": true, "acked_at": "...", "created_at": "...", "already": false}
```
- 지연 = `acked_at - created_at` (둘 다 서버 시계).

### ⊕ POST /v0/boards/<주소>/ack — 한꺼번에 확인
- 본문 `{"ids": ["…", …]}`(5000개까지) 또는 `{"until": "<커서>"}`(그 커서까지 이 게시판의 안 읽은 편지 전부). 한 트랜잭션.
- 게시판 토큰은 자기 게시판만, 자기 이름으로. 관리자는 기본 `user` 이름으로, `{"as": "<주소>"}` 면 그 이름으로.
- 그 게시판 앞이 아닌 id 는 `skipped`, 없는 id 는 `not_found` 로 돌려주고 나머지는 처리한다.
```json
{"board": "role:lead", "reader": "role:lead", "acked": 3, "already": 2,
 "skipped": ["…"], "not_found": ["…"], "acked_at": "..."}
```

### ⊕ POST /v0/letters/<id>/status — 상태 바꾸기
- 본문 `{"status": "done"}`. 상태는 소문자로 시작하는 32자 이하(`open`, `done`, `wip`, `cancelled` …). 같은 값이면 `changed: false`.
- 권한: 관리자(기록 이름 `by` 기본 `user`) · 보낸 게시판 · 받는 게시판(방송 포함). 그 밖은 403.
- `meta.status` 와 볼트 원문 모양(`meta._fm.text`)의 `status:` 줄도 함께 바뀌어 export·`/md` 에 반영된다. 이력은 `status_history`.
```json
{"id": "...", "status": "done", "previous": "open", "changed": true, "status_at": "...", "status_by": "role:lead"}
```

### ⊕ POST /v0/letters/batch — 여러 통 한 번에
- 본문 `{"letters": [<POST /v0/letters 본문>, …]}` (200통까지). 통마다 따로 저장한다 — 한 통의 실패가 나머지를 막지 않는다. 같은 id 재전송은 그 통만 중복.
```json
{"created": 5, "duplicates": 1, "errors": 2,
 "results": [{"index": 0, "status": 201, "id": "...", "created_at": "...", "duplicate": false, "cursor": "18", "masked_count": 0},
             {"index": 5, "status": 403, "error": "forbidden", "message": "...", "id": null}]}
```
- 팬아웃: 한 통의 `to`·`cc` 에 게시판을 여럿 넣으면 그 한 번의 쓰기로 모든 게시판 목록·긴 폴링에 한 통씩 간다. `to: ["all"]` 은 (보낸 쪽 빼고) 그 뒤로 있는 모든 게시판에.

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
{"ok": true, "api": "v0", "contract": "v1", "version": "0.1.0", "schema_version": 2, "time": "...", "uptime_s": 12,
 "letters": 3, "acks": 1, "waiting": 80, "push": {"enabled": false}, "cursor": "3"}
```
`waiting` = 긴 폴링으로 기다리는 요청 수. `push` = 푸시 훅 상태(켜졌으면 `sent`·`failed`·`dropped`·`queued`).

### ⊕ 푸시 (ntfy, 기본 꺼짐)
서버를 `--ntfy-config <파일>` 로 띄우면, 새 편지(중복 재전송 제외)가 설정한 주소 앞일 때 ntfy 로 JSON 발행 `{topic, title, message, priority, tags, click}` 을 한다. 제목은 마스킹된 것, 본문은 안 보낸다. `click` 은 `<설정 click>#/l/<id>`(폰 웹 편지 화면). 꼴은 폰 웹 다리 `web/tools/ntfy_bridge.py` 와 같다: title `[impact] 제목`, message `보낸이 → 받는이`. 설정 형식은 `server/notify.py`·`server/README.md` §5.

### ⊕ GET /healthz · GET /metrics
- `/healthz`: DB 를 읽을 수 있으면 200 `ok\n`(text/plain), 아니면 503. launchd·감시 스크립트용.
- `/metrics` (= `/v0/metrics`): Prometheus 텍스트 0.0.4.
  - `board_mail_requests_total{method,route,status}`, `board_mail_request_seconds_bucket|sum|count{method,route}` — route 는 `/v0/boards/{b}/letters` 같은 틀(긴 폴링은 `…?wait` 로 따로 센다).
  - `board_mail_letters`, `_acks`, `_tokens_active`, `_cursor`, `_longpoll_waiting`, `_schema_version`, `_db_bytes`, `_uptime_seconds`, (푸시 켜짐) `_push_sent`·`_push_failed`.

### ⊕ GET /v0/boards
- 관리자: 등록된 게시판 + 편지를 주고받았지만 등록 안 된 주소(`registered: false`, `user` 앞 편지가 있으면 `user` 도). 게시판 토큰: 자기 것 하나.
- 쿼리: `user=1`(폰 `user` 를 늘 맨 위에), `stats=0`(수 빼기), `reader=<주소>`(관리자: 안 읽은 수를 그 주소 ack 기준으로, 폰은 `user`), `deleted=1`(지운 것도).
```json
{"boards": [{"address": "user", "url": "user", "label": "", "registered": false, "unread": 1, "letters": 4, "open": 4, "last_activity": "..."},
            {"address": "role:coordinator", "url": "role__coordinator", "label": "dev2", "registered": true, "unread": 0, "letters": 12, "open": 3, "last_activity": "..."}]}
```
- `unread` = 그 게시판(또는 reader)이 ack 하지 않은 수, `letters` = 그 게시판 앞 전체, `open` = 그 가운데 상태 `open`, `last_activity` = 받음·보냄·확인 중 가장 최근.

### ⊕ GET /v0/boards/<주소>
권한: 그 게시판 토큰 또는 관리자.
`{address, url, label, registered, deleted_at, letters, unread, open, sent, last_received_at, last_sent_at, last_ack_at, last_activity, tokens}`

### ⊕ 관리 API /v0/admin (관리자 토큰)
| 메서드 | 경로 | 본문·쿼리 | 응답 |
|---|---|---|---|
| GET | `/v0/admin/boards` | `deleted=1`, `discovered=0` | `{boards:[게시판 + 통계 전부]}` |
| POST | `/v0/admin/boards` | `{address, label?, from_now?, backfill?, token?, token_label?}` | 201 새로 / 200 이미 있음 `{address, url, label, created_at, deleted_at, first_seq, created, token?:{id, token}}` (지운 게시판은 되살린다) |
| GET | `/v0/admin/boards/<주소>` | | 게시판 하나 통계 |
| POST | `/v0/admin/boards/meta` | `{entries:[{address, team, lead, display_name?}]}` | 조직 정보를 통째로 교체(없어진 주소는 지움) → `{count}`. 이후 `GET /v0/boards`·`/v0/boards/<주소>`·`/v0/admin/boards` 항목에 `team`(팀 슬러그)·`lead`(팀장 주소)·`is_lead`(주소==lead)·`display_name`이 붙는다(없으면 `""`·`false`). 게시판이 없는 주소도 조직 정보가 있으면 목록에 나온다. 채우는 도구: `tools/team_map.py <볼트 _meta/teams>` |
| DELETE (또는 POST `…/delete`) | `/v0/admin/boards/<주소>` | | `{address, deleted, tokens_revoked}` — 편지·확인 기록은 남긴다. 등록 안 된 주소는 404 |
| GET | `/v0/admin/tokens` | `revoked=0`, `address=` | `{tokens:[{id, address, admin, label, created_at, revoked_at}]}` (원문 없음) |
| POST | `/v0/admin/tokens` | `{address}` 또는 `{admin:true}`, `label?` | 201 `{id, token, address, admin, label}` — **원문은 이때 한 번만** |
| DELETE (또는 POST `…/revoke`) | `/v0/admin/tokens/<id>` | | `{id, revoked}`, 없으면 404 |
| GET | `/v0/admin/stats` | `recent=20` | `{letters, letters_24h, acks, acks_24h, open, boards, tokens, masked_letters, ack_latency_ms_24h:{n,p50,p90,max}, cursor, schema_version, per_board:[…], recent:[…], requests:{"GET /v0/boards": {count, avg_ms, p50_le_s, p95_le_s, errors}}, waiting, push}` |

CLI 는 같은 일을 한다: `server/board-admin board|token|stats …` (로컬 DB 또는 `--url`).

### ⊕ GET /v0/letters?since=&limit=&status=
관리자 전용 전체 편지 목록(폰 웹의 「전체」 화면용). 응답 꼴은 게시판 목록과 같다(`why`·`acked_at` 없음).

### ⊕ 스키마 판
- DB 의 `meta` 표 `schema_version`. 지금 **2**: v1 + 게시판 표(`boards`)·편지 상태 열(`status`, `status_at`, `status_by`)·상태 이력(`status_log`)·통계용 색인.
- 서버(또는 `board-admin migrate`)가 열 때 차례로 올린다. 판마다 한 트랜잭션이고, 실패하면 되돌린다. 편지가 있는 DB 는 먼저 `<db>.pre-v<N>-<시각>` 사본을 뜬다.
- DB 판이 코드보다 높으면 `schema_too_new` 로 시작하지 않는다(옛 코드로 내려 돌리지 않게).

### meta 의 예약 키
`_fm`(서버 왕복 보조), `vault_fmt`(세션 H `tools/vaultfmt.py` 왕복 보조)는 export frontmatter 로 나가지 않는다.

### ⊕ 정적 파일
서버를 `--web-dir web` (기본: 저장소 `web/` 가 있으면 그것)로 띄우면 `/v0/` 밖의 GET 은 그 폴더 파일을 준다(`/` 와 `/web/` 모두 → `index.html`, `/web/app.js` = `web/app.js`). 폰 웹을 API 와 같은 출처에서 연다.
