#!/usr/bin/env python3
"""폰 웹 종단 시험 — 아이폰 13 크기 브라우저(Playwright Chromium, 모바일 UA·터치) × 실제 서버 × 실제 감시.

  P1 폰에서 편지 작성 → 직원 감시(board_watch 프로세스)가 깨어남 → 직원이 board_inbox --ack → 폰 본문 「확인」 칸에 직원이 보임
  P2 직원 답장(board_send, to: user) → 폰 「user」 게시판 안 읽음에 보임 → 폰에서 확인 → 다시 열어도 「✓ 읽음」
  P3 폰 오프라인에서 작성 → 보낼 편지함 → 그동안 감시는 안 깸 → 온라인 → 보냄 → 감시가 **한 번** 깸
  P4 폰에서 방송(to: all) → 직원 둘 다 깸
  화면마다 스크린샷(results/…/phone/*.png). 브라우저 콘솔 오류·API 4xx/5xx 도 센다.

쓰는 법: python3 tests/e2e/phone_e2e.py --wp1 .        (node 와 playwright 가 있어야 한다)
반환: 0=합격 · 1=불합격
"""
import argparse
import datetime
import json
import os
import random
import shutil
import subprocess
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bm  # noqa: E402
import integ_e2e as ig  # noqa: E402
import run_e2e as rx  # noqa: E402


class Phone:
    def __init__(self, base, shots, log):
        os.makedirs(shots, exist_ok=True)
        env = dict(os.environ)
        if os.path.isdir("/opt/pw-browsers/chromium") and not env.get("PW_CHROMIUM"):
            pass        # 미리 깔린 playwright 가 알아서 찾는다
        self.p = subprocess.Popen(["node", os.path.join(bm.HERE, "phone_driver.js"), base, shots],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=open(log, "ab"),
                                  text=True, env=env, cwd=bm.HERE)
        self.trace = []

    def __call__(self, cmd, **kw):
        self.p.stdin.write(json.dumps(dict(kw, cmd=cmd), ensure_ascii=False) + "\n")
        self.p.stdin.flush()
        line = self.p.stdout.readline()
        if not line:
            raise RuntimeError(f"폰 조종기가 죽음({cmd}) — 로그 확인")
        r = json.loads(line)
        self.trace.append({"cmd": cmd, "ok": r.get("ok"), "error": r.get("error"), "shot": r.get("shot")})
        if not r.get("ok"):
            raise RuntimeError(f"폰 {cmd} 실패: {r.get('error')} (스크린샷 {r.get('shot')})")
        return r

    def close(self):
        try:
            self("quit")
        except Exception:
            pass
        try:
            self.p.wait(10)
        except subprocess.TimeoutExpired:
            self.p.kill()


def iso_ms(s):
    return datetime.datetime.fromisoformat(s).timestamp() * 1000


def wait_wake(led, lid, addr, timeout=15):
    return rx.wait_until(lambda: (lid, addr) in led.wakes, timeout, 0.05)


