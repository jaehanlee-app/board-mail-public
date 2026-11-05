# tests/e2e — 공통 측정 · 폴백 · 대조 (세션 D)

SPEC 「단계별 진입·종료 조건」의 **공통 측정 항목**(전달 지연 중앙값/최대 · 누락 0 · 중복 0 · 서버 재시작 후 복구)과
위험표의 **80개 폴링 부하**, 설계 원칙의 **폴백(iCloud 편지) → 복구 뒤 같은 id 대조**를 실제 서버 프로세스로 잰다.

- 표준 라이브러리만 쓴다(Python 3.9+). 서버·클라이언트 코드를 import 하지 않고 **API.md v0 계약만** 본다.
- 서버는 하네스가 직접 띄우고 내리고 죽인다(SIGTERM·SIGKILL). 이미 떠 있는 서버(`--base-url`)도 되지만 그때는 재시작·폴백 시나리오를 건너뛴다.
- 시험 DB·볼트는 임시 폴더에 만든다. **운영 DB·실제 iCloud 볼트를 건드리지 않는다.**

## 파일

| 파일 | 하는 일 |
|---|---|
| `run_e2e.py` | 시나리오 S1~S7 실행 → `results/<시각>/summary.md`(표)·`results.json`·`server.log` |
| `bm.py` | API v0 클라이언트(프록시 우회)·서버 프로세스 관리·편지 id·통계 |
| `fallback.py` | 보내기 + 폴백: 서버가 안 받으면(연결 실패·시간 초과·5xx) 볼트 마크다운으로 쓴다(같은 id, `board_sync: pending`) |
| `reconcile.py` | 복구 뒤 볼트 ↔ 서버 `/v0/export` 를 **같은 id** 로 대조·동기화. 재실행해도 변화 0(멱등) |
| `mock_server.py` | 계약 v0 목 서버 — 하네스 자기시험용(제품 아님). `--fault` 로 일부러 고장 낼 수 있다 |
| `selftest_faults.py` | 검사기 검사: 목 서버를 고장 내면 해당 시나리오가 **불합격**을 내는지 확인 |
| `integ_e2e.py` | **실제 클라이언트 프로세스**(`client/board_watch·board_send·board_inbox`)로 직원 80명 흉내: C1 대화(방송·cc·오프라인 복귀·서버 SIGKILL 중 전송) · C2 감시 재장전 1000회 · C3 생성→감시 종료 지연 |
| `phone_e2e.py` · `phone_driver.js` | 폰 웹 종단: 아이폰 13 크기 Playwright Chromium × 실제 서버 × 실제 감시 — 작성→감시 깸→직원 ack→폰에서 확인, 답장·오프라인 보낼 편지함·방송. 화면마다 스크린샷 |
| `icloud_baseline.py` | 현행 iCloud 방식(`inbox_watch.py`)의 측정 가능한 부분 — 감시 간격 모형 확인·볼트 훑기 시간 ([`docs/LATENCY.md`](../../docs/LATENCY.md)) |
| `ci.sh` | CI 한 번에(검사기 검사 → 계약 → 통합 → 폰). 실패 단계는 불합격 항목·누락 예·사건 기록·server.log·감시 로그를 바로 찍는다. `.github/workflows/e2e.yml` 이 부른다 |

## 실행법

```bash
# 1) 하네스 자기시험 — 목 서버(정상 + 고장 4종)
python3 tests/e2e/selftest_faults.py
```

```bash
# 2) wp1-server 로 전체 측정 (서버 코드가 이 저장소에 있으면 --wp1 .)
python3 tests/e2e/run_e2e.py --wp1 .
```

```bash
# 2') wp1-server 를 다른 폴더에 체크아웃해서
git worktree add ../wp1 origin/wp1-server
python3 tests/e2e/run_e2e.py --wp1 ../wp1
```

```bash
# 3) 축소판(약 1분) · 일부만
python3 tests/e2e/run_e2e.py --wp1 . --quick
python3 tests/e2e/run_e2e.py --wp1 . --only latency,noloss --poll 5
```

```bash
# 4) 다른 서버 구현 — 템플릿으로
python3 tests/e2e/run_e2e.py \
  --server-cmd "{python} server/app.py --port {port} --db {db} --quiet" \
  --provision-cmd "{python} server/admin.py --db {db} issue {addr} --json" \
  --provision-admin-cmd "{python} server/admin.py --db {db} issue --admin --json"
```

```bash
# 5) 이미 떠 있는 서버(dev1 등) — 토큰 파일 필요, 재시작·폴백은 건너뜀
python3 tests/e2e/run_e2e.py --base-url http://dev1:8787 --tokens tokens.json --load-boards 80
```

자리표시자: `{python}` `{port}` `{db}` `{dir}` `{tokens}`(하네스가 만든 `{"admin":…, "boards":{주소:토큰}}` 파일) `{addr}` `{repo}`.
반환값: `0` 전부 합격 · `1` 불합격 있음. 결과 폴더는 `.gitignore` — PR 에는 `summary.md` 를 옮겨 붙인다.

