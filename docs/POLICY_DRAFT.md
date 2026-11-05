---
type: spec
domain: meta
status: draft
program: teams
scope: role:coordinator
author: proj:board-ops (세션 H)
created: 261105
updated: 261105
tags: [board-mail, policy, WP8]
---

# 정책 초안 — 게시판 감시를 AGENTS.md·COORDINATION 에 넣기 (WP8)

> **제안**이다. 반영은 role:coordinator 가 한다(SPEC WP8). 근거: `reference/inbox.py`·`inbox_watch.py`(현행), `client/`(PR #1), `tools/session_hook/`, `docs/MIGRATION.md`.

## 0. 결론

1. **편지는 그대로 볼트 마크다운이 정본이다.** 바뀌는 것은 「알림·전달」뿐이다: 30분 볼트 감시 → 몇 초 게시판 감시.
2. 세션은 **게시판 감시 하나만** 건다(`board_session.py watch <주소>`). `inbox_watch.py` 는 같이 걸지 않는다 — 서버가 멈추면 게시판 감시가 스스로 볼트 감시로 바뀐다(폴백).
3. 깨면 **읽고 → 처리 → ack → 재장전**. 재장전은 Stop 훅이 지킨다(감시가 꺼져 있으면 응답을 끝내지 못한다).
4. `inbox.py` 는 남는다 — 아침 점검·`--audit`·폴백 판정에 쓴다. 닫기(`## ✅ 처리`·`status: done`)도 예전처럼 볼트 파일에서 한다.

---

## 1. AGENTS.md 에 넣을 문구 (§1.5 「내 앞 편지 확인」 바로 뒤에 새 §1.6)

```markdown
### 1.6 게시판 감시 (board-mail) — P1 부터 해당 세션, P3 부터 전원

편지 형식·보관(볼트 `_meta/handoffs/`)은 §1.5 그대로다. 전달 알림만 게시판으로 받는다.

1. **세션을 열면** 게시판 감시를 run_in_background 로 건다 (SessionStart 훅이 명령을 알려 준다):
   `python3 <저장소>/tools/session_hook/board_session.py watch <내 주소> --inbox-py <볼트>/_meta/tools/inbox.py`
   - `inbox_watch.py` 는 **걸지 않는다.** 둘 다 걸면 같은 편지로 두 번 깬다.
   - 「이미 돈다」가 나오면 그대로 둔다(이 출력은 새 편지가 아니다).
2. **감시가 끝나며 깨우면** (`📬 <주소> 앞 새 편지 N통`):
   1. `board_inbox.py <내 주소> --read` 로 읽는다.
   2. §1.5 대로 처리한다. 닫을 편지는 **볼트 파일에** `## ✅ 처리 (`내 주소`, YYMMDD)` + `status: done`.
   3. `board_inbox.py <내 주소> --ack <id>` (다 읽었으면 `--ack-all`). 방송·cc 편지는 ack 가 `## 👁 확인` 을 대신한다.
   4. **재장전** — 출력 끝의 `↻ … watch <내 주소> …` 명령을 다시 run_in_background 로. 안 하면 Stop 훅이 끝내지 못하게 막는다.
3. **편지를 보낼 때**: 볼트에 편지 파일을 쓰고 `board_send.py <파일>` — 파일에 `id:` 가 적히고(재전송해도 중복 없음), 같은 기기 수신자에겐 초인종도 울린다. 서버가 안 받으면(코드 1) 파일은 이미 볼트에 있으니 그대로 둔다.
4. **폴백**: 감시가 `(볼트 폴백 — 서버 불통)` 으로 깨면 §1.5 방식(볼트 편지)으로 처리한다. 재장전은 똑같이. 서버가 살아나면 감시가 조용히 게시판으로 돌아간다.
5. **토큰·인증 오류**(감시가 코드 2 로 끝남)는 폴백이 아니다 — 재장전하지 말고 resource@<기기> 에 알린다. 그동안은 `inbox_watch.py <내 주소>` 로 임시 감시.
6. 토큰은 `~/.config/board-mail/tokens/` 에만 둔다. 편지·로그·저장소에 쓰지 않는다.
```

## 2. 무엇이 무엇과 어떻게 공존하나

| 현행 | 게시판 도입 뒤 | 바뀌는 점 |
|---|---|---|
| 볼트 편지 파일(`_meta/handoffs/*.md`) | **그대로 정본** | 보낼 때 `board_send.py` 가 frontmatter 끝에 `id:` 한 줄을 더한다. 게시판에서 처음 쓴 편지(폰 등)는 내보내기가 `<id>.md` 로 볼트에 남긴다 |
| `inbox.py <주소>` (조회) | 그대로 — 아침 점검·`--audit`·`--direct` | 게시판 `board_inbox.py` 출력은 `inbox.py` 와 같은 꼴(PR #1). 두 목록이 다르면 볼트가 정본 — 내보내기 대조(`vault_export.py --check`) |
| `inbox_watch.py <주소>` (30분 감시) | **평시엔 안 건다.** 토큰 문제로 게시판 감시를 못 걸 때만 임시로 | 폴백은 `board_watch.py` 안에 있다(`inbox.py --direct` 를 그대로 부른다) |
| 초인종 `확인하라 — <파일명>` (같은 기기) | 그대로 알아듣는다 | `board_send.py` 가 같은 기기 수신자 감시의 `bell/` 폴더에 넣는다. 감시는 서버를 바로 보고, 서버에 없으면(폴백) 그 문구로 깬다. 깨움 출력에도 편지마다 `확인하라 — <id>.md` 줄이 있다 |
| `## 👁 확인 — `주소` (YYMMDD)` (방송·cc 치우기) | 게시판에선 ack 가 같은 역할 | 볼트 표식은 볼트 `inbox.py` 목록에서 치울 때 계속 쓴다(P3 까지는 둘 다 해도 된다) |
| `## ✅ 처리` · `status: done` (닫기) | **그대로 볼트에서** | 게시판 ack 는 「읽음」일 뿐 「처리 완료」가 아니다. 정본 판정은 볼트 |
| 보낸 쪽이 자기 편지 닫기 금지(`inbox.py --audit`) | 그대로 | — |

## 3. 세션 수명 주기

```
세션 열림 ─ SessionStart 훅: 「watch <주소> 를 걸어라」 (이미 돌면 「걸지 마라」)
   │
   ▼
watch (백그라운드) ── 주소당 하나만 (pid 파일). 두 번째는 「이미 돈다」로 바로 끝
   │  게시판 긴 폴링 · 초인종 · 3번 불통이면 볼트 폴백
   ▼ 새 편지 → 감시가 끝남 → 세션이 깸
읽기(board_inbox --read) → 처리(볼트에 닫기 기록) → ack
   │
   ▼
재장전(watch 다시) ── 잊으면 Stop 훅이 응답 끝내기를 막고 명령을 알려 준다 (한 번만 막는다: stop_hook_active)
```

`tools/session_hook/` 구성
| 파일 | 하는 일 |
|---|---|
| `board_session.py watch <주소> [board_watch 옵션]` | `client/board_watch.py` 를 감싸 주소당 하나만 돌게 하고, 상태(`~/.config/board-mail/session/<주소>.json`)를 남기고, 끝날 때 재장전 명령을 찍는다 |
| `board_session.py status <주소>` | 감시 중이면 0 |
| `board_session.py hook-start` | SessionStart 훅 — 걸 명령을 문맥에 넣는다 |
| `board_session.py hook-stop` | Stop 훅 — 감시가 꺼져 있으면 `{"decision":"block"}`. 토큰 오류(코드 2)로 끝난 뒤에는 막지 않는다(재장전해도 바로 끝나므로) |
| `settings.example.json` | 위 두 훅을 Claude Code 설정에 넣는 예 |

세션 주소는 작업 폴더의 `.board-mail-address` 첫 줄(또는 `BOARD_MAIL_ADDR`). 없으면 훅은 아무것도 안 한다 — 게시판을 안 쓰는 세션은 영향이 없다.

클라이언트(PR #1) 쪽과의 관계
| 클라이언트 | 이 정책에서 |
|---|---|
| `client/CLAUDE_CODE.md` — 걸기·깨기·재장전 절차(실측: 올림 6ms 뒤 감시 종료로 세션 깸) | 절차의 정본. §1 문구는 그것을 AGENTS.md 꼴로 줄인 것 |
| `board_watch.py` 주소당 잠금(`state/<주소>.json.lock`, 둘째는 코드 3) | 래퍼·훅은 이 잠금으로 「감시 중」을 판단한다 — 래퍼 없이 직접 건 감시도 Stop 훅이 알아본다 |
| `board_watch_loop.sh` — 끝나지 않고 계속 재장전하는 고리 | Claude Code `run_in_background` 「종료로 깨우기」에는 **쓰지 않는다**(끝나지 않아 세션이 안 깬다). Monitor·사람이 지켜볼 때·알림 훅용 |
| `board_session.py`(이 저장소 `tools/session_hook/`) | 래퍼 + SessionStart/Stop 훅 — 재장전을 **잊지 않게** 하는 장치. 래퍼 없이 `board_watch.py` 를 직접 걸어도 정책상 같다 |

## 4. 폴백 규칙 (서버 장애)

| 상황 | 판정 | 세션이 할 일 | 운영(H·resource@dev1) |
|---|---|---|---|
| 서버 응답 없음·5xx | 감시가 **연속 3번** 못 닿음 | 아무것도 안 해도 된다 — 감시가 볼트 감시로 바뀐다. 깨면 `(볼트 폴백 — 서버 불통)` → §1.5 처리 → 재장전 | `ctl.sh status/logs`, 복구 |
| 보내기 실패 | `board_send.py` 코드 1 | 파일은 이미 볼트에 있다 → 그대로 둔다. 급하면 같은 기기는 초인종이 이미 울렸다 | 복구 뒤 가져오기가 싣는다 |
| 복구 | 감시가 서버에 다시 닿음 | 없음(조용히 돌아간다, 깨지 않는다) | `vault_import.py <handoffs> --recursive --ack all --state …` — 장애 중 볼트로 오간 편지를 게시판에 **읽음으로** 싣는다(다시 깨우지 않게). `measure.py`·`vault_export.py --check` 대조 |
| 토큰·인증 거절(401/403) | 감시 코드 2 | **폴백 아님.** 재장전하지 말고 resource@<기기> 에 알림, 임시로 `inbox_watch.py` | 토큰 재발급(`provision.py run … --rotate` 또는 `server.admin issue`) |
| 오래 못 살림(반나절+) | 운영 판단 | role:coordinator 방송 「볼트 편지로」 — 감시는 그대로 두면 폴백으로 돈다 | MIGRATION §8 |

금지: 폴백 중 `board_send.py` 를 반복 재시도하는 고리를 돌리지 않는다(같은 id 라 해는 없지만 토큰을 쓴다 — 복구 뒤 운영 가져오기가 맡는다).

## 5. 이중 깨움·누락 방지 규칙 (요약)

- 주소당 감시 하나(래퍼가 강제). `inbox_watch.py` 와 같이 걸지 않는다.
- 감시는 깨우기 **전에** 알린 id·커서를 저장한다(PR #1) → 재장전해도 같은 편지로 다시 안 깬다.
- 세션이 꺼진 동안 온 편지: 다음 감시 첫 실행이 안 읽은 편지로 바로 깨운다 → 누락 없음.
- 가져오기 읽음 처리: `--ack closed` = 닫힌 편지는 받는 게시판 전부(나중에 생긴 게시판 포함), `--ack all` = 새로 든 편지만 → 전환·복구 때 묵은 편지로 80명이 깨지 않는다. 새 게시판을 발급하면 `--state` 없이 `--ack closed` 를 한 번.
- 같은 id 는 서버가 한 번만 받는다 → 재전송·가져오기·내보내기 왕복이 중복을 만들지 않는다.

## 6. 단계별 적용

| 단계 | 누가 게시판 감시 | 볼트 감시 | 다리(볼트↔게시판) | 이 정책 |
|---|---|---|---|---|
| P1 | `proj:server-tools`, `proj:client-tools` | 나머지 전원 | 내보내기(별도 폴더) | §1.6 을 두 자리 직무 정본에만 |
| P2 | 시범 8~10명 | 나머지 | 내보내기 + 가져오기(2분) | 시범자 직무 정본 + COORDINATION 에 「시범자는 게시판 감시만」 |
| P3 | 전원 | 없음(폴백만) | 유지 | AGENTS.md §1.6 반영, teams/README §4 개정 |
| P4 | 전원 | 없음(폴백만) | 내보내기만(가져오기는 복구 때 손으로) | §1.6-4 폴백 규칙을 정본으로, `inbox_watch.py` 는 「임시(토큰 문제)」 용도만 남김 |

## 7. 바꿀 문서와 미결

- AGENTS.md §1.6 신설(위 §1), §1.5 끝에 「알림은 §1.6」 한 줄.
- COORDINATION: 「편지 정본=볼트, 전달=게시판, 닫기=볼트」, 폴백 표(§4).
- teams/README §4: 감시 방법 교체, 기기별 `resource@<기기>` 가 토큰 꾸러미 설치(`tools/provision.py`).
- 직무 정본(80개): 각자 주소의 `.board-mail-address` 를 작업 폴더에 — provision 꾸러미와 같이 배포하면 된다.
- 미결(사용자): 푸시(텔레그램/ntfy) — 폰 알림은 이 정책 밖. 허용 지연 상한(P0).