def run(env, R, a, out):
    led = ig.Ledger()
    emp, emp2 = "proj:phone-emp", "proj:phone-emp2"
    env.everyone = {emp, emp2}
    replies = {}

    def on_wake(e, rows):           # 직원: 깨면(ack 는 Employee 가 이미 함) 폰이 처음 보낸 편지에 답장
        for r in rows:
            if r.get("from") == "user" and e.addr == emp and not replies:
                replies[r["id"]] = None
                replies[r["id"]] = ig.send_letter(env, led, emp, ["user"], [], "직원 답장", f"답장 {r['id']}", "1:1")

    E = {x: ig.Employee(env, led, x, [], {"watch_args": []}) for x in (emp, emp2)}
    E[emp].on_wake = on_wake
    for e in E.values():
        e.start()
    time.sleep(1.5)
    ph = Phone(env.base, os.path.join(out, "phone"), os.path.join(out, "phone-driver.log"))
    try:
        r = ph("login", token=env.admin_token)
        R.check("P0 아이폰 크기 로그인 → 게시판 목록에 직원 게시판", f"{len(r['boards'])}개", f"{emp} 포함", emp in r["boards"])

        # P1
        subj = f"폰에서 작성 {random.randint(0, 99999)}"
        c = ph("compose", to=emp, subject=subj, body="폰 종단 시험 본문\n\n- 항목 하나")
        lid = c["id"]
        R.check("P1 폰에서 보내기 → 201", c["status"], "201", c["status"] == 201)
        with led.lock:
            led.sent[lid] = {"from": "user", "want": {emp}, "kind": "phone", "t0": time.monotonic(), "wall0": c["tap_ms"] / 1000}
        woke = wait_wake(led, lid, emp)
        row = led.wake_rows.get((lid, emp)) or {}
        tap_to_wake = (iso_ms(row["woke_at"]) - c["tap_ms"]) if row.get("woke_at") else None
        R.metrics["tap_to_watch_exit_ms"] = rx.f3(tap_to_wake)
        R.check("P1 직원 감시가 깨어남 (보내기 누름 → 감시 종료)", f"{tap_to_wake:.0f}ms" if tap_to_wake is not None else "안 깸",
                "15s 안", woke)
        acked = rx.wait_until(lambda: any(x.get("board") == emp for x in (env.admin().get(lid) or {}).get("acks", [])), 15, 0.1)
        R.check("P1 직원이 board_inbox --ack", "서버 acks 에 직원" if acked else "없음", "있음", acked)
        lv = ph("letter", id=lid, board=emp)
        R.check("P1 폰 본문 「확인」 칸에 직원이 보임", lv["meta"].get("확인", "")[:60], f"{emp} 포함", emp in lv["meta"].get("확인", ""))
        bd = ph("board", board=emp, filter="pending")
        pend = [x for x in bd["rows"] if lid in x["href"]]
        ball = ph("board", board=emp, filter="all")
        shown = [x for x in ball["rows"] if lid in x["href"]]
        R.check("P1 폰 직원 게시판: 「전체」엔 있고(양성 대조) 「미처리」에선 빠짐", f"전체 {len(shown)} · 미처리 {len(pend)}", "1 · 0",
                len(shown) == 1 and not pend)

        # P2
        got_reply = rx.wait_until(lambda: bool(replies) and all(replies.values()), 20, 0.1)
        rid = next(iter(replies.values()), None) if got_reply else None
        R.check("P2 직원 답장(board_send to: user) 올림", rid or "없음", "있음", bool(rid))
        if rid:
            ub = ph("board", board="user", filter="unread")
            R.check("P2 폰 user 게시판 「안 읽음」에 답장", f"{sum(rid in x['href'] for x in ub['rows'])}통", "1",
                    sum(rid in x["href"] for x in ub["rows"]) == 1)
            lv = ph("letter", id=rid, board="user")
            R.check("P2 답장 본문 보임", lv["body"][:40], "답장 …", "답장" in lv["body"])
            ph("ack", id=rid)
            lv2 = ph("letter", id=rid, board="user")
            R.check("P2 폰 확인 → 다시 열어도 「✓ 읽음」", lv2["ack"], "✓ 읽음 · 버튼 꺼짐", "읽음" in lv2["ack"] and lv2["disabled"])
            srv = [x.get("board") for x in (env.admin().get(rid) or {}).get("acks", [])]
            R.check("P2 서버 acks 에 user", srv, "user 포함", "user" in srv)
            ub2 = ph("board", board="user", filter="unread")
            ua = ph("board", board="user", filter="all")
            R.check("P2 확인 뒤: 「전체」엔 있고 「안 읽음」에선 빠짐", f"전체 {sum(rid in x['href'] for x in ua['rows'])} · 안 읽음 {sum(rid in x['href'] for x in ub2['rows'])}",
                    "1 · 0", sum(rid in x["href"] for x in ua["rows"]) == 1 and not any(rid in x["href"] for x in ub2["rows"]))

        # P3
        before = len(led.wakes)
        q = ph("compose_offline", to=emp, subject="오프라인 작성", body="비행기 모드에서 씀")
        qid = (q["outbox"] or [None])[-1]
        R.check("P3 오프라인 작성 → 보낼 편지함", f"{len(q['outbox'])}통 · 「{q['toast'][:30]}」", "1통", bool(qid))
        time.sleep(2.0)
        R.check("P3 오프라인 동안 감시가 안 깸", len(led.wakes) - before, "0", len(led.wakes) == before)
        o = ph("online")
        R.check("P3 온라인 복귀 → 보낼 편지함 비움", f"{o['flushed_ms']}ms" if o["flushed_ms"] is not None else "남음",
                "비움", o["flushed_ms"] is not None)
        if qid:
            with led.lock:
                led.sent[qid] = {"from": "user", "want": {emp}, "kind": "phone-offline", "t0": time.monotonic(), "wall0": o["online_at"] / 1000}
            woke = wait_wake(led, qid, emp)
            R.check("P3 복귀 뒤 감시가 그 편지로 깸 (같은 id)", "깸" if woke else "안 깸", "깸", woke)

        # P4
        b = ph("compose", to="all", subject="폰 방송", body="전원에게")
        bid = b["id"]
        with led.lock:
            led.sent[bid] = {"from": "user", "want": {emp, emp2}, "kind": "all", "t0": time.monotonic(), "wall0": b["tap_ms"] / 1000}
        ok = all(wait_wake(led, bid, x) for x in (emp, emp2))
        R.check("P4 폰 방송 → 직원 둘 다 깸", f"{sum((bid, x) in led.wakes for x in (emp, emp2))}/2", "2/2", ok)

        time.sleep(1.5)
        # 장부 전체: 누락·중복
        with led.lock:
            for k, s in list(led.sent.items()):
                if s["from"] == emp:          # 직원 답장(to user)은 감시 대상 아님
                    led.sent.pop(k)
        miss = [(l, x) for l, s in led.sent.items() for x in s["want"] if (l, x) not in led.wakes]
        dup = [k for k, v in led.wakes.items() if len(v) > 1]
        odd = [k for k in led.wakes if k[0] not in led.sent or k[1] not in led.sent[k[0]]["want"]]
        R.check("폰 시나리오 전체 누락 · 중복 깨움 · 모르는/엉뚱한 깨움", f"{len(miss)} · {len(dup)} · {len(odd)}", "0 · 0 · 0",
                not miss and not dup and not odd)
        if odd:
            R.notes.append("모르는/엉뚱한 깨움: " + ", ".join(f"{l}→{x}" for l, x in odd[:5]))
        R.check("감시 비정상 실행", len(led.bad_runs), "0", not led.bad_runs)
        er = ph("errors")
        er["console"] = [x for x in er["console"] if "ERR_INTERNET_DISCONNECTED" not in x]   # P3 오프라인에서 기대한 것
        R.check("브라우저 콘솔 오류", len(er["console"]), "0", not er["console"], hard=False)
        R.check("폰 API 4xx/5xx 응답", len(er["api"]), "0", not er["api"])
        if er["console"] or er["api"]:
            R.notes.append("브라우저: " + json.dumps(er, ensure_ascii=False)[:500])
    finally:
        R.metrics["phone_trace"] = ph.trace
        ph.close()
        for e in E.values():
            e.stop()
        for e in E.values():
            e.join(10)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--wp1", default=".")
    ap.add_argument("--client-dir", default=os.path.join(bm.REPO, "client"))
    ap.add_argument("--port", type=int)
    ap.add_argument("--workdir")
    ap.add_argument("--out")
    a = ap.parse_args()
    if a.out:
        a.out = os.path.abspath(a.out)      # 하위 프로세스(node 등)는 다른 cwd 에서 돈다
    if not shutil.which("node"):
        print("node 없음 — 폰 시험 건너뜀")
        return 0
    env = ig.Env(a, ["proj:phone-emp", "proj:phone-emp2"])
    out = a.out or os.path.join(bm.HERE, "results", "phone-" + datetime.datetime.now(bm.KST).strftime("%y%m%d-%H%M%S"))
    os.makedirs(out, exist_ok=True)
    t_start = datetime.datetime.now(bm.KST).isoformat(timespec="seconds")
    R = rx.Result("phone", "폰 웹 종단 (아이폰 13 크기)")
    try:
        env.server.start()
        run(env, R, a, out)
    except Exception:
        R.error = traceback.format_exc()
        print(R.error, file=sys.stderr)
    finally:
        env.server.stop()
    print("  " + ("✅" if R.passed else "🔴") + " " + R.title + "".join(
        f"\n     {'✅' if c['pass'] else ('🔴' if c['hard'] else '⚠️')} {c['item']}: {c['value']}" for c in R.checks)
        + "".join(f"\n     ↳ {n}" for n in R.notes))
    a.base_url = None
    ctx = type("C", (), {"a": a, "base": env.base,
                         "header": ["- 브라우저: Playwright Chromium, 아이폰 13 기기 설정(390×844, 모바일 UA, 터치, ko-KR)",
                                    "- 직원 감시: 실제 `client/board_watch.py` 프로세스 2개 · 스크린샷 `phone/*.png`"]})()
    ok, _ = rx.write_report(ctx, [R], out, t_start)
    shutil.copy(os.path.join(env.dir, "server.log"), os.path.join(out, "server.log"))
    shutil.copytree(env.logs, os.path.join(out, "watch-logs"), dirs_exist_ok=True)
    print(f"\n결과: {os.path.relpath(out, bm.REPO)}/summary.md — {'🟢 합격' if ok else '🔴 불합격 있음'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