주요 조정값(기본): `--poll 1`(S1 수신 폴링 간격) · `--lat-n 30` · `--noloss-n 400` · `--restart-n 40` ·
`--load-boards 80 --load-poll 2 --load-duration 60 --load-rate 2` · `--lat-slack 1` · `--load-p95 0.5` · `--recover-limit 10` · `--seed N`.

```bash
# 6) 통합 브랜치(integration — server/·client/·web/ 가 다 있음)에서 실제 클라이언트로
python3 tests/e2e/integ_e2e.py --wp1 .                  # 80명·600통·재장전 1000회(약 10분)
python3 tests/e2e/integ_e2e.py --wp1 . --quick          # 20명·120통·재장전 100회
python3 tests/e2e/phone_e2e.py --wp1 .                  # 폰 웹 (node + playwright)
tests/e2e/ci.sh                                         # CI 와 같게 전부(축소판), E2E_FULL=1 이면 전체판
```

### 폴백·대조를 손으로 (운영 훈련 WP9 용)

```bash
# 서버가 내려가 있으면 볼트에 pending 으로 쓴다 (반환 3)
python3 tests/e2e/fallback.py --vault ~/Vault --url http://dev1:8787 --token "$BOARD_TOKEN" \
  --from proj:a --to proj:b --subject "제목" --body-file 본문.md
```

```bash
# 복구 뒤 대조 — 먼저 보고만, 그다음 실제로
python3 tests/e2e/reconcile.py --vault ~/Vault --url http://dev1:8787 --admin-token "$BOARD_ADMIN_TOKEN" --dry-run
python3 tests/e2e/reconcile.py --vault ~/Vault --url http://dev1:8787 --admin-token "$BOARD_ADMIN_TOKEN" --json report.json
```

대조 규칙: 볼트에만 → 서버로 같은 id 로 올림 · 서버에만 → 볼트에 사본(`<id>.md`) · 양쪽 다 있는데 필드/본문이 다름 → **고치지 않고** 불일치 목록(볼트가 정본, 사람이 판정).
`id:` 없는 현행 손편지는 대조 대상이 아니다. 볼트 쓰기는 임시 파일 → `os.replace` 로 원자적.

## 시나리오와 합격 기준

지연 = **발신 쪽 POST 직전 → 수신 쪽 ack 응답 받은 때**(같은 기기 단조 시계 — 기기 간 시계 차 없음). 폴링 간격이 지연의 대부분이다.
SPEC 은 허용 상한을 **미확인(P0에서 정함)**으로 둔다 → 아래 「잠정」 값은 하네스 기본값이고 P0 결정 뒤 옵션으로 바꾼다.

| 시나리오 | 무엇을 | 합격 기준 |
|---|---|---|
| **S1 전달 지연** | 1→1 편지 30통, 수신 폴링 간격 `P`(기본 1s). 세 가지 질의: `since` 커서 · `state=unread` · `since`+`unread`(wp2-client 방식) | 중앙값 ≤ `P`+1s, 최대 ≤ 2`P`+2s (**잠정**) · 누락 0 · 중복 수신 0 |
| **S2 누락 0·중복 0** | 발신 4스레드 동시, 400통, to 1~2·cc 0~1·방송 10%. 20% 즉시 같은 id 재전송, 10% 늦은 재전송, 같은 id 3스레드 동시 경합 10건. 수신 6게시판이 0.3s 폴링 중에 씀 | 폴링 수신·전체 목록(처음부터 커서 끝까지) 각각 누락 0·중복 0 · 다른 id 로 생긴 사본 0 · 재전송 응답 id 동일 · ack 후 unread 0 |
| **S3 재시작 복구** | ① 40+40통 후 SIGTERM→재기동 ② 쓰는 중 SIGKILL→1s 뒤 재기동, 발신은 같은 id 로 재시도 ③ 내내 폴링하는 수신자 | health ≤ 10s · 편지·unread 상태 보존 · 재시작 전 커서로 이어 받기 · 확정(2xx) 편지 유실 0 · 재시도 후 누락 0·중복 0 · 폴링 수신자 재접속 회수 누락 0·중복 0 |
| **S4 폴백·대조** | 서버 정상 5통 → 서버 내림 → 5통 볼트 폴백 → 현행 `reference/inbox.py` 로 확인 → 재기동 → `reconcile` 2회 → 사본 1통 일부러 고쳐 대조 | 폴백 5/5 · inbox.py 인식 5/5 · 폴백 사본 비밀 가림 · 1차: 올림 5·사본 5·불일치 0 · **2차: 변화 0** · 중복 id 0 · 수신 게시판 10통 각 1번 · 고친 1통을 불일치로 검출 |
| **S5 80게시판 부하** | 80게시판 각 `2s` 폴링(무작위 위상) 60s, 그동안 초당 2통 무작위 발신·수신 즉시 ack | 폴링 응답 p95 ≤ 0.5s (**잠정**) · 오류 0 · 부하 중 지연 중앙값 ≤ 3s·최대 ≤ 6s (**잠정**) · 누락 0 · 중복 0. 요청 수·req/s·서버 RSS 기록 |
| **S6 마스킹(WP5)** | 가짜 키 2종(`sk-ant-…`, `ghp_…`)을 본문에 | 편지·export 원문 노출 0 (masked_count 는 참고) |
| **S7 권한 분리(WP1)** | 남의 게시판·토큰 없음·틀린 토큰·남의 이름 발신·관리자 | 401/403 · 관리자 200 (남의 이름 발신은 참고) |

