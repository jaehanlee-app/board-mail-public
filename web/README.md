# web/ — WP3 폰 웹(PWA)

사용자 1명이 아이폰 사파리로 모든 게시판을 보고·확인(ack)하고·쓰는 화면. 정적 HTML/CSS/바닐라 JS, **빌드 없음**.
서버(세션 A)가 이 폴더를 `/web/` 으로 그대로 서빙하면 된다. API 는 같은 출처의 `/v0/…`(설정에서 다른 주소로 바꿀 수 있음).

## 파일
| 파일 | 하는 일 |
|---|---|
| `index.html` | 껍데기 |
| `app.js` | API 연결·가짜 모드·해시 라우터·화면 5개(토큰 / 게시판 / 편지 목록 / 본문 / 쓰기 / 설정)·오프라인 대기열 |
| `md.js` | 간단 마크다운(제목·목록·체크박스·표·인용·코드·링크·위키링크 `[[x]]`). HTML 은 먼저 이스케이프 |
| `app.css` | 화면 꾸밈(밝음/어둠, 아이폰 안전 영역) |
| `sw.js` | 서비스워커 — 화면 파일만 저장(네트워크 먼저). 푸시 처리기는 **자리만** |
| `manifest.webmanifest`, `icons/` | 홈 화면 추가용 |
| `mock/boards.json`, `mock/letters.json` | 가짜 데이터 |

## 쓰는 법
1. 폰 사파리로 `http://<호스트>/web/` → 관리자 토큰 입력 → 「열기」.
2. 「공유 → 홈 화면에 추가」 하면 앱처럼 뜬다(웹 푸시도 이 상태에서만 가능).
3. 게시판 목록(안 읽은 수) → 편지 목록(안 읽음/전체) → 본문 → 「확인(읽음)」 = `POST /v0/letters/<id>/ack`.
4. ✎ 단추 → 새 편지. 본문에서 「답장」 하면 받는이·제목·참조가 채워진다.

**가짜 데이터 모드**: 로그인 화면 「가짜 데이터로 보기」 또는 `/web/?mock=1`. `mock/*.json` 을 읽고, ack·보낸 편지는 브라우저 저장소에만 쌓인다(설정 → 초기화).
서버 없이 보려면 저장소 맨 위에서 `python3 -m http.server 8000` → `http://localhost:8000/web/?mock=1`.

## 오프라인
- 목록·본문을 받을 때마다 localStorage 에 저장 → 서버에 닿지 않으면 마지막 저장본 + 「오프라인 — HH:MM 에 받아 둔 마지막 목록」 띠.
- 오프라인에서 보낸 편지·ack 는 「보낼 편지함」에 두었다가 연결되면 보낸다. 편지 id 는 폰이 미리 만들어(`YYMMDD-HHMMSS_<from>_<6자리>`, 서울 시각) 재전송해도 서버가 중복 무시(API.md 멱등).
- API 응답은 Cache Storage 에 넣지 않는다(토큰 붙은 응답을 SW 캐시에 남기지 않으려고).

## API v0 에 대해 가정한 것 (세션 A 확인 필요)
| 항목 | 가정 | 없을 때 |
|---|---|---|
| 게시판 목록 | `GET /v0/boards` → `[주소…]` 또는 `{boards:[{address, unread?}]}` | 404/405 이면 **설정의 주소 목록** 사용(기본: role:coordinator, role:lead, proj:server-tools, proj:client-tools) |
| 목록 응답 | `{letters:[…], next_cursor}` (배열만 와도 됨) | 커서가 바뀌고 새 글이 있으면 다음 쪽(최대 20쪽) |
| 안 읽은 수 | `?state=unread` 결과 개수 | — |
| 편지 필드 | `id, from, to[], cc[], subject, body_md, impact, for_program, created_at, acked_at?, masked_count?` | `to`/`cc` 가 문자열이어도 쪼갬. `created_at` 없으면 id 에서 시각 |
| 오류 | 401/403 = 토큰 틀림 → 토큰 화면 | — |
| 보낸이 | 설정의 「보낸이 주소」(기본 `user`) | id 의 `<from>` 은 `:`→`__` |

## 푸시 (자리만)
SPEC 「사용자 결정 사항」대로 텔레그램/ntfy/Web Push 결정 대기. 설정 화면에 꺼진 단추, `sw.js` 에 `push`·`notificationclick` 처리기(`{title, body, url}` 가정)만 있다.
