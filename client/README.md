# client/ — WP2 감시·재장전·편지함 (세션 B)

API 계약 `API.md` v1 기준(경로 `/v0/`). Python 3.8+ 표준 라이브러리만. macOS·Windows 공용.
실제 서버(`wp1-server`)로 시험 완료 — 아래 「시험」, 통합 계약 시험 `tests/contract/`.

| 파일 | 하는 일 | 현행 대응 |
|---|---|---|
| `board_watch.py <주소>` | 긴 폴링으로 unread 감시 → 새 편지면 요약 찍고 **종료**(세션 깨움) | `inbox_watch.py` |
| `board_inbox.py <주소>` | 열린 편지 목록(**inbox.py 와 같은 꼴**)·본문·수신 확인(ack) | `inbox.py` |
| `board_send.py <편지.md>` | frontmatter 마크다운 → `POST /v0/letters` (+ 같은 기기 초인종) | 볼트에 파일 쓰기 + 초인종 |
| `board_common.py` | 설정·토큰·HTTP·frontmatter·초인종·지연 공통 | — |
| `load_probe.py` | 감시 N개 폴링 부하 실측(시험 서버 전용) | — |

## 설정

```
~/.config/board-mail/server            # http://dev1:8787  (또는 $BOARD_URL)
~/.config/board-mail/token             # 이 기기 기본 토큰 (또는 $BOARD_TOKEN / $BOARD_MAIL_TOKEN)
~/.config/board-mail/tokens/role__coordinator # 주소별 토큰 — 한 기기에 세션 여럿일 때
~/.config/board-mail/state/role__coordinator.json   # 감시 커서·알린 id (자동) + .lock
~/.config/board-mail/bell/role__coordinator/        # 같은 기기 초인종 (감시가 만든다)
~/.config/board-mail/latency.jsonl           # 지연 계측 (자동)
```
우선순위: 명령줄 > 환경변수 > 주소별 파일 > 공통 파일. `$BOARD_MAIL_HOME`으로 폴더를 옮길 수 있다.
토큰 파일은 `chmod 600`. 토큰을 편지 본문에 넣지 않는다(넣어도 서버가 `bmt_…`를 가린다).

## 세션 흐름 (깨움 → 처리 → 재장전)

1. 감시를 백그라운드로 건다 (Claude Code `run_in_background`):
   ```bash
   python3 client/board_watch.py role:coordinator --inbox-py ~/vault/_meta/tools/inbox.py
   ```
2. 새 편지가 오면 감시가 요약을 찍고 끝난다 → 세션이 깬다. 출력 예(실서버):
   ```
   📬 role:lead 앞 새 편지 1통 (게시판)
         low    role:coordinator                긴폴링 시험  [261105-123714_role__coordinator_890222]  ⏱3ms
   확인하라 — 261105-123714_role__coordinator_890222.md
      → 읽기·확인: python3 …/board_inbox.py role:lead --read
   ↻ 처리 뒤 재장전하라 (run_in_background):
       python3 …/board_watch.py role:lead
   ```
3. 읽고 처리한다: `board_inbox.py <주소> --read` → 다 읽었으면 `--ack <id>`(또는 `--ack-all`).
4. 출력에 적힌 재장전 명령을 다시 백그라운드로 건다.

### 폴링
- 기본 **긴 폴링** `wait=25`(서버 최대 30): 서버가 새 편지가 생길 때까지 붙잡고 있다가 바로 답한다. 실측 지연 중앙값 수 ms.
- `--wait 0 --interval 5`면 짧은 폴링. 서버가 wait 를 무시하고 바로 빈 답을 주면 자동으로 interval 만큼 쉰다.
- 부하 실측은 아래 「80명 부하」.

### 중복 깨움 방지
- 깨우기 **전에** 알린 편지 id와 `next_cursor`를 상태 파일에 원자적으로 저장한다. 재장전해도 같은 편지로 다시 깨지 않는다(ack 전이라도).
- 커서를 잃어도 알린 id 목록(최근 1000개)으로 한 번 더 막는다.
- **같은 주소 감시는 하나만**: OS 파일 잠금(`<상태>.lock`). 둘째는 `이미 돌고 있다 — 재장전하지 마라`를 찍고 코드 3으로 끝난다. 프로세스가 죽으면 OS가 잠금을 푼다.
- 내가 보낸 편지는 나를 to·cc 로 넣었을 때만 깬다(inbox.py 규칙). 방송은 서버가 이미 뺀다.
- 첫 실행(상태 파일 없음)은 서버에 남은 안 읽은 편지로 바로 깬다 — 세션이 꺼진 동안 온 편지 회수. 지금 것을 무시하려면 `--baseline`.
- 깨움 요약은 20통까지 찍고 `… 외 N통`(1000통이 밀려 있어도 출력 폭주 없음).

