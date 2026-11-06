#!/bin/sh
# board_watch_loop.sh — board_watch.py 자동 재장전 래퍼 (WP2, 세션 B)
#
# board_watch.py 는 새 편지가 오면 요약을 찍고 끝난다(= Claude Code 백그라운드 명령 종료로 세션 깨움).
# 이 래퍼는 끝날 때마다 바로 다시 건다 → 끝나지 않고 깨움 요약을 계속 흘려보낸다.
#   쓰는 곳: ① Claude Code Monitor(출력 줄마다 세션에 알림) ② 사람이 터미널로 지켜볼 때 ③ 알림 훅.
#   Claude Code run_in_background 「종료로 깨우기」에는 쓰지 않는다 — 래퍼는 끝나지 않으므로 세션이 안 깬다.
#   (그때는 board_watch.py 를 직접 걸고, 깨면 재장전한다. client/CLAUDE_CODE.md)
#
# 쓰는 법:
#   sh client/board_watch_loop.sh role:coordinator [board_watch.py 옵션 ...]
#   BOARD_LOOP_MAX=3 sh client/board_watch_loop.sh role:coordinator          # 깨움 3번 뒤 끝
#   BOARD_LOOP_ON_WAKE='osascript -e "display notification \"편지\""' sh client/board_watch_loop.sh role:coordinator
#       → 깰 때마다 그 명령을 실행(깨움 요약을 표준입력으로 준다)
#
# board_watch.py 종료 코드에 따라:
#   0 깨움 → 요약을 내보내고 바로 재장전      2 토큰·인증 오류 → 멈춤(고쳐야 함)
#   3 같은 주소 감시가 이미 있음 → 멈춤        130 Ctrl-C → 멈춤
#   그 밖(파이썬 오류 등) → 2·4·8…60초 쉬고 다시
# 표준 sh 만 쓴다(macOS·Linux·WSL·Git Bash). Windows 기본 셸에서는 board_watch.py 를 직접 건다.

if [ $# -lt 1 ]; then
  sed -n '2,25p' "$0"
  exit 2
fi

HERE=$(cd "$(dirname "$0")" && pwd)
PY=${BOARD_PYTHON:-}
if [ -z "$PY" ]; then
  if command -v python3 >/dev/null 2>&1; then PY=python3; else PY=python; fi
fi
MAX=${BOARD_LOOP_MAX:-0}
n=0
backoff=2
trap 'echo "⏹ 감시 루프 중단" >&2; exit 130' INT TERM

while :; do
  out=$("$PY" "$HERE/board_watch.py" "$@")
  rc=$?
  case $rc in
    0)
      n=$((n + 1))
      backoff=2
      printf '%s\n' "$out"
      echo "──── 깨움 #$n $(date '+%H:%M:%S') — 자동 재장전" >&2
      if [ -n "${BOARD_LOOP_ON_WAKE:-}" ]; then
        printf '%s\n' "$out" | sh -c "$BOARD_LOOP_ON_WAKE" || echo "⚠️ ON_WAKE 훅 실패" >&2
      fi
      case " $* " in *" --once "*) exit 0 ;; esac
      if [ "$MAX" -gt 0 ] && [ "$n" -ge "$MAX" ]; then exit 0; fi
      ;;
    2|3|130)
      printf '%s\n' "$out"
      echo "⏹ board_watch 종료 코드 $rc — 루프를 멈춘다" >&2
      exit $rc
      ;;
    *)
      printf '%s\n' "$out"
      echo "⚠️ board_watch 종료 코드 $rc — ${backoff}초 뒤 다시" >&2
      sleep "$backoff"
      backoff=$((backoff * 2))
      [ "$backoff" -gt 60 ] && backoff=60
      ;;
  esac
done
