# 이전 절차 — iCloud 볼트 편지 → 게시판 (P0~P4)

작성: 세션 H(이전·운영). 근거: `reference/SPEC.md` 「단계별 진입·종료 조건」·WP4·WP6·WP7·WP9, `API.md` v0, PR #3(서버)·#1(클라이언트)·#2(폰 웹).
이 문서는 **절차 제안**이다. 판정(통과/롤백)은 각 단계 끝의 판정 기록으로 사용자·`role:lead` 가 한다. 기능성 우선 — 보안 강화 절차는 넣지 않았다(WP5: 비밀 값 금지·마스킹만).

## 0. 한눈에

| 단계 | 범위 | 전달 경로 | 볼트 편지 역할 | 되돌리기 |
|---|---|---|---|---|
| P0 설계 확정 | 문서 | 볼트 | 전달 + 정본 | 해당 없음 |
| P1 시제품 | 2세션(`proj:server-tools`·`proj:client-tools`) + 폰 | 게시판(2세션), 볼트(나머지) | 전달 + 정본 | 2세션 감시를 `inbox_watch.py` 로 |
| P2 시범 | 8~10명, 기기 2대 이상 | 게시판(시범), 다리로 볼트와 연결 | 전달 + 정본 | 시범자 감시를 볼트로, 다리 유지 |
| P3 전환 | 80명 전원 | 게시판 | 사본 + 정본 + 폴백 | 직전 통과 범위(P2)로 축소 |
| P4 기록·폴백 전용 | 전원 | 게시판 | **기록 정본·폴백만** | P3 상태(다리 다시 켬) |

변하지 않는 원칙
1. **편지 정본은 볼트.** 게시판 편지는 `tools/vault_export.py` 로 같은 id 의 `.md` 가 볼트에 남는다. 볼트 쪽에서 처리 기록(`## ✅ 처리`, `## 👁 확인`)을 덧붙인 파일은 내보내기가 덮지 않는다(「다름」으로 보고).
2. **공통 id.** 볼트 편지 id = frontmatter `id:` 또는 파일 이름(확장자 뺀 것). 게시판 출신 = `YYMMDD-HHMMSS_<from>_<6자리>`(`<id>.md`). 같은 id 는 서버가 한 번만 받는다 → 가져오기·내보내기·재전송을 몇 번 해도 중복이 없다. 볼트→게시판→볼트, 게시판→볼트→게시판 둘 다 돌지 않는다(시험 `tests/roundtrip/`).
3. **한 세션 = 한 감시.** 게시판 감시(`client/board_watch.py`)를 거는 세션은 `inbox_watch.py` 를 같이 걸지 않는다(이중 깨움). 서버 불통 때 볼트 폴백은 `board_watch.py` 가 스스로 한다.
4. **ack 는 게시판마다.** 「읽음」은 수신 게시판 단위다. 볼트의 `status: done` 은 게시판에 자동 반영되지 않는다 — 가져오기 `--ack closed` 로 맞춘다(닫힌 편지는 이미 있던 것도, 나중에 생긴 게시판에서도 읽음이 된다). **새 게시판(토큰)을 발급한 뒤에는 `--state` 없이 `vault_import.py <handoffs> --recursive --ack closed` 를 한 번** — 다리의 `--state` 는 바뀐 파일만 읽어서, 예전 닫힌 방송이 새 게시판에서 안 읽음으로 남는다(리허설에서 찾음).

역할: **H** 이전·운영(이 문서·`tools/`·`deploy/`), **A** 서버(`server/`), **B** 클라이언트(`client/`), **C** 폰 웹(`web/`), **D** 공통 측정(`tests/e2e/`), **resource@<기기>** 기기별 설치, **role:lead** 단계 판정 제안, **사용자** 결정·승인, **role:coordinator** 정책(WP8) 반영.

## 1. 공통 측정 — 모든 단계에서 같은 방법