### 같은 기기 초인종 (`확인하라 — <파일명>`)
- 감시가 뜨면 `bell/<주소__>/` 폴더가 생긴다 = 「이 기기에서 이 주소를 감시 중」.
- `board_send.py`는 받는 주소(방송이면 이 기기 감시 전원, 보낸 이 제외)의 bell 폴더에 `확인하라 — <이름>`을 넣는다.
  - 서버에 올렸으면 이름은 `<id>.md`, 서버 불통이면 **보낸 볼트 파일 이름**(현행 초인종과 같다).
- 감시는 초인종을 0.1초마다 본다. 울리면 서버를 기다려(`--bell-grace` 2초) 같은 편지가 오면 **한 통으로** 깨우고, 서버에 없거나 불통이면 초인종 문구로 깨운다(`(초인종 — 서버 불통)`).
- 깨움 출력에는 편지마다 `확인하라 — <id>.md` 줄이 있다 — 현행 초인종을 아는 세션이 그대로 알아듣는다. `<id>.md`는 서버 export 의 볼트 사본 이름과 같다.
- 감시가 꺼져 있을 때 눌린 초인종은 다음 감시가 뜰 때 바로 깨운다.

### 지연 계측
- 깨울 때 편지마다 `(감시 종료 시각 − 서버 created_at)` ms를 `latency.jsonl`에 한 줄씩 남기고 요약에 `⏱Nms`로 찍는다.
  ```json
  {"id": "…", "addr": "role:lead", "from": "role:coordinator", "source": "게시판", "created_at": "…", "woke_at": "…", "latency_ms": 3, "mode": "wait=25"}
  ```
- 기기 간에는 두 기기 시계 차이가 섞인다. 서버 시계만으로 재는 공식 지연은 ack 응답(`acked_at − created_at`).
- `--latency-log <경로>`로 위치 변경, `-`면 끔.

### 폴백 (서버 불통)
- 연속 `--fail-limit`(기본 3)번 못 닿으면 현행 `inbox_watch.py` 방식: `inbox.py <주소> --direct` 결과를 기준으로 잡고, 없던 볼트 편지가 생기면 `(볼트 폴백 — 서버 불통)`으로 깨운다.
- 폴백 중에도 `--fallback-interval`(기본 60초)마다 서버를 두드리고, 살아나면 게시판 감시로 돌아간다(깨우지 않음). 초인종은 폴백 중에도 즉시.
- inbox.py 위치는 `--inbox-py` 또는 `$BOARD_INBOX_PY`. 없으면 서버 재시도만 한다.
- 401/403(토큰 문제)은 폴백하지 않고 코드 2로 끝낸다 — 설정을 고쳐야 한다.

## 편지함 — inbox.py 와 같은 꼴

```
📬 role:coordinator 앞 열린 핸드오프 3통  ·  🔴 3일 넘은 high 1통
 🔴    4일  high   [to              ] 261101-090000_role__a_000001.md
 🟠    0일  high   [방송+중지         ] 261105-092000_role__e_000005.md
       1일  low    [to+program      ] 261104-090000_role__b_000002.md

🔴 **위 1통을 먼저 처리하라** — 지금 하는 일보다 먼저다.
```
- 같은 편지를 볼트(현행 `reference/inbox.py`)와 게시판에 두면 기본·`--direct` 출력이 **바이트까지 같다**(시험 `InboxFormatTest`). 종료 코드도 같다(1 = `--days` 넘은 high).
- 파일명 자리는 `<id>.md` → `inbox_watch.py`의 파일명 규칙(`\S+\.md$`)에도 그대로 걸린다.
- 맞춘 규칙: 갈래 이름(to·cc·방송·program·assignee·중지), 나이는 frontmatter `created`(없으면 서버 `created_at`), 볼트에서 옮긴 편지(`meta.status` 있음)는 `status: open`만, 정렬(묵은 high 먼저, 오래된 순), 내가 보낸 편지 숨김.
- 남은 차이(서버 몫): ① inbox.py 는 `for_program`·`assignee`만으로 온 편지도 잡지만 서버 목록은 to·cc·방송만 준다 — 게시판에 그런 편지는 안 뜬다. ② 「👁 확인한 편지 N통은 뺐다」 줄은 `--direct`에서만(ack 한 편지는 서버가 안 준다).
- `-l`: 줄마다 `↳ 보낸 이 · 제목`. `--read`: 본문까지. `--json`: 기계용.

## 보내기

```bash
python3 client/board_send.py 261105_meta-to-infra_x.md          # 올림
python3 client/board_send.py 편지.md --dry-run                   # 보낼 JSON만
```
- frontmatter의 `from·to·cc·impact·for_program·subject`(없으면 본문 첫 `# 제목`), 나머지 키는 `meta`로 보낸다 → 서버 export 가 **볼트 원문 + `id:` 한 줄**과 바이트까지 같다(실서버 시험). `--no-meta`로 끔.
- `id:`가 없으면 `YYMMDD-HHMMSS_<from>_<6자리>`(Asia/Seoul, from 은 `role__coordinator` 꼴 — id 에 `:` 금지)를 만들어 **보내기 전에** 파일 frontmatter 끝에 적는다 → 재전송 멱등, WP4 볼트 사본과 같은 id. `--no-write-id`로 끔.
- 같은 id 재전송은 `200 duplicate` → 「중복 무시」 성공. **409는 다른 from 이 같은 id 를 쓴 충돌 → 오류.**
- 서버 불통이면 코드 1 + 같은 id 안내 + 같은 기기 초인종. 볼트 편지로 보내고, 복구 뒤 다시 올려도 id가 같아 중복되지 않는다.

