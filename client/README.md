# client/ — WP2 감시·재장전·편지함 (세션 B)

API 계약 `API.md` v1 기준(경로 `/v0/`). Python 3.8+ 표준 라이브러리만. macOS·Windows 공용.

| 파일 | 하는 일 | 현행 대응 |
|---|---|---|
| `board_watch.py <주소>` | 몇 초 간격 unread 폴링 → 새 편지면 요약 찍고 **종료**(세션 깨움) | `inbox_watch.py` |
| `board_inbox.py <주소>` | 열린 편지 목록·본문·수신 확인(ack) | `inbox.py` |
| `board_send.py <편지.md>` | frontmatter 마크다운 → `POST /v0/letters` | 볼트에 파일 쓰기 |
| `board_common.py` | 설정·토큰·HTTP·frontmatter 공통 | — |

## 설정

```
~/.config/board-mail/server            # http://dev1:8787  (또는 $BOARD_URL)
~/.config/board-mail/token             # 이 기기 기본 토큰 (또는 $BOARD_TOKEN)
~/.config/board-mail/tokens/role__coordinator # 주소별 토큰 — 한 기기에 세션 여럿일 때
~/.config/board-mail/state/role__coordinator.json   # 감시 커서·알린 id (자동)
```
우선순위: 명령줄 > 환경변수 > 주소별 파일 > 공통 파일. `$BOARD_MAIL_HOME`으로 폴더를 옮길 수 있다.
토큰 파일은 `chmod 600`. 토큰을 편지 본문에 넣지 않는다.

## 세션 흐름 (깨움 → 처리 → 재장전)

1. 감시를 백그라운드로 건다 (Claude Code `run_in_background`):
   ```bash
   python3 client/board_watch.py role:coordinator --inbox-py ~/vault/_meta/tools/inbox.py
   ```
2. 새 편지가 오면 감시가 요약을 찍고 끝난다 → 세션이 깬다. 출력 예:
   ```
   📬 role:coordinator 앞 새 편지 1통 (게시판)
      🔴 high   role:lead          게시판 자리 승인  [261105-121500_role__lead_123456]
      → 읽기·확인: python3 …/board_inbox.py role:coordinator
   ↻ 처리 뒤 재장전하라 (run_in_background):
       python3 …/board_watch.py role:coordinator --inbox-py …
   ```
3. 읽고 처리한다: `python3 client/board_inbox.py role:coordinator --read` → 다 읽었으면 `--ack <id>`(또는 `--ack-all`).
4. 출력에 적힌 재장전 명령을 다시 백그라운드로 건다.

### 중복 깨움 방지
- 깨우기 **전에** 알린 편지 id와 `next_cursor`를 상태 파일에 원자적으로 저장한다. 재장전해도 같은 편지로 다시 깨지 않는다(ack 전이라도).
- 커서를 잃거나 서버가 `since`를 무시해도 알린 id 목록(최근 1000개)으로 한 번 더 막는다.
- 내가 보낸 편지(방송 포함)로는 깨지 않는다(`--include-own`으로 바꿈).
- 첫 실행(상태 파일 없음)은 서버에 남은 안 읽은 편지로 바로 깬다 — 세션이 꺼진 동안 온 편지 회수. 지금 것을 무시하려면 `--baseline`.
- 깨운 뒤 ack 안 한 편지는 `board_inbox.py`에 계속 열려 있다(놓치지 않음).

### 폴백 (서버 불통)
- 연속 `--fail-limit`(기본 3)번 못 닿으면 현행 `inbox_watch.py` 방식으로 바꾼다: `inbox.py <주소> --direct` 결과를 기준으로 잡고, 없던 볼트 편지가 생기면 `(볼트 폴백 — 서버 불통)`으로 깨운다.
- 폴백 중에도 `--fallback-interval`(기본 60초)마다 서버를 두드리고, 살아나면 게시판 감시로 돌아간다(깨우지 않음).
- inbox.py 위치는 `--inbox-py` 또는 `$BOARD_INBOX_PY`. 없으면 서버 재시도만 한다.
- 401/403(토큰 문제)은 폴백하지 않고 코드 2로 끝낸다 — 설정을 고쳐야 한다.
- `board_send.py`가 불통이면 코드 1 + 같은 id 안내. 볼트 편지로 보내고, 복구 뒤 다시 올려도 id가 같아 중복되지 않는다.