### 통합 시나리오 (`integ_e2e.py` · `phone_e2e.py`) — 실제 클라이언트

직원마다 `BOARD_MAIL_HOME` 을 따로 둔다(= 서로 다른 기기, 같은 기기 초인종 없이 서버 경로만). 깬 편지의 정본 목록은 감시가 쓰는
`latency.jsonl`(편지마다 한 줄)이고, 깨움 출력의 「새 편지 N통」과 줄 수가 다르면 불합격이다.

| 시나리오 | 무엇을 | 합격 기준 |
|---|---|---|
| **C1 대화** | 80주소가 감시(`board_watch`, 기본 긴 폴링)를 띄우고, 깨면 `board_inbox --ack` → 35% 확률로 `board_send` 답장(cc 25%) → 재장전. 씨앗 발신 2스레드(1:1·여럿·cc·방송 2%). 30% 지점에서 8명 오프라인(감시 강제 종료, 절반은 상태 파일 삭제 = 새 기기) 8초 뒤 복귀. 60% 지점에서 서버 SIGKILL → 2초 → 재기동, 그동안 `board_send` 는 같은 파일(=같은 id)로 재시도 | 누락 0 · 중복 깨움 0 · 수신자 아닌 깨움 0 · 이상한 감시 실행 0(0통 깨움·출력/기록 불일치·비정상 종료 코드) · 보내기 최종 실패 0 · ack 실패 0 · 오프라인 직원 앞 편지 전부 회수 · 서버 export 에 보낸 편지 각 1번 |
| **C2 재장전** | 한 주소 감시를 1000번 재장전. 매번 무작위로 ① 재장전 틈에 미리 도착 ② 감시 시작 직후(첫 폴링 경합) ③ 묶음 2~5통 ④ 긴 폴링 중 도착. 절반만 ack | 누락 0 · 중복 0 · 0통 깨움 0 · 끝난 뒤 `--once` 가 다시 깨지 않음 |
| **C3 지연** | 감시가 기다리는 중 아무 때나 `board_send` → 감시 종료. 긴 폴링 wait=25 · 짧은 폴링 5s · 1s | 기록(p50/p95/최대) · 누락 0 · 긴 폴링 p95 ≤ 1s (잠정) |
| **폰 P1~P4** | 아이폰 13 크기: 로그인 → 작성 → 감시 깸 → 직원 ack → 본문 「확인」에 직원 · 「미처리」에서 빠짐 / 직원 답장 → 「안 읽음」 → 폰 확인 → 다시 열어도 읽음 / 오프라인 작성 → 보낼 편지함 → 감시 안 깸 → 온라인 → 한 번 깸 / 방송 → 둘 다 깸 | 각 단계 · 누락 0 · 중복 0 · API 4xx/5xx 0 |

## 검사기 검사 (`selftest_faults.py`)

| 목 서버 고장 | 잡아야 할 시나리오 |
|---|---|
| 없음 | 전부 합격 |
| `nonidem` 같은 id 재전송을 새 id 로 또 저장 | S2 「다른 id 로 생긴 사본」·「재전송 응답 id」 |
| `pagedup` 다음 쪽 커서를 한 칸 덜 줌 | S2 중복 |
| `nomask` 마스킹 안 함 | S6 노출 |
| `volatile` DB 를 메모리에 | S3 보존·유실 |

## 한계 (이 시험이 말하지 않는 것)

- 한 기기·루프백(127.0.0.1)에서 잰다. Tailscale 기기 간 지연·iCloud 동기화 지연은 P2(기기 간 전달)에서 따로 잰다.
- 지연은 「폴링 → ack」까지다. 세션을 실제로 깨우고 재장전하는 동작(WP2)은 세션 B 시험 몫이다.
- 80게시판 부하는 스레드 80개 한 프로세스 — 실제 80세션(기기 4~5대)보다 클라이언트 쪽 연결 재사용·분산이 다르다.
- 폴백 경로의 마스킹 정규식은 서버 것과 독립적으로 둔 근사치다(서버 패턴과 다를 수 있음 → 대조 때 불일치로 드러난다).

## 측정 기록

| 날짜 | 서버 | 조건 | 결과 | 보고 |
|---|---|---|---|---|
| 261105 | wp1-server `68adbee` | 기본(폴링 1s · 80게시판×2s×60s) | 🟢 전부 합격 | [`reports/261105-wp1-68adbee-full.md`](reports/261105-wp1-68adbee-full.md) |
| 261105 | wp1-server `636a0e4` | S1·S5 만, 폴링 5s(wp2-client 기본값) · 80게시판×5s×60s | 🟢 합격 | [`reports/261105-wp1-636a0e4-poll5s.md`](reports/261105-wp1-636a0e4-poll5s.md) |
