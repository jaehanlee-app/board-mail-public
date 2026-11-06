#!/usr/bin/env python3
"""현행 iCloud 편지 방식의 **측정 가능한 부분**만 잰다 — 게시판 지연과 비교할 근거(docs/LATENCY.md).

현행 경로: 보낸 이가 볼트에 .md 를 쓴다 → (A) iCloud 가 다른 기기로 동기화 → (B) 받는 기기의 inbox_watch.py 가
`--interval`(기본 1800초)마다 inbox.py --direct 로 훑다가 새 파일을 보면 끝난다(세션 깨움).

여기서 잴 수 있는 것: (B) — 같은 기기(동기화 0)에서 파일을 쓴 순간 → inbox_watch.py 종료.
  ① 짧은 간격(기본 2초)으로 실제 inbox_watch.py 를 n번 돌려 「지연 ≈ 남은 잠 + 훑기 시간」 모형을 확인
  ② 볼트 편지 수별 inbox.py --direct 한 번 훑기 시간(200 · 2000 · 5000통)
  ③ 모형으로 기본 간격 1800초의 (B) 분포를 계산(p50 = 900초, p95 = 1710초, 최대 1800초 + 훑기)
(A) iCloud 동기화 지연은 이 환경에서 잴 수 없다(iCloud 없음) — SPEC 의 「분~수십 분」은 운영 관찰이며 측정값이 아니다.

쓰는 법: python3 tests/e2e/icloud_baseline.py [--n 20 --interval 2] [--json out.json]
"""
import argparse
import json
import os
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bm  # noqa: E402

LETTER = """---
type: handoff
domain: meta
from: {frm}
to: {to}
for_program: teams
created: 261105
updated: 261105
status: {status}
needs_review: false
impact: low
---

# 편지 {i}

본문 {i}
"""


def make_vault(n, me="proj:icloud-recv"):
    v = tempfile.mkdtemp(prefix="bm-vault-")
    tools = os.path.join(v, "_meta", "tools")
    box = os.path.join(v, "_meta", "handoffs")
    os.makedirs(tools)
    os.makedirs(box)
    for f in ("inbox.py", "inbox_watch.py"):
        shutil.copy(os.path.join(bm.REPO, "reference", f), os.path.join(tools, f))
    for i in range(n):          # 대부분 남의 편지·닫힌 편지, 일부 내 앞 열린 편지(현실처럼)
        to = me if i % 20 == 0 else f"proj:other-{i % 37}"
        with open(os.path.join(box, f"261105_old-{i:05d}.md"), "w", encoding="utf-8") as fh:
            fh.write(LETTER.format(frm="proj:x", to=to, status="open" if i % 3 else "done", i=i))
    return v, tools, box


def scan_time(n, reps=5):
    v, tools, _ = make_vault(n)
    ts = []
    for _ in range(reps):
        t0 = time.monotonic()
        subprocess.run([sys.executable, os.path.join(tools, "inbox.py"), "proj:icloud-recv", "--direct"],
                       capture_output=True)
        ts.append((time.monotonic() - t0) * 1000)
    shutil.rmtree(v)
    return statistics.median(ts)


def watch_samples(n, interval, vault_n):
    v, tools, box = make_vault(vault_n)
    out = []
    for i in range(n):
        p = subprocess.Popen([sys.executable, os.path.join(tools, "inbox_watch.py"), "proj:icloud-recv",
                              "--interval", str(interval)], stdout=subprocess.PIPE, text=True)
        time.sleep(1.0 + random.uniform(0, interval))      # 기준 잡기(첫 훑기) 뒤 아무 때나
        t0 = time.monotonic()
        with open(os.path.join(box, f"261105_new-{i:03d}.md"), "w", encoding="utf-8") as fh:
            fh.write(LETTER.format(frm="proj:y", to="proj:icloud-recv", status="open", i=i))
        p.communicate(timeout=interval * 3 + 30)
        out.append((time.monotonic() - t0) * 1000)
    shutil.rmtree(v)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--interval", type=int, default=2, help="inbox_watch.py --interval (정수 초)")
    ap.add_argument("--vault-n", type=int, default=2000)
    ap.add_argument("--json")
    a = ap.parse_args()
    scans = {n: round(scan_time(n), 1) for n in (200, 2000, 5000)}
    print("inbox.py --direct 한 번 훑기(ms, 중앙값):", scans)
    s = watch_samples(a.n, a.interval, a.vault_n)
    st = bm.summarize(s)
    print(f"inbox_watch.py --interval {a.interval} · 볼트 {a.vault_n}통 · n={a.n}: 파일 씀→감시 종료 "
          f"p50 {st['median']:.0f}ms · p95 {st['p95']:.0f}ms · 최대 {st['max']:.0f}ms")
    sc = scans[2000] / 1000
    model = {"interval_s": 1800, "p50_s": 900 + sc, "p95_s": 1710 + sc, "max_s": 1800 + sc}
    print(f"모형(기본 1800초, 볼트 2000통, 동기화 0): p50 {model['p50_s']:.0f}s · p95 {model['p95_s']:.0f}s · 최대 {model['max_s']:.0f}s")
    if a.json:
        json.dump({"scan_ms": scans, "watch": {"interval_s": a.interval, "vault_n": a.vault_n,
                                               "samples_ms": s, "stats_ms": st}, "model_1800": model},
                  open(a.json, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
