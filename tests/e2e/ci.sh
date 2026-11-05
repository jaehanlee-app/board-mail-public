#!/usr/bin/env bash
# tests/e2e 를 CI(또는 손)에서 한 번에 — 단계마다 결과 폴더를 남기고, 실패하면 원인을 바로 찍는다.
#
#   tests/e2e/ci.sh            # 축소판(약 6분): 검사기 검사 · 계약 시나리오 · 통합 시나리오 · 폰 웹
#   E2E_FULL=1 tests/e2e/ci.sh # 전체판: 80명·600통·재장전 1000회·80게시판×60s 부하 (약 15분)
#
# 결과: tests/e2e/results/ci/<단계>/summary.md · results.json · server.log · watch-logs/ · phone/*.png
# GitHub Actions 면 $GITHUB_STEP_SUMMARY 에 표를 붙인다. 반환: 실패한 단계 수(0 = 전부 합격).
set -u -o pipefail
cd "$(dirname "$0")/../.."
OUT=tests/e2e/results/ci
rm -rf "$OUT"; mkdir -p "$OUT"
PY=${PYTHON:-python3}
SEED=${E2E_SEED:-$(date +%s)}
echo "seed=$SEED (같은 시드로 다시: E2E_SEED=$SEED tests/e2e/ci.sh)" | tee "$OUT/seed.txt"
fails=0
summary() { [ -n "${GITHUB_STEP_SUMMARY:-}" ] && cat "$@" >> "$GITHUB_STEP_SUMMARY"; return 0; }

explain() {   # 실패 단계의 원인 보이기
  local d=$1
  echo "::group::🔴 $2 — 실패 원인"
  [ -f "$d/summary.md" ] && grep -E "🔴|실행 오류|^- .*(누락|중복|오류) 예" "$d/summary.md"
  if [ -f "$d/results.json" ]; then
    $PY - "$d/results.json" <<'EOF'
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
for r in d["results"]:
    if r.get("error"):
        print(f"── {r['title']} 실행 오류\n{r['error']}")
    for n in r.get("notes", []):
        print(f"── {r['title']}: {n}")
    for c in r["checks"]:
        if c["hard"] and not c["pass"]:
            print(f"── 불합격: {r['title']} · {c['item']} = {c['value']} (기준 {c['criterion']})")
    ev = r.get("metrics", {}).get("events")
    if ev:
        print("── 사건 기록:\n   " + "\n   ".join(ev[-15:]))
EOF
  fi
  [ -f "$d/server.log" ] && { echo "── server.log 끝 40줄"; tail -40 "$d/server.log"; }
  if [ -d "$d/watch-logs" ]; then
    echo "── 감시 로그 중 경고·오류(최근 30줄)"
    grep -hE "⚠️|❌|Traceback|rc=[1-9]" "$d"/watch-logs/*.log 2>/dev/null | tail -30
  fi
  echo "::endgroup::"
}

stage() {     # stage <이름> <제목> <명령…>
  local name=$1 title=$2; shift 2
  local d="$OUT/$name"; mkdir -p "$d"
  echo "::group::▶ $title"
  local t0=$(date +%s)
  "$@" --out "$d" 2>&1 | tee "$d/stdout.log"
  local rc=${PIPESTATUS[0]}
  echo "::endgroup::"
  local dt=$(( $(date +%s) - t0 ))
  if [ "$rc" = 0 ]; then echo "✅ $title (${dt}s)"; else echo "🔴 $title (rc=$rc, ${dt}s)"; fails=$((fails+1)); explain "$d" "$title"; fi
  { echo "### $([ "$rc" = 0 ] && echo ✅ || echo 🔴) $title (${dt}s)"; echo; [ -f "$d/summary.md" ] && sed 1d "$d/summary.md"; echo; } > "$d/step-summary.md"
  summary "$d/step-summary.md"
}

# 0) 검사기 검사 — 목 서버 고장을 시나리오가 잡는가 (결과 폴더 인자가 없어 따로)
echo "::group::▶ 검사기 검사(selftest_faults)"
if $PY tests/e2e/selftest_faults.py 2>&1 | tee "$OUT/selftest.log"; then echo "✅ 검사기 검사"; st="✅"; else echo "🔴 검사기 검사"; fails=$((fails+1)); st="🔴"; fi
echo "::endgroup::"
{ echo "### $st 검사기 검사 (목 서버 고장 주입)"; echo; echo '```'; cat "$OUT/selftest.log"; echo '```'; echo; } | summary /dev/stdin

# 1) 세션 A·B·F 단위·계약 시험(같은 통합본) — e2e 의 전제가 깨졌는지 먼저 본다
echo "::group::▶ 단위·계약 시험 (server · client · tests/contract)"
urc=0
for s in server/tests client/tests tests/contract; do
  if [ -d "$s" ]; then
    out=$(timeout 900 $PY -m unittest discover -s "$s" -t . 2>&1); r=$?
    echo "$out" | tail -4 | tee -a "$OUT/unit.log"
    [ $r = 0 ] || { urc=1; echo "$out" | grep -E "^(FAIL|ERROR):|Error|assert" | head -20; }
  fi
done
echo "::endgroup::"
if [ $urc = 0 ]; then echo "✅ 단위·계약 시험"; else echo "🔴 단위·계약 시험"; fails=$((fails+1)); fi
{ echo "### $([ $urc = 0 ] && echo ✅ || echo 🔴) 단위·계약 시험"; echo; echo '```'; cat "$OUT/unit.log"; echo '```'; echo; } | summary /dev/stdin

if [ "${E2E_FULL:-0}" = 1 ]; then
  stage api   "계약 시나리오 S1~S7 (전체)"  $PY tests/e2e/run_e2e.py --wp1 . --seed "$SEED"
  stage integ "통합 시나리오 C1~C3 (전체)"  $PY tests/e2e/integ_e2e.py --wp1 . --seed "$SEED"
else
  stage api   "계약 시나리오 S1~S7 (축소)"  $PY tests/e2e/run_e2e.py --wp1 . --quick --seed "$SEED"
  stage integ "통합 시나리오 C1~C3 (축소)"  $PY tests/e2e/integ_e2e.py --wp1 . --quick --seed "$SEED"
fi
if command -v node >/dev/null && (cd tests/e2e && node -e "require('playwright')") 2>/dev/null; then
  stage phone "폰 웹 종단 (아이폰 13 크기)" $PY tests/e2e/phone_e2e.py --wp1 .
else
  echo "⚠️ node/playwright 없음 — 폰 웹 시험 건너뜀"; fails=$((fails+1))
fi
echo
echo "== 끝: 실패 단계 $fails 개 · 결과 $OUT/"
exit $fails
