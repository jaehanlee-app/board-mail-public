#!/usr/bin/env bash
# 통합 다시 맞추기 (세션 F): 작업 브랜치들을 fetch 해서 integration 에 차례로 합치고 시험 전부를 돌린다.
# 충돌이 나면 거기서 멈춘다(수동 해결). 쓰는 법: tools/resync.sh
set -u
cd "$(dirname "$0")/.."
BRANCHES="${BRANCHES:-wp1-server wp2-client wp3-web perf-fixes ops-migration e2e-tests}"
git fetch -q origin $BRANCHES || exit 3
for b in $BRANCHES; do
  n=$(git rev-list --count HEAD..origin/$b)
  [ "$n" = 0 ] && { echo "$b: 새 커밋 없음"; continue; }
  echo "== $b: 새 커밋 $n"; git log --oneline HEAD..origin/$b
  if ! git merge -q --no-edit -m "통합: $b 최신($(git rev-parse --short origin/$b)) 다시 합침" origin/$b; then
    echo "!! 충돌: $(git diff --name-only --diff-filter=U | tr '\n' ' ')"; exit 1
  fi
done
find . -name __pycache__ -type d -prune -exec rm -rf {} +
rc=0
for s in server/tests client/tests tests/contract; do
  out=$(timeout 600 python3 -m unittest discover -s $s -t . 2>&1 | tail -3)
  echo "-- $s: $(echo "$out" | grep -E '^(OK|FAILED)')"
  echo "$out" | grep -q '^OK' || rc=2
done
exit $rc