| 항목 | 방법 | 기준(제안, P0 에서 확정) |
|---|---|---|
| 전달 지연 중앙값/최대 | `python3 tools/measure.py --since-time <단계 시작>` — 편지 `created_at` → 수신 게시판 `acked_at` (서버 시계) | 중앙값 ≤ 30초, 최대 ≤ 5분 (세션이 일하는 중이면 처리 뒤 ack 이므로 「깨움 지연」은 D 의 계측으로 따로) |
| 누락 0 | `measure.py` 「누락 후보」(10분 넘게 미확인) 를 하나씩 확인 + `vault_export.py <볼트> --check` 의 `∅ 없음` 0 | 설명 안 되는 누락 0 |
| 중복 0 | 같은 id 는 구조상 0. `measure.py` 「의심 중복」(내용 같고 id 다름) 0, 클라이언트 이중 깨움 0 (D 계측) | 0 |
| 재시작 복구 | `ctl.sh restart` 중에 보낸 편지가 재시작 뒤 수신·ack 됨, 커서 이어짐 | 100% |
| 백업 복원 | `server.backup restore` 뒤 복원 시점까지의 편지·ack 그대로, 이후분은 재전송/가져오기로 메움 | 대조 불일치 0 |
| 사본 대조 | `vault_export.py <사본 폴더> --check` → `다름`·`없음` 0 (다름은 볼트 쪽 처리 기록이면 정상 — 목록을 판정 기록에 붙인다) | 설명 안 되는 것 0 |

판정 기록(단계마다 한 장, 볼트 `_meta/handoffs/` 에 `role:lead` → `user` 편지로):
```
단계: P1 · 기간: 261106 09:00 ~ 261107 18:00 · 범위: proj:server-tools, proj:client-tools, user
measure: 편지 N · 지연 중앙값 s · 최대 s · 누락 후보 n(설명) · 의심 중복 n
재시작 훈련: 시각·결과 · 백업 복원 훈련: 시각·결과 · 사본 대조: 같음/다름/없음
판정: 통과 / 연장 / 롤백 — 근거
```

## 2. P0 — 설계 확정

진입: SPEC 채택안, 현행 흐름(`inbox.py`·`inbox_watch.py`) 확보. (충족)

