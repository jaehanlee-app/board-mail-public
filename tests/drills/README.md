# tests/drills — 장애 훈련 (세션 G)

서버 프로세스를 실제로 죽이고(SIGKILL) 다시 띄우고, 백업에서 복원하고, 망을 느리게 만들면서 **누락 0 · 중복 0** 을 확인한다. 결과는 `results/<시각>/drills.md`(git 제외)에 남고, 정리본은 `docs/LOAD_RESULTS.md` 2절에 있다.

```bash
python3 tests/drills/run_drills.py
```

```bash
python3 tests/drills/run_drills.py kill_restart backup_restore
```

| 훈련 | 확인하는 것 |
|---|---|
| `kill_restart` | 쓰기·감시가 도는 중에 SIGKILL ×3. 발신은 같은 id 로 재시도하고 감시는 자기 커서로 이어 받는다 → 모든 수신 게시판이 정확히 한 번 받는다 |
| `kill_mid_write` | 64KB 편지 100통을 동시에 쓰는 도중 SIGKILL → integrity_check 통과, 2xx 를 받은 편지는 모두 남고, 반쪽 편지 0, 재전송하면 정확히 한 통 |
| `backup_restore` | 쓰는 중에 온라인 백업 → 더 쓰기 → 복원. **복원 뒤 새 편지를 커서가 앞서 있던 감시가 받는다**(seq 후퇴 결함 회귀 시험) |
| `concurrent_100` | 연결 100개가 동시에 1통씩 ×5회, 방송 하나에 동시 ack 99 |
| `same_id` | 같은 id 를 동시에 50번, 재시작 뒤 본문을 바꿔 재전송, 다른 발신자 → 201 ×1, 200 duplicate ×49, 정본 유지, 409 |
| `slow_net` | 프록시(편도 150 ms · 40KB/s · 연결의 30% 응답 끊김) 너머의 감시·발신, slowloris 220 연결(75초 뒤 회수되는지) |

종료 코드: 모두 합격이면 0. `BM_SERVER_ROOT` 로 다른 체크아웃의 서버를 시험할 수 있다. `slow_net` 은 slowloris 회수를 기다려서 약 90초 걸린다. 나머지는 몇 초씩 걸린다.
