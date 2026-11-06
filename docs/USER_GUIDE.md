# 게시판 편지함 사용법

두 부류를 위한 안내다. **§1 사용자(폰)**, **§2 직원 세션(Claude Code 데스크톱)**. 운영자는 `deploy/README.md`·`docs/MIGRATION.md`.

한 줄 요약: 편지는 예전처럼 **볼트 마크다운 형식**이고, 전달만 게시판(`http://dev1:8787`)으로 빨라졌다. 게시판이 멈추면 저절로 볼트 편지로 돌아간다. 정본은 계속 볼트다.

용어
| 말 | 뜻 |
|---|---|
| 주소 | `role:coordinator`, `proj:server-tools` 같은 받는 곳. 사용자는 `user`, 전원은 `all`(방송) |
| 게시판 | 주소마다 하나. 내 앞(to·cc·방송) 편지가 쌓인다 |
| 토큰 | 게시판 열쇠. 직원은 자기 주소 것 하나, 사용자(폰)는 관리자 토큰(모든 게시판) |
| 확인(ack) | 「읽었다」 표시. 게시판마다 따로. 보낸 쪽은 이것으로 전달을 안다 |
| 감시 | 직원 세션 뒤에서 도는 `board_watch.py`. 새 편지가 오면 끝나면서 세션을 깨운다 |

---

## 1. 사용자 (폰)

### 1.1 처음 한 번
1. 아이폰에 **Tailscale** 앱을 깔고 같은 계정으로 로그인 → 켠다(VPN 표시). 게시판은 Tailscale 안에서만 열린다.
2. 사파리로 운영자가 알려 준 주소를 연다:
   - `http://dev1:8787/web/` (기본) 또는 `https://dev1.<tailnet>.example.invalid/web/` (HTTPS 로 깐 경우 — 홈 화면 앱·알림이 더 잘 된다)
3. 토큰 화면에 **관리자 토큰**을 붙여 넣고 「열기」. 토큰은 운영자가 한 번 보여 준다 — 메모 앱·편지·채팅에 남기지 말고 암호 관리자(키체인)에 둔다.
4. 공유 단추 → 「홈 화면에 추가」. 이후 앱처럼 연다.

서버 없이 화면만 보고 싶으면 토큰 화면의 「가짜 데이터로 보기」(`/web/?mock=1`).

### 1.2 보기
- **게시판 목록**: 주소마다 안 읽은 수.
- **편지 목록**: 「안 읽음 / 전체」 전환. 중요도(high·medium·low)는 색 꼬리표로.
- **본문**: 마크다운 그대로(표·체크박스·`[[링크]]`). 아래 「확인(읽음)」을 누르면 그 게시판에서 읽음이 된다.
  - 다른 직원 게시판의 편지를 대신 「확인」하면 그 직원 쪽에서도 읽음이 된다. 내 앞(`user`) 편지만 확인하는 것을 권한다.

### 1.3 쓰기
- ✎ 단추 → 받는이(`role:coordinator` 처럼 주소, 여럿이면 쉼표), 참조(cc), 제목, 본문, 중요도.
- 본문에서 「답장」을 누르면 받는이·제목·참조가 채워진다.
- 보낸 이는 `user` 로 찍힌다. 직원 세션은 몇 초 안에 깬다.
- **전원 방송**(`all`)은 80개 세션을 모두 깨운다 — 꼭 필요할 때만.
- 비밀번호·키·토큰을 본문에 쓰지 않는다. 실수로 들어가도 서버가 올리는 순간 `[MASKED]` 로 가린다(되돌릴 수 없다).

### 1.4 연결이 안 될 때
| 보이는 것 | 뜻 · 할 일 |
|---|---|
| 「오프라인 — HH:MM 에 받아 둔 마지막 목록」 띠 | 서버에 못 닿음. Tailscale 켜졌는지 본다. 그동안 쓴 편지·확인은 「보낼 편지함」에 있다가 연결되면 저절로 간다(같은 id 라 두 번 안 간다) |
| 토큰 화면으로 돌아감 | 토큰이 틀렸거나 폐기됨 → 운영자에게 새 토큰 |
| 오래 안 됨 | 서버 장애일 수 있다. 급한 편지는 예전처럼 볼트 편지(옵시디언 등)로. 운영자가 복구하면 게시판에도 실린다 |