절차
1. 사용자 결정 4건을 받는다 — 호스트(**dev1** 권고 / NAS), 신규 자리(승인됨 261104), 푸시(텔레그램 / ntfy / 보류), 폰 Tailscale 가입.
2. 계약 동결: `API.md` v0(PR #3 상세 포함), 편지 id 규칙, 주소 규칙(§6), 포트 **8787**, 서버 주소 `http://dev1:8787`(또는 serve 방식 `https://dev1.<tailnet>.example.invalid`).
3. 허용 지연 상한·판정 시점을 §1 표로 확정(제안값을 고치거나 그대로).
4. 볼트 편지 형식 대조: 실제 `_meta/handoffs/` 에 대해 **계획만** 돌려 본다(서버 없이 된다):
   ```bash
   python3 tools/vault_import.py ~/vault/_meta/handoffs --recursive --dry-run --report p0-plan.json
   ```
   `원문 보존` 비율·`건너뜀`(frontmatter 없음)·게시판 배정표를 보고, 이상한 주소(오타·옛 이름)를 §6 명단 작업에 넘긴다.
5. 명단 초안: `python3 tools/provision.py roster --from-vault ~/vault/_meta/handoffs > roster.csv` → 팀 명단과 맞춰 `team`·`device`·`stage` 를 채운다(§6).

점검표
- [ ] 호스트·푸시·폰 Tailscale 결정 기록
- [ ] API v0·id·주소·포트 동결(바꾸면 API.md 와 이 문서를 같이 고친다)
- [ ] 허용 지연·판정 시점 확정
- [ ] `--dry-run` 결과에서 자기검증 실패 0, 건너뜀 목록 확인
- [ ] `roster.csv` 초안(80행 안팎), P1·P2 대상 표시

롤백: 없음(문서 단계).

## 3. P1 — 시제품: 2세션 + 폰

진입: P0 종료, PR #3·#1·#2 가 dev1 에서 돈다, 마스킹·기본 인증 준비.

절차 (dev1 에서, H + resource@dev1)
1. 설치 — `deploy/README.md` §1:
   ```bash
   cd ~/board-mail && bash deploy/macos/install.sh
   ```
   폰을 PWA 로 쓰려면 `--bind serve`(HTTPS). 확인: `bash deploy/macos/ctl.sh status`, `lsof -nP -iTCP:8787 -sTCP:LISTEN` 이 100.x(또는 127.0.0.1)만.
2. 토큰 — 관리자 1(폰), 관리자 1(가져오기·내보내기 작업용, `~/.config/board-mail/admin_token` 0600), 게시판 2:
   ```bash
   cd ~/board-mail && export BOARD_MAIL_DB="$HOME/Library/Application Support/board-mail/board-mail.sqlite3"
   ```
   ```bash
   python3 -m server.admin issue --admin --label phone
   ```
   ```bash
   python3 -m server.admin issue --admin --label dev1-jobs
   ```
   ```bash
   python3 tools/provision.py run roster.csv --stage P1 --out ~/board-mail-tokens --url http://dev1:8787 --verify http://dev1:8787
   ```
   `~/board-mail-tokens/devices/dev1/install.sh` 를 돌리고 폴더를 지운다.
3. 두 세션의 열린 편지만 게시판에 싣기(읽음 상태는 볼트에 맞춤):
   ```bash
   python3 tools/vault_import.py ~/vault/_meta/handoffs --recursive --status open --report p1-import.json
   ```
4. 사본 작업 켜기 — 게시판 출신 편지를 볼트에(시범 중엔 별도 폴더로 시작해 형식을 본다):
   ```bash
   bash deploy/macos/install.sh --export-dir ~/vault/_meta/handoffs-board
   ```
5. 두 세션에서 감시 교체 — `inbox_watch.py` 를 내리고 `client/README.md` 「세션 흐름」대로 `board_watch.py <주소> --inbox-py …/inbox.py` 를 백그라운드로. 사용법은 `docs/USER_GUIDE.md` §2.
6. 폰: Tailscale 켜고 `http://dev1:8787/web/`(또는 serve 주소) → 관리자 토큰 → 홈 화면에 추가. `docs/USER_GUIDE.md` §1.
7. 시험 시나리오(D 와 같이) — 최소:
   - 세션↔세션 20통, 폰→세션 5통, 세션→폰(`to: user`) 5통, 방송 1통.
   - 재시작 훈련: 편지를 보내는 중에 `ctl.sh restart`.
   - 백업 복원 훈련: `ctl.sh backup` → 편지 2통 더 → `ctl.sh stop` → `server.backup restore <방금 백업>` → `ctl.sh start` → 사라진 2통을 발신 쪽 재전송(같은 id)으로 메움.
   - 폴백 훈련: `ctl.sh stop` 5분 — 두 세션이 볼트 폴백으로 깨는지, 그동안 볼트 편지로 보낸 것을 복구 뒤 `vault_import.py … --recursive --ack all --state …` 로 게시판에 메움(이미 볼트로 전달됐으니 읽음).
8. 측정·대조 → 판정 기록.

점검표
- [ ] launchd 4종 `status` 정상, 재부팅 한 번 뒤에도 자동으로 뜸(Tailscale 늦게 떠도)
- [ ] 2세션 깨움 → 처리 → 재장전, 이중 깨움 0
- [ ] 폰 조회·쓰기·ack, 오프라인 대기열 → 재연결 전송
- [ ] `measure.py` 기준 충족, 누락 후보 설명됨
- [ ] 재시작·백업 복원·폴백 훈련 기록
- [ ] `vault_export.py ~/vault/_meta/handoffs-board --check` 다름·없음 0
- [ ] 로그 회전 동작(`~/Library/Logs/board-mail/*.gz` 또는 크기 작게 `--log-max` 로 시험)

롤백 (어느 때든, 5분)
1. 두 세션: `board_watch.py` 내리고 `inbox_watch.py <주소>` 다시 건다.
2. 게시판에만 있는 편지 회수: **볼트 폴더로 바로** 한 번 내보낸다 — `python3 tools/vault_export.py ~/vault/_meta/handoffs`. 내보내기는 이미 있는 파일을 덮지 않고(「다름」으로만 보고), 같은 id 가 다른 이름으로 있으면(가져온 편지·`board_send` 원본·`archive/` 로 옮긴 것) 쓰지 않으므로 **게시판에서만 쓴 편지(폰 등)만 `<id>.md` 로 새로 생긴다**. `handoffs-board/` 의 파일을 `_meta/handoffs/` 로 옮기지 않는다 — 가져온 편지는 원래 이름 그대로라 그 뒤 닫거나 고친 원본을 덮는다.
3. 서버는 켜 둔 채로 둬도 된다(다음 시도). 내리려면 `bash deploy/macos/install.sh --uninstall`(데이터 남음).

## 4. P2 — 시범: 8~10명

진입: P1 통과, WP6 설치 순서 dev1 → dev2(→ dev3), 정책 초안(WP8) — 시범자 목록과 「시범자는 게시판 감시만」 규칙.

시범자 고르기: 편지를 많이 주고받는 짝을 넣는다(`p0-plan.json` 의 게시판 배정표에서 to/cc 가 많은 주소), 기기 2대 이상(dev1·dev2 필수, 가능하면 win 1명 — Windows 감시 확인), 방송을 보내는 자리 1(role:coordinator 등).

절차
1. `roster.csv` 에서 시범자 `stage` 를 P2 로 → 발급:
   ```bash
   python3 tools/provision.py check roster.csv --stage P2
   ```
   ```bash
   python3 tools/provision.py run roster.csv --stage P2 --out ~/board-mail-tokens --url http://dev1:8787 --verify http://dev1:8787
   ```
   기기별 폴더(`devices/dev2/`, `devices/win/` …)를 그 기기로 옮겨 `sh install.sh` (Windows 는 그 폴더의 `.config` 를 `%USERPROFILE%` 에 복사). 옮긴 뒤 지운다.
   새 게시판이 생겼으니 `--state` 없이 `python3 tools/vault_import.py ~/vault/_meta/handoffs --recursive --ack closed` 를 한 번(예전 닫힌 방송으로 시범자가 깨지 않게).
2. 각 기기(resource@<기기>): 저장소 pull, `python3 client/board_watch.py <주소> --once` 로 연결 확인.
3. **볼트 ↔ 게시판 다리** (시범자 아닌 70명은 아직 볼트로 쓴다):
   ```bash
   bash deploy/macos/install.sh --export-dir ~/vault/_meta/handoffs --import-dir ~/vault/_meta/handoffs
   ```
   - 내보내기(5분): 시범자가 게시판에 쓴 편지 → 볼트 `_meta/handoffs/<id>.md` → 비시범자 `inbox.py` 가 본다.
   - 가져오기(2분, 바뀐 파일만, `--ack closed`): 비시범자가 볼트에 쓴 편지 → 게시판 → 시범자 `board_watch` 가 깬다.
   - 돌지 않는다: 내보낸 파일은 id 가 같아 다시 가져와도 중복, 가져온 편지는 원본과 바이트가 같아 다시 내보내도 「같음」.
   - iCloud 동기화 지연은 남는다(비시범자 쪽). dev1 의 볼트가 iCloud 와 늘 동기화되도록 「최적화」 끄기(Mac 저장 공간 최적화 해제).
4. 시범자 세션 감시 교체(§3-5 와 같음). 비시범자는 그대로.
5. 장애 훈련(WP9) 1회 이상: 서버 30분 중지 → 폴백 → 복구 → 다리가 그사이 볼트 편지를 싣는지(`import.log`) → `measure.py`·`--check` 대조.
6. 부하 측정: 시범 10명 감시 간격·`wait=` 긴 폴링 사용 여부별 요청 수(`server.log` 줄 수/분)를 재서 80명으로 곱해 본다.

점검표
- [ ] 기기 간(dev1↔dev2, ↔win) 전달 지연 기준 충족
- [ ] 다리: 볼트 출신 → 시범자 깨움, 시범자 → 볼트 사본 → 비시범자 `inbox.py` 에 보임
- [ ] 이중 깨움 0(시범자가 `inbox_watch.py` 를 같이 걸지 않았는지)
- [ ] 장애 훈련: 미처리 편지 회수, 대조 불일치 0
- [ ] 80명 환산 부하가 감당되는지(요청/초, CPU) — 아니면 감시 간격 조정
- [ ] 정책 초안(WP8)에 시범 규칙 반영

롤백
1. 시범자 전원 `inbox_watch.py` 로 복귀(게시판 감시 내림). 다리(export·import)는 **켜 둔다** — 게시판에 남은 편지가 볼트로 계속 나간다.
2. 다 나갔는지 `vault_export.py ~/vault/_meta/handoffs --check` 로 확인 → `없음` 0 이면 다리 내림(`install.sh` 를 옵션 없이 다시 돌리면 export·import 가 빠진다 — 아래 주의).
3. P1 범위(2세션)로 줄여 계속하거나 P1 판정으로 돌아간다.

> 주의: `install.sh` 는 준 옵션으로 깔 목록을 정한다. 다리를 빼려면 `--uninstall` 뒤 원하는 옵션으로 다시 깔거나, `launchctl bootout gui/$(id -u)/com.board-mail.import` 처럼 하나만 내린다.

## 5. P3 — 80명 전환

진입: P2 통과, 전원 주소·기기 배정 완료(§6), 정책 개정안(WP8) 승인, 전환일·시각 공지.

전환 전날
1. `provision.py check roster.csv` → 「없음 0」이 될 때까지 `provision.py run roster.csv --stage P3 --out … --verify …`. 기기별 꾸러미 배포(resource@dev1·dev2·dev3·win). 각 기기에서 `board_watch.py <주소> --once` 표본 확인.
2. 볼트 전체 가져오기(닫힌 편지는 읽음으로) — 다리가 이미 돌고 있으면 이미 대부분 들어 있다:
   ```bash
   python3 tools/vault_import.py ~/vault/_meta/handoffs --recursive --ack closed+broadcast --report p3-import.json
   # closed+broadcast: 닫힌 편지 + 열린 방송(to: all)도 읽음 — 볼트 방송은 열린 채 남기 쉬워, closed 만 쓰면 80명이 묵은 방송 100여 통으로 깬다(통합 F 리허설 실측: 게시판당 안 읽음 중앙값 134 중 70%가 방송)
   ```
   `열린 편지`는 받는 게시판에 「안 읽음」으로 남는다 → 전환 뒤 세션들이 회수한다(누락 방지).
3. 백업 한 번(`ctl.sh backup`), 사본 대조(`--check`).

전환 당일 (권장 순서 — 기기 하나씩, 기기 안에서는 한꺼번에)
1. `role:coordinator` 방송(볼트·게시판 둘 다): 「HH:MM 부터 게시판 감시로 바꾼다. 처리 중인 편지는 그대로 볼트에서 닫는다.」
2. 기기마다 각 세션: `inbox_watch.py` 내림 → `board_watch.py <주소> --inbox-py …` 건다.
   - 첫 실행은 서버에 남은 안 읽은 편지로 바로 깬다 — 2번의 `--ack closed` 덕에 **열린 편지만** 남아 있다. 볼트에서 이미 본 열린 편지로 한 번 더 깨는 것이 싫으면 `--baseline` 으로 시작하고 `board_inbox.py <주소>` 로 열린 목록을 한 번 확인한다(누락 없음 — 안 읽음 상태는 그대로).
3. 보내기: 세션은 `client/board_send.py <편지.md>` (볼트에 파일을 쓰고 그 파일을 올린다 — id 를 파일에 적어 사본과 이어진다).
4. 다리는 **P3 내내 켜 둔다**(아직 볼트에 직접 쓰는 세션·사람이 있을 수 있다).
5. 전환 뒤 1시간·당일 저녁·다음 날 `measure.py`, `vault_export.py --check`.

점검표
- [ ] 80/80 주소 토큰·기기 설치(`provision.py check` 없음 0)
- [ ] 세션별 첫 깨움·재장전 확인(기기별 표본 3개 이상)
- [ ] 전원 범위 `measure.py` 기준 충족, 누락 후보 설명됨
- [ ] 미처리 편지(열린 편지) 게시판 미확인 수 = 볼트 열린 편지 수(±처리 중)
- [ ] 사본 불일치 0(다름은 볼트 처리 기록뿐)
- [ ] 부하: 서버 CPU·응답 시간 정상(`server.log`), 필요하면 감시 간격 조정

롤백 — 직전 통과 범위(P2 시범자)로 축소
1. `role:coordinator` 방송: 「게시판 감시 중지, `inbox_watch.py` 로」.
2. 비시범자 세션: `board_watch.py` 내리고 `inbox_watch.py`. 시범자는 그대로 둘 수 있다.
3. 다리 유지 → 게시판에만 있는 편지가 볼트로 나간다. `--check` 없음 0 확인.
4. 원인(부하·기기·감시) 고친 뒤 P3 재시도 일정.

## 6. 직원 80명 주소 배정

### 6.1 주소 규칙
- 형식 `<종류>:<이름>` — `role:` 상설 직무(팀장·데스크·기기 자원 등, 예 `role:coordinator`, `role:lead`, `role:resource-dev1`), `proj:` 프로젝트 자리(예 `proj:server-tools`). 이름은 영소문자·숫자·`-`. **볼트 편지에 이미 쓰는 주소를 그대로 쓴다**(바꾸면 옛 편지의 to/cc 가 엉뚱한 곳으로 간다).
- 한 직원(세션) = 한 주소 = 한 게시판 = 한 토큰. 한 기기에 세션 여럿이면 토큰 파일도 여럿(`~/.config/board-mail/tokens/<주소 url형>`).
- 사용자(폰) = `user`, 관리자 토큰으로만. 방송 = `to: all`.
- 접두어 없는 이름(`to: team-infra`)은 계속 받는다(같은 이름의 `role:`/`proj:` 게시판 모두). 새 편지에는 접두어를 쓴다.
- `@` 는 주소 이름에 쓸 수 있지만(`resource@dev1` 꼴) 볼트 관례상 `role:resource-dev1` 처럼 쓰기를 권한다 — 실제 볼트 표기를 따른다.

### 6.2 명단(`roster.csv`) 만들기
1. 초안: `python3 tools/provision.py roster --from-vault ~/vault/_meta/handoffs > roster.csv` — 볼트 편지 from/to/cc/assignee 에 나온 주소와 편지 수. 형식 예: `tools/roster.sample.csv`(합성 80명).
2. 팀 명단(teams/README 「한 장 명단」)과 맞춘다: 없는 직원 추가, 오타·옛 이름 정리(옛 이름은 `# 옛 이름: …` 주석으로 남기고 새 주소 한 줄).
3. `device` = 그 세션이 도는 기기(dev1·dev2·dev3·win). `label` = 사람이 알아볼 이름. `stage` = P1/P2/P3.
4. `provision.py check roster.csv` 로 확인: 팀·기기별 인원, 토큰 없음 목록. 명단은 볼트(`_meta/board-mail/roster.csv`)에 정본으로 둔다 — **토큰은 넣지 않는다**(파일에 토큰 칸이 없다).

### 6.3 발급·배포
```bash
python3 tools/provision.py run roster.csv --stage P3 --out ~/board-mail-tokens --url http://dev1:8787 --verify http://dev1:8787
```
- 이미 토큰이 있는 주소는 건너뛴다(다시 돌려도 안전). `--only-device dev2` 로 기기 하나만.
- `~/board-mail-tokens/devices/<기기>/` 를 그 기기로 옮긴다(AirDrop·USB·Tailscale `tailscale file cp` — 볼트·편지·채팅에는 올리지 않는다) → `sh install.sh` → 폴더 삭제.
- `manifest.csv` 는 주소·팀·기기·토큰 id·결과만 있다(원문 없음). 볼트 명단 옆에 둔다. 직원 한 명분은 `staff/<주소url>/.config/…`(그 사람 집 폴더에 그대로 푼다), 기기 한 대분은 `devices/<기기>/`.

### 6.4 바뀔 때
| 일 | 절차 |
|---|---|
| 새 직원 | 명단에 한 줄 → `provision.py run`(그 주소만 새로) → 기기에 토큰 → `vault_import.py <handoffs> --recursive --ack closed`(`--state` 없이) 한 번 — 예전 닫힌 방송으로 첫 감시가 깨지 않게 |
| 기기 이동 | 명단 `device` 고침 → 옛 기기의 토큰 파일을 새 기기로 옮김(토큰은 주소에 묶이지 기기에 묶이지 않는다) |
| 토큰 교체·분실 | `provision.py run roster.csv --rotate --only-device <기기> --out …` 또는 `python3 -m server.admin issue <주소>` → 기기 설정 → `python3 -m server.admin list` 에서 옛 id `revoke` |
| 퇴사·자리 없앰 | 명단에서 지움 → 그 주소 토큰 `revoke`. 게시판의 옛 편지는 남는다(정본은 볼트) |
| 주소 이름 바꿈 | 새 주소 발급, 옛 주소 토큰은 한동안 유지해 옛 주소 앞 편지도 본다 → 공지 뒤 revoke |

## 7. P4 — 볼트 편지는 기록·폴백 전용

진입: P3 통과(전원 범위 기준 충족 기간 — P0 에서 정한 판정 시점), 폴백 복귀 절차 훈련 1회.

절차
1. 정책 개정(WP8, role:coordinator): 평시 전달은 게시판. 볼트 `_meta/handoffs/` 는 **기록 정본**(내보내기가 채움)과 **폴백 경로**(서버 불통 때). 세션이 볼트에 직접 편지를 쓰는 것은 폴백 때만.
2. 다리 줄이기: 내보내기(export)는 상시 유지. 가져오기(import)는 평시에 끄고(`launchctl bootout gui/$(id -u)/com.board-mail.import`), **장애 복구 때만** 손으로:
   ```bash
   python3 tools/vault_import.py ~/vault/_meta/handoffs --recursive --ack all --state ~/Library/Application\ Support/board-mail/import-state.json
   ```
   (`--ack all`: 장애 중 볼트로 이미 전달된 편지라 다시 깨우지 않는다. `--state` 덕에 그동안 바뀐 파일만 읽는다.)
   단, 가져오기를 끈 동안에도 볼트 처리 기록은 볼트에만 남는다 — 게시판의 ack 와 다를 수 있다(정본은 볼트).
3. `inbox_watch.py` 는 쓰지 않는다(`board_watch.py` 폴백이 `inbox.py` 를 대신 쓴다). `inbox.py` 는 아침 점검·감사(`--audit`)용으로 남는다.
4. 정기 점검(주 1회, H 또는 resource@dev1): `ctl.sh status`, 백업 목록(`python3 -m server.backup list`), `vault_export.py ~/vault/_meta/handoffs --check`, `measure.py --since-time <지난주>`.
5. 분기 1회 장애 훈련(WP9): 서버 중지 → 폴백 → 복구 → 가져오기 `--ack all` → 대조.

점검표
- [ ] 정책 개정 반영(COORDINATION·teams/README §4)
- [ ] 내보내기 상시, 가져오기 평시 끔
- [ ] 폴백 훈련 기록, 복구 대조 불일치 0
- [ ] 정기 점검 일정 등록

롤백: P3 상태로 — 가져오기 다시 켬(`install.sh --export-dir … --import-dir …`), 정책을 「볼트 직접 쓰기 허용」으로 되돌림.

## 8. 장애 시 (어느 단계든)

| 증상 | 할 일 |
|---|---|
| 서버 응답 없음 | `ctl.sh status` → `ctl.sh logs`. 저절로 다시 뜨는지 30초 본다(KeepAlive). Tailscale 문제면 `tailscale status`. |
| 오래 못 살림 | 공지: 「볼트 편지로」. 세션 감시는 스스로 볼트 폴백(`board_watch.py`). 보내기는 `board_send.py` 가 실패를 알리면 볼트 파일로 둔다. |
| 복구 뒤 | `ctl.sh health` → 가져오기 `--ack all --state …` → `measure.py`·`--check` → 판정 기록에 사건 한 줄. |
| DB 깨짐 | `ctl.sh stop` → `python3 -m server.backup list` → 최근 것 `verify` → `restore` → `ctl.sh start` → 백업 이후분은 가져오기(볼트 사본)·발신 재전송(같은 id)으로 메움. |
| 호스트 교체 | `deploy/nas/README.md` 「dev1 ↔ NAS 옮기기」. |

## 토큰 발급 절차에 붙는 한 줄 — 끊김 탐지 정식 명단 (261112)

`client/watch_guard.py`(끊김 탐지기)는 `~/.config/board-mail/roster.csv`(`address,device`)를 정식 명단으로 본다.
- **발급할 때**: `provision.py run … --guard-roster ~/.config/board-mail/roster.csv` 를 붙인다(환경변수 `BOARD_MAIL_GUARD_ROSTER` 도 된다). 새로 발급·교체한 주소만 한 줄씩 보태고, 이미 있으면 건너뛴다.
- **폐기할 때**: 토큰을 폐기하면 그 주소의 줄을 이 파일에서 **손으로 지운다**(안 지우면 탐지기가 「끊김」으로 편지를 보낸다).
- 발급은 반드시 **실서버 DB**로(`provision.py --db "~/Library/Application Support/board-mail/board-mail.sqlite3" run …`). 빠뜨리면 개발용 DB 에 발급돼 실서버에서 통하지 않는다.
