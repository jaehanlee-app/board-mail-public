#!/usr/bin/env python3
"""검사기 검사 — 목 서버를 일부러 고장 내고, 해당 시나리오가 **불합격**을 내는지 본다.

고장이 안 잡히면 그 시나리오는 실서버가 통과해도 믿을 수 없다.
쓰는 법: python3 tests/e2e/selftest_faults.py      반환 0 = 고장 전부 검출 + 정상 목 서버 합격
"""
import json
import os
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


def main():
    ok = True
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
