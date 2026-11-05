#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""지연 계측 요약 — board_watch 가 남긴 latency.jsonl 을 표로 (WP2, 세션 B).

한 줄 = 깨운 편지 한 통: {id, addr, from, source, created_at, woke_at, latency_ms, mode}
    latency_ms = 감시 종료(깨움) 시각 − 서버 created_at. 초인종·볼트 폴백처럼 생성 시각을 모르면 null.
    기기 간에는 두 기기 시계 차이가 섞인다 — 같은 기기 값이 가장 믿을 만하다.

쓰는 법:
    python3 client/latency_report.py                        # <설정폴더>/latency.jsonl
    python3 client/latency_report.py a.jsonl b.jsonl        # 여러 기기 것을 모아서
    python3 client/latency_report.py --by addr              # 묶음: source(기본)·addr·mode·day·from·hour
    python3 client/latency_report.py --since 2026-11-05 --addr role:coordinator
    python3 client/latency_report.py --json                 # 기계용
    python3 client/latency_report.py --limit-ms 5000        # 이 값 넘는 것 개수·목록(합격 판정용)
종료 코드: 0=정상(또는 --limit-ms 안 넘음)  1=--limit-ms 넘은 편지 있음  2=기록 없음
"""
import argparse
import json
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import board_common as bc  # noqa: E402


def load(paths):
    rows, bad = [], 0
    for p in paths:
        try:
            with open(p, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        r = json.loads(line)
                    except ValueError:
                        bad += 1
                        continue
                    if isinstance(r, dict):
                        rows.append(r)
        except OSError as e:
            print(f"⚠️ 못 읽음: {p} ({e})", file=sys.stderr)
    return rows, bad


def pct(sorted_vals, p):
    """가장 가까운 순위(nearest-rank) 백분위."""
    if not sorted_vals:
        return None
    k = max(1, -(-len(sorted_vals) * p // 100))           # ceil
    return sorted_vals[int(k) - 1]


def stats(rows):
    vals = sorted(r["latency_ms"] for r in rows if isinstance(r.get("latency_ms"), (int, float)))
    out = {"n": len(rows), "measured": len(vals), "unmeasured": len(rows) - len(vals)}
    if vals:
        out.update(min=vals[0], median=round(statistics.median(vals)), p90=pct(vals, 90), p95=pct(vals, 95),
                   max=vals[-1], mean=round(statistics.mean(vals)))
    return out


def group_key(r, by):
    if by == "day":
        return (r.get("woke_at") or "")[:10] or "?"
    if by == "hour":
        return (r.get("woke_at") or "")[:13].replace("T", " ") or "?"
    v = r.get(by)
    if by == "source" and isinstance(v, str):
        v = v.split(" — ")[0]                                 # "초인종 — 서버 불통" → "초인종"
    return str(v) if v not in (None, "") else "?"


def fmt(v):
    if v is None:
        return "—"
    return f"{v:,}"


def main(argv=None):
    ap = argparse.ArgumentParser(description="board_watch 지연 기록(latency.jsonl) 요약")
    ap.add_argument("files", nargs="*", help="JSONL 파일(기본 <설정폴더>/latency.jsonl)")
    ap.add_argument("--by", default="source", choices=["source", "addr", "mode", "day", "hour", "from"])
    ap.add_argument("--since", help="woke_at 이 이 값 이후(문자열 비교, 예: 2026-11-05 또는 2026-11-05T13)")
    ap.add_argument("--addr", help="이 주소만")
    ap.add_argument("--limit-ms", type=int, help="이 지연을 넘은 편지를 세고 나열한다")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    bc.utf8_stdio()

    paths = a.files or [bc.latency_log_path()]
    rows, bad = load(paths)
    if a.since:
        rows = [r for r in rows if (r.get("woke_at") or "") >= a.since]
    if a.addr:
        rows = [r for r in rows if r.get("addr") == a.addr]
    if not rows:
        print(f"기록 없음 ({', '.join(paths)})", file=sys.stderr)
        return 2

    groups = {}
    for r in rows:
        groups.setdefault(group_key(r, a.by), []).append(r)
    total = stats(rows)
    over = []
    if a.limit_ms is not None:
        over = [r for r in rows if isinstance(r.get("latency_ms"), (int, float)) and r["latency_ms"] > a.limit_ms]

    if a.json:
        print(json.dumps({"total": total, "by": a.by, "groups": {k: stats(v) for k, v in sorted(groups.items())},
                          "over_limit": [r.get("id") for r in over], "bad_lines": bad}, ensure_ascii=False, indent=1))
    else:
        span = sorted(r.get("woke_at") or "" for r in rows)
        print(f"⏱ 지연 요약 — {total['n']}통 (측정 {total['measured']} · 생성 시각 모름 {total['unmeasured']})"
              f"  {span[0][:19]} ~ {span[-1][:19]}")
        print()
        print(f"| {a.by} | 통 | 중앙값 ms | p90 | p95 | 최대 | 최소 |")
        print("|---|---:|---:|---:|---:|---:|---:|")
        for k, v in sorted(groups.items()):
            s = stats(v)
            print(f"| {k} | {s['n']} | {fmt(s.get('median'))} | {fmt(s.get('p90'))} | {fmt(s.get('p95'))} | "
                  f"{fmt(s.get('max'))} | {fmt(s.get('min'))} |")
        print(f"| **전체** | {total['n']} | {fmt(total.get('median'))} | {fmt(total.get('p90'))} | "
              f"{fmt(total.get('p95'))} | {fmt(total.get('max'))} | {fmt(total.get('min'))} |")
        if bad:
            print(f"\n(깨진 줄 {bad}개는 뺐다)")
        if a.limit_ms is not None:
            print(f"\n{'🔴' if over else '🟢'} {a.limit_ms:,}ms 넘은 편지 {len(over)}통")
            for r in over[:20]:
                print(f"   {fmt(r['latency_ms'])}ms  {r.get('addr')}  {r.get('id')}  ({r.get('source')})")
    return 1 if over else 0


if __name__ == "__main__":
    sys.exit(main())