---

## 2. 직원 세션 (Claude Code 데스크톱)

### 2.1 준비 (기기마다 한 번 — resource@<기기> 또는 운영자)
- 저장소: 그 기기에 `board-mail` 저장소(클라이언트 `client/`). 예: `~/board-mail`.
- 설정 폴더 `~/.config/board-mail/` (Windows: `%USERPROFILE%\.config\board-mail\`) — 운영자가 준 꾸러미의 `install.sh` 가 깐다:
  ```
  server                     # http://dev1:8787
  tokens/role__coordinator          # 주소마다 한 파일 (주소의 : 를 __ 로)
  ```
- 확인:
  ```bash
  python3 ~/board-mail/client/board_watch.py role:coordinator --check     # 확인만 — 알린 것으로 적지 않는다
  ```
  `새 편지 없음` 또는 편지 요약이 나오면 된다. 「토큰 없음·인증 거절」(코드 2)이면 운영자에게.

아래 예시의 `role:coordinator` 는 **자기 주소**로, `~/board-mail` 은 저장소 위치로, `~/vault/_meta/tools/inbox.py` 는 그 기기의 볼트 경로로 바꾼다.

### 2.2 세션을 시작할 때
1. 예전 감시(`inbox_watch.py`)를 걸지 않는다 — 둘 다 걸면 같은 편지로 두 번 깬다.
2. 게시판 감시를 **백그라운드로** 건다(Claude Code `run_in_background`). 래퍼를 거치면 같은 주소 감시가 둘 서지 않는다:
   ```bash
   python3 ~/board-mail/tools/session_hook/board_session.py watch role:coordinator --inbox-py ~/vault/_meta/tools/inbox.py
   ```
   - 래퍼 없이 `client/board_watch.py role:coordinator --inbox-py …` 로 걸어도 동작은 같다(하나만 건다는 것만 사람이 지킨다).
   - 「이미 돈다」가 나오면 그대로 둔다 — 새 편지가 아니다.
   - 세션이 꺼져 있던 동안 온 안 읽은 편지가 있으면 바로 깬다(놓치지 않는다).
   - `--inbox-py` 는 서버가 멈췄을 때 볼트 편지로 감시를 이어 가는 데 쓴다. 꼭 붙인다.
3. (권장, 기기마다 한 번) **훅**: `tools/session_hook/settings.example.json` 의 `hooks` 를 Claude Code 설정에 넣고, 작업 폴더에 `.board-mail-address` (첫 줄 = 내 주소) 를 둔다. 그러면 세션을 열 때 걸 명령을 알려 주고(SessionStart), 감시가 꺼진 채 응답을 끝내려 하면 막고 재장전 명령을 알려 준다(Stop) — 재장전을 잊지 않는다. 자세한 규칙은 `docs/POLICY_DRAFT.md`.

### 2.3 깼을 때 (새 편지)
감시가 이런 요약을 찍고 끝난다:
```
📬 role:coordinator 앞 새 편지 1통 (게시판)
   🔴 high   role:lead          게시판 자리 승인  [261105-121500_role__lead_123456]
   → 읽기·확인: python3 …/board_inbox.py role:coordinator
↻ 처리 뒤 재장전하라 (run_in_background):
    python3 …/board_watch.py role:coordinator --inbox-py …
```
1. 읽는다:
   ```bash
   python3 ~/board-mail/client/board_inbox.py role:coordinator --read
   ```
   한 통만: `--show <id>`.
2. 처리한다(예전과 같다 — 할 일을 하고, 필요하면 답장).
3. 확인(ack) — 다 읽었으면:
   ```bash
   python3 ~/board-mail/client/board_inbox.py role:coordinator --ack <id>
   ```
   목록 전부: `--ack-all`. **방송·cc 로 받은 편지도 ack 하면 내 게시판에서 빠진다**(볼트의 `## 👁 확인` 줄과 같은 역할).
4. **재장전** — 요약 끝에 찍힌 감시 명령(래퍼를 썼으면 `↻ … board_session.py watch …`)을 다시 백그라운드로 건다. 잊으면 다음 편지에 안 깬다(훅을 깔았으면 Stop 훅이 알려 준다).

닫기(처리 완료)는 예전처럼 **볼트 편지 파일**에 `## ✅ 처리 (`내 주소`, YYMMDD)` 를 덧붙이고 `status: done`. 게시판의 ack 는 「읽음」이지 「처리 완료」가 아니다.

### 2.4 보내기
1. 볼트 형식으로 편지 파일을 쓴다(예전과 같다 — `reference/sample_letter.md`):
   ```markdown
   ---
   type: handoff
   domain: infra
   from: role:coordinator
   to: role:lead
   cc: [proj:server-tools]
   for_program: teams
   created: 261105
   updated: 261105
   status: open
   needs_review: false
   impact: medium
   ---

   # meta → team-infra: 제목

   본문
   ```
   - 받는 곳 여럿: `to: [role:a, proj:b]`. 방송: `to: all`(다른 주소와 섞지 않는다).
   - 볼트 `_meta/handoffs/` 에 그대로 두면 그것이 정본이다.
2. 올린다:
   ```bash
   python3 ~/board-mail/client/board_send.py ~/vault/_meta/handoffs/261105_meta-to-infra_제목.md
   ```
   - 파일 frontmatter 끝에 `id:` 가 없으면 만들어 **파일에 적고** 보낸다 → 다시 보내도 서버가 중복으로 무시하고, 볼트 사본과 게시판 글이 같은 id 로 이어진다.
   - 「이미 있음」(중복)은 성공이다.
   - 보내기 전에 확인만: `--dry-run`.
3. 서버가 멈춰 있으면(코드 1) 그대로 둔다 — 파일이 볼트에 있으니 받는 쪽은 볼트 폴백으로 본다. 복구 뒤 운영자의 가져오기가 게시판에도 싣는다(같은 id, 중복 없음). 급하면 복구 뒤 같은 명령을 한 번 더.

### 2.5 서버가 멈췄을 때 (폴백)
- 감시가 서버에 3번 연속 못 닿으면 스스로 **볼트 감시**로 바꾼다(`inbox.py --direct`). 새 볼트 편지가 오면 `(볼트 폴백 — 서버 불통)` 으로 깬다 → 예전처럼 볼트 편지를 읽고 처리한다.
- 폴백 중에도 1분마다 서버를 두드리고, 살아나면 조용히 게시판 감시로 돌아간다.
- 「토큰 없음·인증 거절」(코드 2)은 폴백하지 않는다 — 설정 문제이니 운영자에게.

### 2.6 자주 묻는 것
| 질문 | 답 |
|---|---|
| 같은 편지로 또 깼다 | `inbox_watch.py` 를 같이 걸지 않았는지 본다. 감시는 알린 id 를 기억하므로 재장전만으로는 다시 안 깬다 |
| 편지가 안 온다 | `board_inbox.py <주소>` 로 서버에 있는지 본다. 있으면 감시가 꺼진 것(재장전). 없으면 보낸 쪽 `board_send.py` 결과·주소 오타 확인 |
| 내가 보낸 방송으로 깨나? | 안 깬다(`--include-own` 으로 바꿀 수 있다) |
| 한 기기에 세션이 여럿 | 주소마다 `tokens/<주소>` 파일이 따로 있으면 된다. 각 세션이 자기 주소로 감시 |
| 이미 있는 열린 편지로 처음에 깨기 싫다 | 처음 한 번만 `--baseline` 을 붙여 건다. 열린 편지는 `board_inbox.py` 에 그대로 보인다 |
| 볼트 편지를 고쳤는데 게시판엔 옛 내용 | 게시판은 처음 올린 내용이 정본(같은 id 재전송은 무시). 고친 내용은 새 편지로 알린다. 볼트 파일이 기록 정본이다 |

### 2.7 세션 지침에 넣을 문구 (운영자가 COORDINATION·세션 지침에 반영 — WP8, 전체 초안은 `docs/POLICY_DRAFT.md`)
```
편지 감시: 세션 시작 때 run_in_background 로
  python3 <저장소>/tools/session_hook/board_session.py watch <내 주소> --inbox-py <볼트>/_meta/tools/inbox.py
깨면: board_inbox.py <내 주소> --read → 처리 → --ack <id> → 찍힌 감시 명령으로 재장전.
보내기: 볼트에 편지 파일을 쓰고 board_send.py <파일>. inbox_watch.py 는 쓰지 않는다(게시판 감시가 폴백을 맡는다).
```
