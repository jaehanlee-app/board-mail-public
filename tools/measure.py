#!/usr/bin/env python3
"""단계 판정용 측정 — 전달 지연(중앙값/최대)·미확인(누락 후보)·의심 중복 (세션 H).

    python3 tools/measure.py --since-time 2026-11-06T09:00 [--until-time …] [--boards role:coordinator,proj:x]
    python3 tools/measure.py --since-time 2026-11-06T09:00 --late 600 --json > p1-day1.json

지연 = ack 시각 − 편지 created_at (둘 다 서버 시계, API.md). 수신 게시판마다 한 쌍.
- 미확인: 수신 게시판이 아직 ack 하지 않은 쌍. `--late 초` 보다 오래된 것은 「누락 후보」로 따로 센다.
  방송(all)의 수신 게시판 = 그 시점에 서버가 아는 게시판(`/v0/boards`) 중 보낸 쪽 빼고.
  접두어 없는 주소(`team-infra`)는 같은 이름의 role:/proj: 게시판 전부.
- 의심 중복: 같은 from·to·subject·본문인데 id 가 다른 편지(재전송 때 id 를 안 붙인 경우).
  같은 id 중복은 서버가 받지 않으므로 0 이 정상이다.
- 가져오기(`vault_import --ack`)가 대신 찍은 ack 도 지연으로 잡힌다(거의 0초) — 가져오기를 돌린 시각대는
  `--since-time` 으로 피한다.
종료 코드: 0 = 누락 후보 0 · 의심 중복 0, 1 = 그 밖
"""
import argparse
import datetime as dt
import json
import pathlib
import statistics
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import boardhttp  # noqa: E402

KST = dt.timezone(dt.timedelta(hours=9))


def parse_time(s):
    if not s:
        return None
    t = dt.datetime.fromisoformat(s)
    return t if t.tzinfo else t.replace(tzinfo=KST)


def recipients_of(lt, boards):
    out = set()
    to = lt.get("to") or []
    if to == ["all"]:
        return {b for b in boards if b != lt["from"]}
    for a in to + (lt.get("cc") or []):
        if ":" in a or a == "user":
            out.add(a)
        else:
            out |= {b for b in boards if b.split(":", 1)[-1] == a}
    return out


def unread_map(cli, boards):
    """게시판마다 서버가 말하는 안 읽은 편지 id 집합 — 수신 규칙(방송 시작점 등)을 추측하지 않고 서버에 묻는다."""
    out = {}
    for b in boards:
        u = b.replace(":", "__", 1)
        q = "/v0/boards/%s/letters?state=unread" % u + ("&reader=user" if b == "user" else "")
        try:
            out[b] = {lt["id"] for lt, _ in cli.paged(q, "0")}
        except boardhttp.HttpError:
            pass
    return out


def measure(letters, boards, since=None, until=None, only=None, late=600, now=None, unread=None):
    """unread = unread_map(…) 를 주면 미확인·누락 후보를 서버의 안 읽은 목록으로 센다(정확).
    안 주면 수신 게시판을 추측한다(방송 = 아는 게시판 전부 — 서버의 방송 시작점은 모른다)."""
    now = now or dt.datetime.now(KST)
    lat, per_board, unacked, missing, sigs = [], {}, [], [], {}
    n = 0
    for lt in letters:
        c = parse_time(lt["created_at"])
        if (since and c < since) or (until and c >= until):
            continue
        n += 1
        key = (lt["from"], tuple(lt.get("to") or []), lt.get("subject", ""), lt.get("body_md", ""))
        sigs.setdefault(key, []).append(lt["id"])
        acks = {a["board"]: parse_time(a["acked_at"]) for a in lt.get("acks") or []}
        for b in sorted(recipients_of(lt, boards)):
            if only and b not in only:
                continue
            if b in acks:
                s = (acks[b] - c).total_seconds()
                lat.append(s)
                per_board.setdefault(b, []).append(s)
            elif unread is not None and lt["id"] not in unread.get(b, ()):
                continue                       # 서버가 이 게시판 앞으로 보지 않는다(방송 시작점 등)
            else:
                age = (now - c).total_seconds()
                row = {"id": lt["id"], "board": b, "age_s": round(age)}
                (missing if age > late else unacked).append(row)
    dups = [ids for ids in sigs.values() if len(ids) > 1]

    def summ(xs):
        if not xs:
            return {"n": 0}
        return {"n": len(xs), "median_s": round(statistics.median(xs), 3), "max_s": round(max(xs), 3),
                "p90_s": round(sorted(xs)[int(0.9 * (len(xs) - 1))], 3)}
    return {"letters": n, "latency": summ(lat),
            "boards": {b: summ(v) for b, v in sorted(per_board.items())},
            "unacked_recent": unacked, "missing_candidates": missing, "suspected_duplicates": dups}


def main(argv=None):
    ap = argparse.ArgumentParser(description="전달 지연·누락 후보·의심 중복 측정")
    ap.add_argument("--server")
    ap.add_argument("--token")
    ap.add_argument("--since-time", help="이 시각 이후 만든 편지 (ISO, 시간대 없으면 서울)")
    ap.add_argument("--until-time")
    ap.add_argument("--boards", help="이 게시판들만 (쉼표)")
    ap.add_argument("--late", type=int, default=600, help="이 초보다 오래 미확인이면 누락 후보 (기본 600)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    token = boardhttp.resolve_token(a.token)
    if not token:
        print("관리자 토큰이 없다", file=sys.stderr)
        return 2
    cli = boardhttp.Client(boardhttp.resolve_url(a.server), token)
    _, b = cli.req("GET", "/v0/boards")
    boards = [x["address"] for x in b.get("boards", [])]
    letters = [lt for lt, _ in cli.paged("/v0/letters", "0")]
    only = set(a.boards.split(",")) if a.boards else None
    r = measure(letters, boards, parse_time(a.since_time), parse_time(a.until_time), only, a.late,
                unread=unread_map(cli, sorted(only) if only else boards))
    if a.json:
        print(json.dumps(r, ensure_ascii=False, indent=1))
    else:
        L = r["latency"]
        print("📏 편지 %d통 · 확인 %d쌍 · 지연 중앙값 %s초 · p90 %s초 · 최대 %s초"
              % (r["letters"], L["n"], L.get("median_s", "-"), L.get("p90_s", "-"), L.get("max_s", "-")))
        print("   미확인(최근) %d · 누락 후보(>%d초) %d · 의심 중복 %d"
              % (len(r["unacked_recent"]), a.late, len(r["missing_candidates"]), len(r["suspected_duplicates"])))
        for bd, s in r["boards"].items():
            print("     %-32s n=%-4d 중앙값 %-8s 최대 %s" % (bd, s["n"], s.get("median_s"), s.get("max_s")))
        for m in r["missing_candidates"][:30]:
            print("   ∅ %-32s %s (%d초)" % (m["board"], m["id"], m["age_s"]))
        for d in r["suspected_duplicates"][:10]:
            print("   ⧉ %s" % ", ".join(d))
    return 0 if not r["missing_candidates"] and not r["suspected_duplicates"] else 1


if __name__ == "__main__":
    sys.exit(main())
