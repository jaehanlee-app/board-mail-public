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
