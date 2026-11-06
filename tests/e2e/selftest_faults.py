#!/usr/bin/env python3
"""검사기 검사 — 목 서버를 일부러 고장 내고, 해당 시나리오가 **불합격**을 내는지 본다.

고장이 안 잡히면 그 시나리오는 실서버가 통과해도 믿을 수 없다.
쓰는 법: python3 tests/e2e/selftest_faults.py      반환 0 = 고장 전부 검출 + 정상 목 서버 합격
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
MOCK = "{python} " + os.path.join(HERE, "mock_server.py") + " --port {port} --db {db} --tokens {tokens}"
CASES = [  # (고장, 돌릴 시나리오, 떨어져야 할 항목의 일부 문자열)
    ("", "auth,noloss,mask,restart,fallback", None),
    ("nonidem", "noloss", "다른 id"),
    ("pagedup", "noloss", "중복"),
    ("nomask", "mask", "원문 노출"),
    ("volatile", "restart", "재시작 후 편지 보존"),
]


def broken_client(kind):
    """client/ 를 임시로 복사해 일부러 고장 낸다 — integ_e2e 가 잡는지 보려고."""
    d = tempfile.mkdtemp(prefix="bm-badclient-")
    src = os.path.join(os.path.dirname(os.path.dirname(HERE)), "client")
    for f in os.listdir(src):
        if f.endswith(".py"):
            shutil.copy(os.path.join(src, f), d)
    w = os.path.join(d, "board_watch.py")
    t = open(w, encoding="utf-8").read()
    if kind == "forget":       # 알린 id·커서를 안 남김 → 재장전마다 같은 편지로 다시 깸
        pairs = [("if not lid or lid in seen or lid in ids", "if not lid or lid in ids"),
                 # Watch.mark 의 커서 갱신을 뺀다 — 옛 꼴(바로 save)·지금 꼴(pending 처리 뒤 save) 둘 다(통합 F)
                 [("        if nxt:\n            self.cursor = nxt\n        self.save()", "        self.save()"),
                  ("        if nxt:\n            self.cursor = nxt\n        if pending:", "        if pending:")]]
    else:                      # skip: 묶음의 마지막 편지를 알리지 않음 → 누락
        pairs = [("        return new, nxt\n", "        return (new[:-1] if len(new) > 1 else new), nxt\n")]
    for pair in pairs:
        alts = pair if isinstance(pair, list) else [pair]
        hit = [(a, b) for a, b in alts if a in t]
        assert hit, (kind, alts[0][0])
        t = t.replace(*hit[0])
    open(w, "w", encoding="utf-8").write(t)
    return d


CLIENT_CASES = [("forget", "중복"), ("skip", "누락")]


def main():
    ok = True
    for kind, expect in CLIENT_CASES:
        out = tempfile.mkdtemp(prefix="bm-self-c-")
        d = broken_client(kind)
        subprocess.run([sys.executable, os.path.join(HERE, "integ_e2e.py"), "--wp1", os.path.dirname(os.path.dirname(HERE)),
                        "--quick", "--only", "reload", "--reloads", "60", "--client-dir", d, "--out", out],
                       capture_output=True, text=True, timeout=600)
        res = json.load(open(os.path.join(out, "results.json"), encoding="utf-8"))["results"]
        failed = [c["item"] for r in res for c in r["checks"] if c["hard"] and not c["pass"]]
        errored = [r["key"] for r in res if r["error"]]
        good = any(expect in f for f in failed) and not errored
        print(f"{'✅' if good else '🔴'} 고장 낸 클라이언트({kind}) → C2 재장전 불합격이어야 함: 잡은 항목 {failed[:3]}"
              + (f" · 실행오류 {errored}" if errored else ""))
        ok &= good
        shutil.rmtree(d, ignore_errors=True)
    for fault, only, expect in CASES:
        out = tempfile.mkdtemp(prefix="bm-self-")
        cmd = MOCK + (f" --fault {fault}" if fault else "")
        subprocess.run([sys.executable, os.path.join(HERE, "run_e2e.py"), "--quick", "--only", only,
                        "--server-cmd", cmd, "--out", out, "--load-boards", "4"],
                       capture_output=True, text=True, timeout=600)
        res = json.load(open(os.path.join(out, "results.json"), encoding="utf-8"))["results"]
        failed = [c["item"] for r in res for c in r["checks"] if c["hard"] and not c["pass"]]
        errored = [r["key"] for r in res if r["error"]]
        if not fault:
            good = not failed and not errored
            print(f"{'✅' if good else '🔴'} 정상 목 서버 → 합격이어야 함: 불합격 {failed} 오류 {errored}")
        else:
            good = any(expect in f for f in failed) and not errored      # 실행 오류는 「잡음」이 아니다
            print(f"{'✅' if good else '🔴'} --fault {fault} → [{only}] 불합격이어야 함: 잡은 항목 {failed[:4]}"
                  + (f" · 실행오류 {errored}" if errored else ""))
        ok &= good
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
