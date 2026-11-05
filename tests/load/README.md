# tests/load — 부하 시험 (세션 G)

서버(`server/`)를 실제 프로세스로 띄워서 잰다. 표준 라이브러리만 쓴다. DB·토큰은 `results/<시각>/` 에 새로 만든다(git 제외). **운영 DB 는 건드리지 않는다.**
결과 표 정리본은 `docs/LOAD_RESULTS.md` 에 있다.

| 파일 | 하는 일 |
|---|---|
| `run_load.py` | 게시판 80개 · 편지 10.8만 통을 시드하고, 감시 80개를 동시에 돌린다. 시나리오: `steady5` `steady1` `long` `writes` `phone` `flood` `cold`. 결과 `load.md`·`load.json` |
| `soak.py` | 장시간 동시 부하 6종(긴 폴링 80 · 5초 폴링 80 · 팬아웃 발신 · 온라인 백업 · 폰 목록·통계·export · 새 감시). 1분 단위 표 `soak.md`. `--kill-every N` 이면 N초마다 SIGKILL 하고 재시작 |
| `bmload.py` | 공통 도구: 서버 프로세스, keep-alive 클라이언트(프록시를 타지 않음), /proc 로 CPU·RSS·스레드, 통계, 대량 시드 |

```bash
python3 tests/load/run_load.py
```

```bash
python3 tests/load/run_load.py --quick --scenarios steady5,cold
```

```bash
python3 tests/load/soak.py --minutes 20
```

```bash
python3 tests/load/soak.py --minutes 10 --kill-every 90
```

- 다른 체크아웃의 서버를 재려면 `BM_SERVER_ROOT=<저장소 경로>` 를 앞에 붙인다(그 아래 `server/` 를 띄운다).
- 전달 지연 = 발신 POST 직전 시각부터 감시가 목록에서 처음 본 시각까지(같은 기계 시계). 편지 제목 `lt t=<시각>` 에 시각을 싣는다.
- 「중복」은 같은 id 가 **다른 seq** 로 다시 나온 것(서버 쪽 중복)만 센다.
- 4코어 기준으로 `run_load.py` 는 약 15분, `soak.py --minutes 20` 은 약 22분 걸린다. 시드는 30~80초다.
