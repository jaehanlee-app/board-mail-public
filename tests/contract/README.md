# tests/contract — 통합 계약 시험 (세션 F)

**실제 서버**(`python3 -m server.app`, 임시 DB·임시 포트·시험 토큰)를 띄우고, 클라이언트 스크립트를 실제 프로세스로,
폰 웹을 실제 브라우저(Playwright·Chromium)로 돌려 `API.md` v1 대로 맞물리는지 본다. 가짜 서버는 쓰지 않는다.

```bash
python3 -m unittest discover -s tests/contract -t . -v
```
`test_web.py` 는 `node` 와 `playwright` 가 있을 때만 돈다(없으면 건너뜀).

| 확인 항목 | 시험 |
|---|---|
| 편지 목록 응답 `{letters, next_cursor}` | `ListShape` — 꼴·문자열 커서·`has_more`·쪽 이어받기 겹침/빠짐 0·클라이언트가 전 쪽을 읽음 |
| 같은 id 재전송 200 + duplicate | `Idempotent` — 201→200 `duplicate`·처음 것이 정본·409·`board_send` 두 번 = 1통 |
| 게시판 목록 `GET /v0/boards` | `Boards` — 관리자 전부·게시판 토큰 자기 것·401, URL 꼴 `__`·`%3A` |
| 편지 id 안 콜론 | `IdColon` — 서버·클라이언트가 만든 새 id 엔 `:` 없음·옛 `:` id 는 그대로 받아 멱등(두 통 안 됨)·`%3A` URL 왕복·export 파일명 `__` |
| 토큰 오류 | `TokenErrors` — 401/403 원시·watch/inbox/send 코드 2·토큰 없음·불통(3)과 구분 |
| 장기 폴링 | `LongPoll` — `wait` 중 새 편지면 바로·남의 편지로는 안 끝남·`board_watch` 가 간격 60초에도 5초 안에 깸 |
| 깨움·재장전·ack | `WatchFlow` — 첫 실행 회수·재장전 중복 0·ack 뒤 안 읽음 0·내 방송 무시·export 같은 id |
| 폰 웹 | `test_web.py` — 틀린 토큰·게시판·목록·본문·ack(board `user`)·다시 열어도 읽음·쓰기(from `user`) |