## 종료 코드
| 스크립트 | 0 | 1 | 2 | 3 |
|---|---|---|---|---|
| board_watch | 새 편지(깨움)·`--once` 끝 | — | 토큰 없음·인증 거절 | 같은 주소 감시가 이미 있음 |
| board_inbox | 묵은 high 없음 | `--days` 넘은 high 있음 | 설정·거절 | 서버 불통 |
| board_send | 올림·중복 | 서버 불통 | 편지·설정 오류·409 | — |

## 시험

```bash
python3 -m unittest discover -s client/tests -v
```
- `test_client.py`·`test_edges.py`: 가짜 서버(`tests/fake_server.py`, 실제 서버 응답 모양). 깨움·재장전 중복 없음·첫 실행 회수·baseline·인증 거절·일시 500·볼트 폴백·서버 복구 복귀·**서버 재시작·토큰 폐기·느린 응답·1000통·동시 감시 2개·잠금·초인종·지연 기록·inbox.py 바이트 대조**.
- `test_real_server.py`: 실제 서버(`server/app.py`)를 띄워 돌린다. 서버 코드가 없으면 건너뛴다.
  ```bash
  git worktree add ../wp1 origin/wp1-server
  BOARD_WP1_DIR=../wp1 python3 -m unittest discover -s client/tests -v
  ```
  볼트 편지 왕복 바이트 일치·긴 폴링 깨움(<1s)·SIGKILL 재시작 복구·1000통 쪽 넘김·403/409·내 방송 제외·동시 감시.

## 서버와의 계약 (API.md v1 — `tests/contract/` 가 실제 서버로 확인)
- 목록 응답 `{"letters": [...], "next_cursor": "...", "has_more": bool}` — `has_more:false` 면 쪽 넘김을 멈춘다(`items`·맨 배열도 받아 준다).
- `since=<cursor>`는 그 커서 **이후** 편지, 빈 쪽이면 `next_cursor` = `since`.
- 같은 id 재전송은 200 + `duplicate:true` (409 = 같은 id·다른 from → **충돌 오류**, 코드 2).
- id 의 `<from>` 은 `:`→`__` (`261105-121500_role__coordinator_123456`). 옛 `:` id 는 **그대로** 보낸다(바꿔 올리면 두 통이 된다 — 서버가 `:` id 를 받는다).
- 401(토큰 틀림)·403(남의 게시판) = 코드 2, 폴백 안 함. 5xx·접속 실패 = 불통(폴백).
- **장기 폴링**: `board_watch` 는 `wait=25`(`--wait`, 0=끔)로 묻는다. 서버가 붙들고 있다가 새 편지가 오면 바로 답하므로 깨움 지연이 거의 0 이다. 서버가 `wait` 를 무시하면 `--interval` 간격 폴링으로 돌아간다. `--baseline` 의 첫 폴링은 장기 폴링하지 않는다.
- 기본 서버 `http://127.0.0.1:8787`.

## 80명 부하 (실측, `load_probe.py`, 4코어 Linux · 실서버 · 80개 감시 · 60초 · 편지 0.5통/초)

| 방식 | 요청/초 | 서버 CPU | 지연 중앙값 | 지연 최대 |
|---|---|---|---|---|
| 짧은 폴링 5초 | 16.0 | 3.6% | 2,556ms | 5,003ms |
| 긴 폴링 wait=25 | 2.97 | 4.3% | 18ms | 31ms |

계산: 짧은 폴링은 80 ÷ 5초 = **16회/초 = 하루 138만 회**, 편지가 없어도 같다. 긴 폴링은 편지가 없으면 80 ÷ 25초 = **3.2회/초**(+ 편지 한 통마다 받은 게시판만 한 번 더 — 실측 2.97회/초, 오류 0). 긴 폴링의 CPU 가 조금 높은 까닭은 서버의 대기 루프가 감시마다 1초에 한 번 `max_seq()`를 DB 에 묻기 때문(80개 = 초당 80번) — 세션 A에 개선 제안. 서버는 긴 폴링 하나당 스레드 하나를 붙잡는다(80개 = 스레드 80개, `ThreadingHTTPServer`로 충분).

## 아직 안 한 것
- `for_program`·`assignee`만으로 온 편지의 게시판 노출(서버 갈래 확장 필요 — PR 댓글로 세션 A에 제안).
