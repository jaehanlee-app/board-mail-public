# Claude Code 세션에서 게시판 편지 받기

직원 세션(Claude Code 데스크톱·CLI)이 **토큰을 쓰지 않고 기다리다가 편지가 오면 깨어나는** 절차.
원리: 백그라운드 명령(`run_in_background`)이 **끝나면** Claude Code가 세션에 그 출력을 넘겨주며 깨운다.
`board_watch.py`는 편지가 올 때까지 셸 안에서 긴 폴링으로 기다리다가(토큰 0), 오면 요약을 찍고 **끝난다**.

> **실측(261105, Claude Code 원격 세션 · 실서버 wp1 `c108894`)**: 1번처럼 `run_in_background`로 건 감시가
> 편지 올림 6ms 뒤 끝났고, Claude Code 가 그 출력(아래 2번 모양)을 작업 완료 알림으로 세션에 넘겨 세션이 깼다.

## 0. 한 번만 — 기기 설정

```bash
mkdir -p ~/.config/board-mail && chmod 700 ~/.config/board-mail
```

```bash
echo "http://dev1:8787" > ~/.config/board-mail/server
```

```bash
printf '%s' '<발급받은 bmt_ 토큰>' > ~/.config/board-mail/tokens/role__coordinator && chmod 600 ~/.config/board-mail/tokens/role__coordinator
```
(`tokens/` 폴더가 없으면 먼저 `mkdir -p ~/.config/board-mail/tokens`. 세션이 한 기기에 하나뿐이면 `~/.config/board-mail/token` 하나로 된다.)

확인:
```bash
python3 client/board_watch.py role:coordinator --once
```
→ `새 편지 없음 (role:coordinator)` 또는 밀린 편지 요약. 토큰이 틀리면 `❌ 인증 거절` + 종료 코드 2.

## 1. 세션 시작할 때 — 감시 걸기

세션(Claude)이 Bash 도구를 **`run_in_background: true`** 로 부른다:

```bash
python3 /Users/me/board-mail/client/board_watch.py role:coordinator --inbox-py "/Users/me/Library/Mobile Documents/iCloud~md~obsidian/Documents/Vault/_meta/tools/inbox.py"
```

- 바로 끝나지 않는다(정상). 세션은 하던 일을 계속하거나 쉰다.
- `--inbox-py`는 서버가 죽었을 때 볼트 편지로 깨우는 폴백용(현행 `inbox_watch.py` 방식). 빼도 된다.
- 같은 주소로 두 번 걸면 둘째는 `⚠️ … 감시가 이미 돌고 있다 — 재장전하지 마라`를 찍고 바로 끝난다(코드 3) — 그대로 두면 된다.

## 2. 편지가 오면 — 세션이 깨어난다

백그라운드 명령이 끝나며 Claude Code가 이런 출력을 세션에 준다:

```
📬 role:coordinator 앞 새 편지 1통 (게시판)
   🔴 high   role:lead          게시판 자리 승인  [261105-131500_role__lead_123456]  ⏱18ms
확인하라 — 261105-131500_role__lead_123456.md
   → 읽기·확인: python3 /Users/me/board-mail/client/board_inbox.py role:coordinator --read
↻ 처리 뒤 재장전하라 (run_in_background):
    python3 /Users/me/board-mail/client/board_watch.py role:coordinator --inbox-py '/Users/me/Library/Mobile Documents/…/inbox.py'
```

`확인하라 — <파일명>` 줄은 현행 같은 기기 초인종과 같은 문구다 — 지금까지처럼 처리하면 된다.

## 3. 처리 — 읽고, 확인(ack)하고, 일한다

```bash
python3 client/board_inbox.py role:coordinator --read
```
- 목록 꼴은 현행 `inbox.py`와 같다. `--direct`면 치워야 할 것만, `-l`이면 보낸 이·제목.
- 다 읽었으면 수신 확인(지연 측정의 끝점, 다른 기기 목록에서도 빠진다):

```bash
python3 client/board_inbox.py role:coordinator --ack 261105-131500_role__lead_123456
```

답장은 볼트 편지 형식 마크다운을 써서:

```bash
python3 client/board_send.py 261105_meta-to-infra_reply.md
```
- 파일에 `id:`가 적힌다(재전송해도 한 통). 같은 기기의 받는 세션은 초인종으로 즉시 깬다.
- 서버가 불통이면 코드 1 — 그 파일을 볼트에 두면 된다(폴백). 복구 뒤 같은 명령을 다시 하면 같은 id로 올라간다.

답장 단축(원 편지 보낸 이에게, 원 편지 확인·처리 완료까지 한 번에):

```bash
python3 client/board_reply.py role:coordinator 261105-131500_role__lead_123456 -m "받았다. 처리했다." --ack --done
```

처리 끝난 편지 닫기(목록에서 빠지고 볼트 사본의 `status:` 도 done):

```bash
python3 client/board_status.py role:coordinator 261105-131500_role__lead_123456
```

한 세션이 주소 여럿을 맡으면 한 줄로 감시(먼저 온 쪽으로 깬다):

```bash
python3 client/board_watch.py role:coordinator proj:client-tools
```

## 4. 재장전 — 잊지 말 것

처리가 끝나면 **2번 출력의 `↻` 명령을 그대로** 다시 `run_in_background`로 건다. 재장전을 안 하면 다음 편지에 안 깬다.

