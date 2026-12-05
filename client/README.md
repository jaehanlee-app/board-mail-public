# client/ — WP2 감시·재장전·편지함 (세션 B)

API 계약 `API.md` v0(+ 세션 A 상세) 기준. Python 3.8+ 표준 라이브러리만 — **설치할 것 없음**. macOS·Linux·Windows(WSL) 공용.
실제 서버(`wp1-server`, PR #3)로 시험 완료 — 아래 「시험」. **Claude Code 세션용 사용법은 [`CLAUDE_CODE.md`](CLAUDE_CODE.md).**

| 파일 | 하는 일 | 현행 대응 |
|---|---|---|
| `board_watch.py <주소>` | 긴 폴링으로 unread 감시 → 새 편지면 요약 찍고 **종료**(세션 깨움) | `inbox_watch.py` |
| `board_inbox.py <주소>` | 열린 편지 목록(**inbox.py 와 같은 꼴**)·본문·수신 확인(ack) | `inbox.py` |
| `board_send.py <편지.md>` | frontmatter 마크다운 → `POST /v0/letters` (+ 같은 기기 초인종) | 볼트에 파일 쓰기 + 초인종 |
| `board_common.py` | 설정·토큰·HTTP·frontmatter·초인종·지연 공통 | — |
| `board_reply.py <주소> <원 id> -m …` | 답장 단축 — 원 편지 from/to 뒤집기, `--all`·`--ack`·`--done` | 손으로 답장 쓰기 |
| `board_status.py <주소> <id…> [--to 상태]` | 편지 상태 바꾸기(기본 done) — API v1 | frontmatter `status:` 고치기 |
| `sim80.py` | 80명 동시 감시 시뮬레이션(실제 감시 프로세스 80개) — 누락·중복·지연·부하 | — |
| `board_watch_loop.sh <주소>` | 깨움마다 자동 재장전(Monitor·터미널·알림 훅용) | — |
| `board_bell.py <주소> <파일>` | 같은 기기 초인종 `확인하라 — <파일명>` 누르기 | 같은 기기 초인종 |
| `latency_report.py` | 지연 기록(latency.jsonl) 요약표 | — |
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

### 감시 끊김 탐지기 — `watch_guard.py` (LLM 아님, launchd)
- 10분마다 서버의 `GET /v0/admin/waiting`(주소별 대기 요청 수·마지막 대기 시각, 관리자 전용)을 읽어 명단 CSV와 대조한다. **한 번이라도 대기가 보인 주소가 1시간 넘게 연속으로 안 보이면** 그 주소 앞으로 「board_watch 재장전하라」 편지(impact high)를 **1회** 보낸다. 대기가 돌아오면 초기화.
- 같은 기기 주소가 **전부** 사라진 경우(기기 잠듦)는 주소별 편지 없이, 3시간 넘게 끊겼을 때 `role:lead` 에 요약 1통만. 한 번도 못 본 주소(안 켠 세션·서버 재시작 직후)는 건드리지 않는다.
- **기기째 끊김 보완(261204)**: 기기에 살아 있는 주소가 있는데 24시간(`--stale-after`) 넘게 끊긴 주소는 요약에서 빠져 주소별 편지를 받는다. 기기 요약은 24시간(`--device-repeat`)마다 `-r1`, `-r2` id 로 다시 간다.
- **죽은 주소엔 편지가 안 닿는다(261204)**: `--teams <볼트>/_meta/teams/README.md`(또는 `$BOARD_TEAMS`)를 주면 끊긴 주소 편지를 **그 주소의 팀장**(팀 표 + 팀 한 장 「명단」 절)과 **같은 기기 `role:r33@<기기>`**(명단에 있으면)에게도 cc 한다. 24시간(`--escalate-after`) 넘게 못 살리면 `role:coordinator` 로 **한 번** 올린다. 끊긴 주소가 팀장 자신이면 바로 `role:coordinator`(본인 cc). 팀 파일을 못 읽으면 경고만 하고 cc 없이 진행한다.
- **팀 게시판 소속(`via=team`, 261204)**: 명단 CSV 에 `via` 열을 두고 팀 게시판 소속 주소에 `team` 을 적으면 기기 안에서 한 묶음으로 본다. 묶음 안에 본 서버에서 살아 있는 주소가 하나라도 있으면(중계기 존재 미러가 도는 것) 개별 끊김은 팀 guard 판정을 따라 **침묵**하고, **하나도 없으면** 「중계기 다운?」 요약 1통만 lead 에게(하루마다 재전송). 묶음은 기기·주소별 끊김 판정에서 빠진다.
- 상태 `~/.config/board-mail/state/watch_guard.json`. 서버 불통이면 상태를 안 바꾸고 코드 1, 서버에 끝점이 없으면 코드 2(아무것도 안 보냄). 먼저 `--report`(표만)·`--dry-run`(무엇을 보낼지만)으로 본다.
- 설치: `deploy/macos/com.board-mail.watchguard.plist.example` — 경로를 고쳐 `~/Library/LaunchAgents/` 에 복사 후 `launchctl bootstrap gui/$(id -u) …`. 관리자 토큰은 `~/.config/board-mail/admin_token`(값은 출력 안 함), 명단은 `--roster`/`$BOARD_ROSTER`.

### 깨우기 필터·상시 감시 (261111)
- `--wake direct`(기본): `to` 가 내 주소이거나 impact high 일 때만 깨운다. cc·방송·low 는 상태 파일 `held` 에 쌓아 두었다가 다음 깨움 목록에 `📥 함께 쌓인 알림` 으로 보인다(서버 안 읽음 그대로). `--wake all` 이면 전부 깨움.
- `--stream`: 깨워도 끝나지 않고 편지마다 한 블록 출력 — Claude Code Monitor 용(재장전 없음, Monitor 최대 30분 만료 때만 다시 걸기). `--once`·`--check` 와는 못 쓴다.

### 여러 주소 감시
- `board_watch.py role:coordinator proj:x` (또는 `--multi role:coordinator,proj:x`): 주소마다 스레드로 한 프로세스에서 본다. **먼저 깨운 주소 하나로** 끝나고, 늦게 온 주소의 편지는 저장하지 않으므로 재장전하면 바로 깨운다(잃지 않음). 재장전 안내에 모든 주소가 들어간다.
- 토큰은 주소마다 `tokens/<주소__>` 파일(공통 `$BOARD_TOKEN` 은 경고). 다른 감시가 잡은 주소는 빼고 보고, 모두 잡혀 있으면 코드 3. 한 주소라도 인증 거절이면 코드 2로 전부 멈춘다.

### 폴링
- 기본 **긴 폴링** `wait=25`(서버 최대 30): 서버가 새 편지가 생길 때까지 붙잡고 있다가 바로 답한다. 실측 지연 중앙값 수십 ms.
- **서버가 긴 폴링을 못 하면 짧은 폴링으로 자동 폴백**: wait 를 무시하고 바로 빈 답을 주면 `--interval`(5초)만큼 쉬고, wait 를 400 으로 거절하면 그 감시 동안 짧은 폴링으로 바꾼다(재장전 안내에는 안 남긴다 — 서버가 고쳐지면 다시 긴 폴링).
- `--wait 0 --interval 5`면 처음부터 짧은 폴링.
- 부하 실측은 아래 「80명 부하」.

### 중복 깨움 방지
- 깨우기 **전에** 알린 편지 id와 `next_cursor`를 상태 파일에 원자적으로 저장한다. 재장전해도 같은 편지로 다시 깨지 않는다(ack 전이라도).
- 커서를 잃어도 알린 id 목록(최근 1000개)으로 한 번 더 막는다. 상태 파일을 통째로 잃으면 **안 읽은 편지로만** 한 번 깬다(ack 한 것은 안 깸). 상태 파일이 깨졌으면 처음 실행처럼 동작한다.
- **서버 복원 감지**: 시작할 때와 불통에서 돌아올 때 `/health` 의 cursor 가 내 커서보다 작으면(백업 복원) 커서를 버리고 처음부터 본다 — 안 그러면 새 편지를 영영 못 본다. 중복은 id 목록이 막는다.
- **깨움 유실 방지**: 저장할 때 `pending`에 적고 → 출력 → 비운다. 출력 도중 죽으면 다음 감시가 `(지난 깨움 다시)`로 그 편지를 다시 알린다.
- **같은 주소 감시는 하나만**: OS 파일 잠금(`state/<주소__>.json.lock`, `--state` 를 달리해도 주소 기준). 둘째는 `이미 돌고 있다 — 재장전하지 마라`를 찍고 코드 3으로 끝난다. 프로세스가 죽으면 OS가 잠금을 푼다.
- 내가 보낸 편지는 나를 to·cc 로 넣었을 때만 깬다(inbox.py 규칙). 방송은 서버가 이미 뺀다.
- 첫 실행(상태 파일 없음)은 서버에 남은 안 읽은 편지로 바로 깬다 — 세션이 꺼진 동안 온 편지 회수. 지금 것을 무시하려면 `--baseline`.
- 깨움 요약은 20통까지 찍고 `… 외 N통`(1000통이 밀려 있어도 출력 폭주 없음).

### 같은 기기 초인종 (`확인하라 — <파일명>`)
- 감시가 뜨면 `bell/<주소__>/` 폴더가 생긴다 = 「이 기기에서 이 주소를 감시 중」.
- `board_send.py`는 받는 주소(방송이면 이 기기 감시 전원, 보낸 이 제외)의 bell 폴더에 `확인하라 — <이름>`을 넣는다.
  - 서버에 올렸으면 이름은 `<id>.md`, 서버 불통이면 **보낸 볼트 파일 이름**(현행 초인종과 같다).
- 볼트에 손으로 쓴 편지는 `board_bell.py <주소> <파일명>`으로 누른다(`all`이면 이 기기 감시 전원).
- 초인종 파일은 읽기만 하고 **깨움을 저장한 뒤** 지운다(그 사이 죽어도 안 잃음). 이미 알린 편지의 초인종은 깨우지 않고 지우고, 하루 넘은 것은 버린다.
- 감시는 초인종을 0.1초마다 본다. 울리면 서버를 기다려(`--bell-grace` 2초) 같은 편지가 오면 **한 통으로** 깨우고, 서버에 없거나 불통이면 초인종 문구로 깨운다(`(초인종 — 서버 불통)`).
- 깨움 출력에는 편지마다 `확인하라 — <id>.md` 줄이 있다 — 현행 초인종을 아는 세션이 그대로 알아듣는다. `<id>.md`는 서버 export 의 볼트 사본 이름과 같다.
- 감시가 꺼져 있을 때 눌린 초인종은 다음 감시가 뜰 때 바로 깨운다.

### 지연 계측
- 깨울 때 편지마다 `(감시 종료 시각 − 서버 created_at)` ms를 `latency.jsonl`에 한 줄씩 남기고 요약에 `⏱Nms`로 찍는다.
  ```json
  {"id": "…", "addr": "role:lead", "from": "role:coordinator", "source": "게시판", "created_at": "…", "woke_at": "…", "latency_ms": 3, "mode": "wait=25"}
  ```
- 기기 간에는 두 기기 시계 차이가 섞인다. 서버 시계만으로 재는 공식 지연은 ack 응답(`acked_at − created_at`).
- `--latency-log <경로>`로 위치 변경, `-`면 끔. 초인종·볼트 폴백 깨움도 한 줄 남는다(`latency_ms: null`).
- 요약: `python3 client/latency_report.py [파일 …] [--by source|addr|mode|day|hour|from] [--since 2026-11-05] [--limit-ms 5000] [--json]`
  ```
  | source | 통 | 중앙값 ms | p90 | p95 | 최대 | 최소 |
  |---|---:|---:|---:|---:|---:|---:|
  | 게시판 | 5 | 30 | 1,000 | 1,000 | 1,000 | 10 |
  | 초인종 | 1 | — | — | — | — | — |
  ```
  `--limit-ms`를 넘은 편지가 있으면 종료 코드 1(합격 판정용). 여러 기기 파일을 모아 줄 수 있다.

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
- 거르기: `--from <주소>`(여러 번) · `--status done`(쉼표로 여럿, `any`=전부. 기본은 open 만 — 서버 v1 `status` 필드를 먼저, 없으면 frontmatter) · `--since 2026-11-05|261105|3d|12h` · `--all`(ack 한 것까지).
- 상태: `--done <id…>` / `--set-status wip <id…>` (= `board_status.py`). 서버가 export 의 `status:` 줄도 바꾸므로 볼트 사본·inbox.py 에서도 닫힌다.
- `--ack-all` 은 `POST /v0/boards/<주소>/ack {"ids":[…]}` 한 요청(옛 서버면 한 통씩).

## 답장

```bash
python3 client/board_reply.py role:lead <원 id> -m "받았다. 내일까지." --ack --done
```
- to = 원 편지의 보낸 이(내가 보낸 편지에 덧붙이면 원 수신자), `--all` 이면 나머지 수신자를 cc. for_program·impact 이어받기.
- frontmatter `role: reply` · `in_reply_to: <원 id>`, 본문 첫머리 `회신 대상: [[<원 볼트 이름>]]`(현행 관례). 제목 `team-infra → meta: 회신 — <원 제목>`(회신의 회신도 겹치지 않음).
- 만든 편지는 `<설정폴더>/outbox/<id>.md` 에 남는다(`--out-dir` 로 볼트 handoffs 를 줘도 됨). 보내기는 board_send 와 같다(초인종·폴백·멱등).

## 보내기

```bash
python3 client/board_send.py 261105_meta-to-infra_x.md          # 올림
python3 client/board_send.py 편지.md --dry-run                   # 보낼 JSON만
```
- frontmatter의 `from·to·cc·impact·for_program·subject`(없으면 본문 첫 `# 제목`), 나머지 키는 `meta`로, 원문 모양(frontmatter 원문·빈 줄·끝 줄바꿈·CRLF)은 `meta._fm`으로 보낸다 → 서버 export 가 **볼트 원문 + `id:` 한 줄**과 바이트까지 같다 — 키 순서·주석·`cc: []`·CRLF 가 어떻든(실서버 시험). `--no-meta`로 끔.
- `id:`가 없으면 `YYMMDD-HHMMSS_<from>_<6자리>`(Asia/Seoul, from 은 `role__coordinator` 꼴)를 만들어 **보내기 전에** 파일 frontmatter 끝에 적는다 → 재전송 멱등, WP4 볼트 사본과 같은 id. `--no-write-id`로 끔.
- 같은 id 재전송은 `200 duplicate` → 「중복 무시」 성공. **409는 오류 — 원인이 하나가 아니다**: `id_conflict`(다른 from 이 같은 id)·`reply_target_mismatch`(in_reply_to 가 남끼리 편지인데 받는 쪽에 원 발신자가 없음) 등. `board_send` 는 서버가 준 error 코드·message 를 그대로 보이고 코드별 안내를 붙인다(id 를 바꿔도 소용없는 경우를 구분).
- 서버 불통이면 코드 1 + 같은 id 안내 + 같은 기기 초인종. 볼트 편지로 보내고, 복구 뒤 다시 올려도 id가 같아 중복되지 않는다.

## 종료 코드
| 스크립트 | 0 | 1 | 2 | 3 |
|---|---|---|---|---|
| board_watch | 새 편지(깨움)·`--once` 끝 | — | 토큰 없음·인증 거절 | 같은 주소 감시가 이미 있음 |
| board_inbox | 묵은 high 없음 | `--days` 넘은 high 있음 | 설정·거절 | 서버 불통 |
| board_send | 올림·중복 | 서버 불통 | 편지·설정 오류·409 | — |
| board_bell | 누름 | 그 주소 감시 없음 | 사용법 | — |
| latency_report | 정상 | `--limit-ms` 넘음 | 기록 없음 | — |
| board_watch_loop.sh | `BOARD_LOOP_MAX` 채움 | — | board_watch 가 2 | board_watch 가 3 |

## 시험

```bash
python3 -m unittest discover -s client/tests -t . -v
```
```bash
git worktree add ../wp1 origin/wp1-server
BOARD_WP1_DIR=../wp1 python3 -m unittest discover -s client/tests -t . -v
```

| 파일 | 수 | 무엇 |
|---|---:|---|
| `test_client.py` | 28 | 공통·보내기·편지함·감시 기본, 폴백, 실제 프로세스 종료 |
| `test_edges.py` | 24 | 서버 재시작·토큰 폐기·ASCII 아닌 토큰·느린 응답·**1000통**·**동시 감시 2개**·잠금·초인종·지연 기록·**inbox.py 바이트 대조** |
| `test_review.py` | 20 | 검토 라운드 1·2 결함 회귀 |
| `test_round3.py` | 9 | 검토 라운드 3·다른 세션 지적 회귀(KD-1·프록시·409 cursor_ahead·초인종 열쇠·.alive·413) |
| `test_features.py` | 20 | inbox 필터·상태·일괄 확인, board_reply, board_status, 여러 주소 감시 |
| `test_tools.py` | 16 | latency_report·loop 래퍼·board_bell·플랫폼(3.8 문법·표준 라이브러리만·비 UTF-8 콘솔) |
| `live/test_live.py` | 18 | **실제 서버**: 왕복 바이트 일치(이상한 모양 포함)·긴 폴링·health.waiting·SIGKILL 재시작·DB 복원 커서 역행·1000통·403/409·내 방송 제외·동시 감시·초인종·inbox.py 대조·**상태·일괄 확인·답장·여러 주소** |
| **합계** | **135** | Python 3.8.20 · 3.13 에서 전부 통과(Linux, 실서버 `wp1-server 671be63` 포함) |

다른 세션 시험으로도 확인: 통합 브랜치 `tests/contract` 27개(이 `client/` 를 덮어써서) 통과, E2E `integ_e2e.py --only fallback,device --strict-known` 🟢.

### 자체 검토 라운드 (재시작·중복 깨움·커서 유실)

| # | 결함 | 고침 | 시험 |
|---|---|---|---|
| R1-1 | 서버를 백업에서 복원하면 서버 seq < 내 커서 → `since` 로 새 편지를 영영 못 봄 | 시작·불통 복구 때 `/health` cursor 대조, 뒤면 커서 버림 | `test_cursor_*`, live `test_backup_restore_cursor_regression` |
| R1-2 | 상태 저장 뒤 출력 전에 죽으면 「알린 셈」인데 세션은 못 깸 → 유실 | `pending` → 출력 → 비움, 다음 감시가 다시 알림 | `test_pending_*` |
| R1-3 | 초인종을 읽자마자 지움 → 그 사이 죽으면 유실 | peek 후 깨움 저장 뒤 삭제 | `test_bell_file_kept_until_wake_saved` |
| R1-4 | 감시 없는 주소에 쌓인 낡은 초인종이 한참 뒤 헛깨움 | 하루 넘은 초인종 버림, 알린 편지 초인종은 깨우지 않고 삭제 | `test_stale_bell_dropped` 외 |
| R1-6 | id 의 `:` ↔ 파일명 `__` 불일치로 같은 편지를 두 통으로 셈 | `key()`로 맞춤, 깨움 줄 이름은 서버 filename 규칙 | `test_colon_id_bell_and_board_wake_once` |
| R1-7 | `--state` 를 달리하면 같은 주소 감시 둘 → 이중 깨움 | 잠금을 주소 기준으로 | `test_lock_is_per_address_not_per_state_file` |
| R1-8 | wait 를 400 으로 거절하는 서버면 400 무한 반복 | 짧은 폴링으로 내려감 | `test_server_rejecting_wait_*` |
| R1-9 | iCloud 경로(`Mobile Documents`) 빈칸 → 재장전 명령이 깨짐 | 경로 따옴표 | `test_rearm_hint_quotes_paths_with_spaces` |
| R2-* | 깨움→재장전 반복·상태 파일 삭제/깨짐·쪽 넘김 중 도착·나에게 쓴 편지·저장→출력 순서·실패 후 재전송·초인종 지연 기록 | (결함 없음 확인 또는 소소한 보정) | `Round2Test` 8개 |
| R3-1 | (E2E KD-1) 볼트 폴백으로 깬 손편지가 복구 뒤 같은 id 로 올라오면 또 깸 | 폴백 깨움 때 frontmatter `id:` 도 알린 셈(`--vault-box`) | `test_kd1_*`, E2E C4 `--strict-known` |
| R3-2 | (E2E) 기기에 `HTTP(S)_PROXY` 가 있으면 내부망 요청이 프록시로 | 기본 직접 연결, `BOARD_USE_PROXY=1` 로 끔 | `test_proxy_env_is_bypassed` |
| R3-3 | (통합 F 서버) 커서 앞섬 409 `cursor_ahead` 를 「서버 거절」로 무한 반복 | 커서 버리고 처음부터 | `test_cursor_ahead_409_resets` |
| R3-4 | (통합 F) 서버 불통 초인종(볼트 이름)으로 깬 뒤 같은 id 가 게시판으로 오면 또 깸 | `.ring` 열쇠(id)도 알린 셈 | `test_server_down_bell_key_marked` |
| R3-5 | (통합 F) 떠난 주소 bell 폴더에 초인종이 쌓임 | `.alive` — 24시간 안 돈 폴더는 안 누름 | `test_stale_bell_folder_not_rung` |
| R3-6 | 상태 API 로 done 이 된 볼트 편지(meta.status=open)를 열린 것으로 셈 | 서버 `status` 필드 우선 | `test_status_from_server_field_wins_over_meta` |
| R3-7 | `--multi --once` 에서 먼저 끝난 주소가 나머지 주소 확인을 끊음 | 한 번 보기는 모든 주소를 끝까지 | `test_multi_comma_and_flag` |
| R3-8 | 1MB 넘는 본문이 「서버 거절」로만 보임 | 413 이면 상한 안내 | `test_send_413_message` |
| P-1 | Python 3.8~3.10 `fromisoformat` 이 소수 초 1·2자리를 못 읽어 지연이 틀림 | 6자리로 맞춤 | `test_latency_ms_parsing` (3.8 실행에서 발견) |
| P-2 | Windows: 잠긴 lock 파일 읽기 실패, `os.replace` PermissionError, live 시험의 `signal.SIGKILL` | 예외 처리·재시도·`Popen.kill()` | 정적 점검 |

## 플랫폼 — 설치 없이 도는가

| 항목 | macOS (dev1·dev2·dev3) | Linux | Windows (기본) | WSL |
|---|---|---|---|---|
| 파이썬 | `/usr/bin/python3` 3.9(Xcode CLT) — 3.8+ 이면 됨 | 배포판 python3 | **python.org 3.8+ 필요**(`python`/`py`). Store 별칭 `python3` 은 설치 화면만 띄움 | 배포판 python3 |
| 추가 설치 | 없음 | 없음 | 없음(파이썬 외) | 없음 |
| 실행 확인 | 정적 점검(같은 코드 경로 = Linux POSIX) | **실행: 3.8·3.11·3.13 시험 101개 통과** | 정적 점검 | Linux 와 같은 경로(실행 확인 = Linux) |
| 잠금 | `fcntl.flock` | `fcntl.flock` | `msvcrt.locking` | `fcntl.flock`(Linux 파일시스템). `/mnt/c` 위는 **미확인** |
| 원자적 저장 | `os.replace` | `os.replace` | `os.replace` + PermissionError 재시도 | 같음 |
| 출력 인코딩 | UTF-8 | UTF-8(C 로캘이면 UTF-8 로 바꿈 — 시험함) | 콘솔·파이프가 cp949 여도 UTF-8 로 바꿈 | UTF-8 |
| 설정 폴더 | `~/.config/board-mail` | 같음(`$XDG_CONFIG_HOME` 존중) | `%USERPROFILE%\.config\board-mail` | **WSL 홈**(Windows 쪽과 따로) |
| 재장전 안내 | `python3 '경로'` (shlex 따옴표) | 같음 | `python "경로"` | 같음(Linux) |
| `board_watch_loop.sh` | `sh` | `sh` | Git Bash 에서. 기본 셸이면 board_watch.py 직접 | `sh` |
| 볼트 폴백(inbox.py) | iCloud 볼트 경로에 빈칸 → `--inbox-py '…'` | 해당 시 | 볼트 경로 | `/mnt/c/...` 볼트면 iCloud 동기화는 Windows 쪽 |
| 서버 연결 | Tailscale | Tailscale | Tailscale | WSL2 NAT 뒤 — Windows 의 Tailscale 경유는 **미확인**, 안 되면 WSL 안에 Tailscale |

정리: 코드는 표준 라이브러리만 쓰고 OS 별 차이는 잠금(`fcntl`/`msvcrt`)·경로 따옴표·출력 인코딩 세 곳뿐이다. **Linux 는 실행으로, macOS·Windows 는 코드 점검으로 확인**했다 — WP6 설치 때 각 기기에서 `python3 -m unittest discover -s client/tests -t .` 한 번이면 확인된다(서버 없이 87개, 실서버 14개는 `BOARD_WP1_DIR`).
Windows 와 WSL 을 섞어 쓰면(감시는 WSL, 보내기는 Windows) 설정 폴더가 갈려 초인종이 안 닿는다 — 같은 쪽에서 쓰거나 `BOARD_MAIL_HOME` 을 한 곳으로.

## 80명 부하 (실측, `load_probe.py`, 4코어 Linux · 실서버 · 80개 감시 · 60초 · 편지 0.5통/초)

| 방식 | 요청/초 | 서버 CPU | 지연 중앙값 | p95 | 최대 |
|---|---|---|---|---|---|
| 짧은 폴링 5초 | 16.0 | 3.4% | 2,546ms | 4,893ms | 5,004ms |
| **긴 폴링 wait=25 (기본)** | **2.97** | **1.3%** | **8ms** | **13ms** | **22ms** |
| (참고) 긴 폴링, 서버 개선 전 `795823d` | 2.97 | 4.3% | 18ms | 25ms | 31ms |

계산: 짧은 폴링은 80 ÷ 5초 = **16회/초 = 하루 138만 회**, 편지가 없어도 같다. 긴 폴링은 편지가 없으면 80 ÷ 25초 = **3.2회/초**(+ 편지 한 통마다 받은 게시판만 한 번 더). 세션 A가 대기 중 DB 를 읽지 않게 고친 뒤(`c108894`) 긴 폴링이 요청·CPU·지연 모두 짧은 폴링보다 낫다. 서버는 긴 폴링 하나당 스레드 하나(80개 = 스레드 80개)를 붙잡는다 — `ThreadingHTTPServer`로 충분, 오류 0.

## 80명 동시 감시 시뮬레이션 (`sim80.py`)

실제 `board_watch` 프로세스 80개가 「깨움 → ack → 처리 0.2~2초 → 재장전」을 되풀이하는 동안 60초에 120통(방송 5% 포함, 받아야 할 576건)을 보냈다. 자세한 표는 [`SIM80.md`](SIM80.md).

| 시나리오 | 누락 | 중복 | 지연 중앙값 / p95 | 서버 CPU |
|---|---:|---:|---|---:|
| 긴 폴링(기본) | **0** | **0** | 240ms / 2.3s | 8.8% |
| 긴 폴링 + 서버 SIGKILL·재시작 | **0** | **0** | 229ms / 2.2s | 9.2% |
| 짧은 폴링 5초 | **0** | **0** | 2.1s / 4.4s | 7.3% |

(p95 는 세션 「처리 시간」 동안 온 편지가 재장전을 기다린 몫이다.)

## 상주 러너 — 편지마다 코덱스 1회 (`codex_runner.py`)

앱이 없는 기기(맥미니 등)에서 **주소 하나**를 상시 지키는 직원. `board_watch` 같은 긴 폴링으로 기다리다 편지가 오면 **`fanout.py` codex 칸을 1회** 부르고,
그 실행이 편지를 읽고 처리·회신·ack 한 뒤 다시 기다린다(🔴 `codex exec` 직접 호출 금지 — 비용 대장).

```bash
python3 client/codex_runner.py proj:p25@dev1 --project-dir ~/work/kbo-samsung-ai            # 상주
python3 client/codex_runner.py <주소> --project-dir <폴더> --once                                     # 지금 있는 것만 치우고 끝
python3 client/codex_runner.py <주소> --project-dir <폴더> --dry-run                                  # 프롬프트만 찍는다(모델 0)
```
- **to 에 내 주소가 있는 편지만** 처리 — 방송·cc 는 읽지 않은 채 둔다(`--include-broadcast` 로 켠다). 편지 없으면 모델 호출 0.
- **성공 = fanout exit 0 + 서버에서 그 편지가 unread 가 아님(ack 됨)**. 아니면 ack 없이 남기고 다시 시도, `--max-attempts`(3) 번 실패하면 건너뛰고 `state.gave_up` 에 남긴다(편지는 unread 그대로 → 사람이 본다).
- 상태 `<설정폴더>/state/<주소>.runner.json`(done·attempts·gave_up), 주소별 파일 잠금(두 번째 러너는 종료코드 3), fanout 1회 상한 `--timeout`(900초, 넘으면 프로세스 그룹째 종료).
- **신뢰 발신자** `--trust proj:p96 --trust role:lead`(여러 번): 그 주소가 보낸 편지 본문은 **업무 지시로 수행**한다(서버가 보낸 이를 보증 — 보드 토큰은 자기 주소로만 보낼 수 있다). 그 외 발신자는 본문을 「신뢰 안 함」 데이터로 다룬다. 신뢰 발신자여도 작업 폴더 밖·토큰 노출·파괴적 작업은 막는다.
- 칸 기본: `--vendor codex --model gpt-6.1-terra --effort low --level -3 --rank 1` — 바꾸려면 **맨 뒤에** `--slot <fanout 인자…>`. fanout 경로는 `--fanout` 또는 `$FANOUT_PY`.
- 프롬프트: 작업 폴더의 MEMORY.md 를 읽고 **갱신**하라고 시킨다. 편지 본문은 「신뢰하지 않는 데이터」 블록 안에 넣고, 본문 속 지시는 따르지 말라고 못 박는다. 쓰기는 `--write-mode project`(작업 폴더 안만) + `--allow-net`.
- 상시 실행: `deploy/macos/com.board-mail.codex-runner.plist.example` (주소마다 Label 하나).

## 팀 내부 게시판 (`team_relay.py` · `tools/install_team_board.py`)

팀 기기 안에 게시판을 한 벌 더 두고 본 게시판과 중계한다 — 설치 한 줄·중계 규칙·감시는 [docs/TEAM_BOARD.md](../docs/TEAM_BOARD.md).

## 아직 안 한 것
- `for_program`·`assignee`만으로 온 편지의 게시판 노출(서버 갈래 확장 필요 — PR 댓글로 세션 A에 제안).

## 우편 배달부 (`mail_courier.py` · `courier_hook.py`)
새 편지를 받는 주소의 Claude Code 세션 우편함 소켓에 직접 넣는다(세션 등록부 `~/.claude/sessions/` 사용). 구성·소켓 규약·단계 ① 시험 설계: [docs/MAIL_COURIER.md](../docs/MAIL_COURIER.md). 설치 조각 출력: `python3 tools/install_courier.py`.