## 보내기

```bash
python3 client/board_send.py 261105_meta-to-infra_x.md          # 올림
python3 client/board_send.py 편지.md --dry-run                   # 보낼 JSON만
```
- frontmatter의 `from·to·cc·impact·for_program·subject`를 쓴다. `subject`가 없으면 본문 첫 `# 제목`.
- `id:`가 없으면 `YYMMDD-HHMMSS_<from>_<6자리>`(Asia/Seoul)를 만들어 **보내기 전에** 파일 frontmatter 끝에 적는다 → 재전송 멱등, 볼트 사본(WP4)과 같은 id. 안 적으려면 `--no-write-id`.
- 서버 응답 `duplicate: true` 또는 409는 「이미 있음」으로 성공 처리.
- 나머지 frontmatter(type·status 등)는 `--with-meta`일 때만 `meta`로 보낸다(v0 밖 필드).

## 종료 코드
| 스크립트 | 0 | 1 | 2 | 3 |
|---|---|---|---|---|
| board_watch | 새 편지(깨움)·`--once` 끝 | — | 토큰 없음·인증 거절 | — |
| board_inbox | 열린 high 없음 | 열린 high 있음 | 설정·거절 | 서버 불통 |
| board_send | 올림·중복 | 서버 불통 | 편지·설정 오류 | — |

## 시험

```bash
python3 -m unittest discover -s client/tests -v
```
`tests/fake_server.py`가 API v0을 메모리로 흉내 낸다(커서=순번, 쪽당 2통으로 쪽 나눔 시험). 깨움·재장전 중복 없음·첫 실행 회수·baseline·내 방송 무시·인증 거절·일시 500·볼트 폴백·서버 복구 복귀·실제 프로세스 종료를 본다.

## 서버와의 계약 (API.md v1 — `tests/contract/` 가 실제 서버로 확인)
- 목록 응답 `{"letters": [...], "next_cursor": "...", "has_more": bool}` — `has_more:false` 면 쪽 넘김을 멈춘다(`items`·맨 배열도 받아 준다).
- `since=<cursor>`는 그 커서 **이후** 편지, 빈 쪽이면 `next_cursor` = `since`.
- 같은 id 재전송은 200 + `duplicate:true` (409 = 같은 id·다른 from, 이것도 「이미 있음」).
- id 의 `<from>` 은 `:`→`__` (`261105-121500_role__coordinator_123456`). 옛 `:` id 는 보낼 때 고쳐 파일에도 적는다.
- 401(토큰 틀림)·403(남의 게시판) = 코드 2, 폴백 안 함. 5xx·접속 실패 = 불통(폴백).
- **장기 폴링**: `board_watch` 는 `wait=25`(`--wait`, 0=끔)로 묻는다. 서버가 붙들고 있다가 새 편지가 오면 바로 답하므로 깨움 지연이 거의 0 이다. 서버가 `wait` 를 무시하면 `--interval` 간격 폴링으로 돌아간다. `--baseline` 의 첫 폴링은 장기 폴링하지 않는다.
- 기본 서버 `http://127.0.0.1:8787`.

## 아직 안 한 것
- 같은 기기 초인종(`확인하라 — <파일명>`) 호환: 볼트 폴백 경로는 inbox.py를 그대로 쓰므로 영향 없음. 게시판 경로 연동은 P1 시험 뒤.
- 지연 계측 기록(깨움 시각 로그)은 세션 D 측정 방식 확정 뒤 붙인다.