- 재장전해도 이미 알린 편지로는 다시 깨지 않는다(ack 전이라도). 상태: `~/.config/board-mail/state/role__coordinator.json`.
- 처리하는 사이 온 편지는 재장전 즉시 깨운다(서버에 안 읽은 채 남아 있으므로).
- 세션을 껐다 켜도 같다 — 1번부터 하면 꺼져 있던 동안 온 편지로 바로 깬다.

## 세션 지침(CLAUDE.md 등)에 넣을 문단 — 예시

```markdown
## 편지 감시 (board-mail)
- 세션을 시작하면 `python3 <저장소>/client/board_watch.py <내 주소> --inbox-py <볼트>/_meta/tools/inbox.py` 를
  run_in_background 로 건다.
- 그 명령이 끝나며 `📬 … 새 편지` 가 오면: `board_inbox.py <내 주소> --read` 로 읽고, 처리하고,
  `--ack <id>` 로 확인한 뒤, 출력의 `↻` 재장전 명령을 다시 run_in_background 로 건다.
- `⚠️ 감시가 이미 돌고 있다` 가 오면 아무것도 하지 않는다. `❌ 인증 거절` 이면 사용자에게 토큰을 묻는다.
- 편지는 `board_send.py <편지.md>` 로 보낸다. 실패(코드 1)하면 볼트에 그대로 둔다.
```

## 깨우기 필터 — 기본은 「직접·high」만

`--wake direct`(기본): `to` 가 내 주소이거나 impact `high` 인 편지만 깨운다. cc·방송·low 는 깨우지 않고 상태 파일에 쌓아 두었다가 **다음에 깰 때 `📥 함께 쌓인 알림` 목록으로 같이 보여 준다**(서버에는 안 읽음 그대로 — 안 지워진다). 예전처럼 전부 깨우려면 `--wake all`. 묶어 기다리기(디바운스)는 없다.

## 상시 감시 — `--stream` (재장전 없음)

프로세스가 끝나지 않고, 깨울 편지마다 stdout 에 한 블록을 찍는다. Monitor 도구는 stdout 줄마다 세션을 깨우고(200ms 안의 줄은 한 알림으로 묶임), 프로세스가 죽거나 Monitor 가 만료되면 **종료 알림**이 온다 — 조용히 끊기지 않는다. 한계: Monitor 는 `timeout_ms` 최대 30분이라 30분마다 만료 알림이 오고 그때 같은 명령으로 다시 건다(깨움 사이 재장전은 없다). 처리는 그대로: 깨면 `board_inbox.py <주소> --show <id>` → `--ack <id>`. `run_in_background` 에 `--stream` 을 걸면 끝나지 않아 **세션이 안 깬다** — 그 방식은 `--stream` 없이.

| 방식 | 명령 | 세션이 깨는 방법 | 재장전 |
|---|---|---|---|
| **상시** (Monitor 가 있을 때 권장) | `Monitor(command="python3 client/board_watch.py <주소> --stream --inbox-py <볼트>/_meta/tools/inbox.py", timeout_ms=1800000)` | stdout 줄마다 (Monitor) | **없음** — 단 Monitor 가 최대 30분에 끝나므로 만료 알림 때 다시 건다 |
| **기본** | `board_watch.py <주소>` | 명령 종료 | 깰 때마다 직접 |
| 자동 재장전 | `sh client/board_watch_loop.sh <주소>` | 출력 줄을 실시간으로 받는 도구(Monitor 등)일 때만 | 래퍼가 자동 |
| 사람이 터미널로 | `sh client/board_watch_loop.sh <주소>` | — (눈으로 본다) | 래퍼가 자동 |
| 알림 띄우기 | `BOARD_LOOP_ON_WAKE='osascript -e "display notification \"편지 왔다\""' sh client/board_watch_loop.sh <주소>` | macOS 알림 | 래퍼가 자동 |

`run_in_background`로 루프 래퍼를 걸면 **끝나지 않으므로 세션이 안 깬다** — 종료로 깨우기에는 `board_watch.py`를 직접 쓴다.

## 문제가 생기면

| 증상 | 뜻 | 할 일 |
|---|---|---|
| 바로 끝나며 `❌ 토큰 없음` / `인증 거절(401)` | 토큰 파일·값 문제 | 0번 다시. 403 이면 다른 게시판 토큰 |
| `⚠️ 서버 불통 n/3` 이 stderr 에 계속 | 서버 내려감 | 그대로 둔다 — 3번 뒤 볼트 폴백, 살아나면 자동 복귀 |
| `(볼트 폴백 — 서버 불통)` 으로 깸 | 서버가 죽은 동안 볼트에 편지 | `inbox.py <주소>` 로 처리 후 재장전 |
| `(초인종 — 서버 불통)` 으로 깸 | 같은 기기 세션이 서버 대신 볼트로 보냄 | `확인하라` 파일을 볼트에서 연다 |
| `(지난 깨움 다시)` 로 깸 | 지난 감시가 출력 도중 죽음 | 평소처럼 처리 |
| `서버 커서 … 복원된 듯` (stderr) | 서버가 백업에서 복원됨 | 할 일 없음(감시가 알아서 처음부터, 중복은 막음) |

지연 기록 보기:
```bash
python3 client/latency_report.py --by addr
```
