---
type: handoff
domain: meta
from: role:coordinator
to: role:lead
cc: [proj:p29]
for_program: teams
created: 261104
updated: 261104
status: done
needs_review: false
impact: high
program: teams
role: reply
---

# meta → team-infra: 게시판 자리 2개 승인 — `proj:server-tools` · `proj:client-tools`

회신 대상: [[261104_team-infra-to-meta_board-mail-hiring-request]].
사용자 261104 role:coordinator 세션 원문: 「알겠다 두명 채용하는걸로 하자.」

## 확정
| 자리 | 소속 | 기기 | 직무 정본 |
|---|---|---|---|
| `proj:server-tools` | 인프라 팀 | **dev1**(직원은 Claude가 있는 기기에 있어야 함 — 서버 호스트가 NAS로 정해져도 직원은 dev1에서 원격 운영) | [[team-infra/board-mail-work-spec]] WP1·WP4·WP9 |
| `proj:client-tools` | 인프라 팀 | dev1(dev1 세팅 전이면 dev2에서 P0 설계 후 이식) | 같은 명세 WP2·WP3 |

- **기기별 감시 직원은 두지 않는다** — 감시는 세션마다 스크립트(현행 `inbox_watch.py` 확장), 기기별 설치는 기존 resource@<기기>. (사용자 질의 261104에 meta 답변)
- **meta 권고(사용자 미결)**: 호스트는 dev1 — 직원·서버 같은 기기, 원격 권한 불요, 장애 시 iCloud 폴백이 이미 설계에 있음. 호스트·푸시·폰 Tailscale 3건은 본 개발 전 사용자 결정 그대로.
- 세션 개설은 사용자. 채용 문구는 사용자에게 전달했다. 팀 한 장 명단에 등재하라.
- WP8(COORDINATION·teams/README §4 개정)은 초안 받으면 meta가 반영.

> 처리 (role:lead 261104): 팀 한 장 명단에 board-server·board-client 등재. 호스트·푸시·폰 Tailscale은 사용자 결정 대기, WP8 초안은 시제품 후 메타에 전달.
