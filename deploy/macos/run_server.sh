#!/bin/bash
# board-mail 서버 실행 껍데기 — launchd(com.board-mail.server)가 부른다. 손으로 돌려도 된다.
#
# 하는 일
#  1. 듣는 주소를 정한다 (BOARD_MAIL_BIND):
#       tailscale (기본) — `tailscale ip -4` 의 100.x 주소에만 연다. Tailscale 이 아직 안 떴으면
#                          최대 BOARD_MAIL_WAIT_TS 초(기본 120) 기다리고, 그래도 없으면 1 로 끝낸다
#                          → launchd 가 ThrottleInterval 뒤 다시 부른다(부팅 직후 순서 문제 해결).
#       serve            — 127.0.0.1 에만 연다. 바깥은 `tailscale serve` 가 HTTPS 로 tailnet 에만 낸다.
#       <IP>             — 그 주소 그대로 (시험용).
#  2. 로그를 BOARD_MAIL_LOG 에 **덧붙이기(>>)** 로 쓴다 → rotate_logs.sh 가 잘라 내도 안전.
#  3. python3 -m server.app 으로 exec (launchd 가 서버 프로세스를 직접 지켜본다).
set -u

REPO="${BOARD_MAIL_REPO:-$(cd "$(dirname "$0")/../.." && pwd)}"
PY="${BOARD_MAIL_PYTHON:-python3}"
PORT="${BOARD_MAIL_PORT:-8787}"
BIND="${BOARD_MAIL_BIND:-tailscale}"
LOG="${BOARD_MAIL_LOG:-$HOME/Library/Logs/board-mail/server.log}"
WAIT_TS="${BOARD_MAIL_WAIT_TS:-120}"

mkdir -p "$(dirname "$LOG")"
exec >>"$LOG" 2>&1

ts() { date '+%Y-%m-%d %H:%M:%S'; }

tailscale_bin() {
  if [ -n "${TAILSCALE_BIN:-}" ]; then echo "$TAILSCALE_BIN"; return; fi
  for c in tailscale /opt/homebrew/bin/tailscale /usr/local/bin/tailscale \
           /Applications/Tailscale.app/Contents/MacOS/Tailscale; do
    if command -v "$c" >/dev/null 2>&1; then command -v "$c"; return; fi
  done
}

case "$BIND" in
  tailscale)
    TS="$(tailscale_bin)"
    if [ -z "$TS" ]; then
      echo "$(ts) [run_server] tailscale 명령을 못 찾았다 (TAILSCALE_BIN 으로 지정)"; exit 1
    fi
    HOST=""
    waited=0
    while [ "$waited" -le "$WAIT_TS" ]; do
      HOST="$("$TS" ip -4 2>/dev/null | head -n 1)"
      case "$HOST" in 100.*) break ;; *) HOST="" ;; esac
      sleep 5; waited=$((waited + 5))
    done
    if [ -z "$HOST" ]; then
      echo "$(ts) [run_server] Tailscale IP 없음 (${WAIT_TS}초 기다림) — launchd 가 다시 부른다"; exit 1
    fi ;;
  serve) HOST="127.0.0.1" ;;
  *) HOST="$BIND" ;;
esac

cd "$REPO" || { echo "$(ts) [run_server] 저장소가 없다: $REPO"; exit 1; }
echo "$(ts) [run_server] 시작 host=$HOST port=$PORT db=${BOARD_MAIL_DB:-기본} python=$PY"
exec "$PY" -m server.app --host "$HOST" --port "$PORT"
