#!/bin/bash
# board-mail 운영 단축 — dev1 에서.
#   bash deploy/macos/ctl.sh status     # launchd 상태(실행 중 pid·마지막 종료 코드)
#   bash deploy/macos/ctl.sh restart    # 서버 즉시 재시작 (kickstart -k)
#   bash deploy/macos/ctl.sh stop       # 서버 내림 (KeepAlive 라 stop 대신 bootout)
#   bash deploy/macos/ctl.sh start      # 다시 올림
#   bash deploy/macos/ctl.sh logs       # 서버 로그 꼬리 따라가기
#   bash deploy/macos/ctl.sh health     # /v0/health
#   bash deploy/macos/ctl.sh backup     # 지금 백업 한 번
# --system 으로 깔았으면 앞에 BOARD_MAIL_DOMAIN=system 을 붙이고 sudo 로.
set -u
PREFIX=com.board-mail
DOMAIN="${BOARD_MAIL_DOMAIN:-gui/$(id -u)}"
if [ "$DOMAIN" = system ]; then DEST=/Library/LaunchDaemons; else DEST="$HOME/Library/LaunchAgents"; fi
LOGDIR="${BOARD_MAIL_LOG_DIR:-$HOME/Library/Logs/board-mail}"
PORT="${BOARD_MAIL_PORT:-8787}"

url() {
  TS="$(command -v tailscale || echo /Applications/Tailscale.app/Contents/MacOS/Tailscale)"
  IP="$("$TS" ip -4 2>/dev/null | head -n 1)"
  for u in "http://$IP:$PORT" "http://127.0.0.1:$PORT"; do
    if curl -fsS -m 3 "$u/v0/health" >/dev/null 2>&1; then echo "$u"; return; fi
  done
  echo "http://${IP:-127.0.0.1}:$PORT"
}

case "${1:-status}" in
  status)
    for j in server backup logrotate export import; do
      if launchctl print "$DOMAIN/$PREFIX.$j" >/tmp/.bm.$$ 2>/dev/null; then
        st=$(grep -E '^[[:space:]]*state = ' /tmp/.bm.$$ | head -1 | sed 's/.*= //')
        pid=$(grep -E '^[[:space:]]*pid = ' /tmp/.bm.$$ | head -1 | sed 's/.*= //')
        ex=$(grep -E 'last exit code = ' /tmp/.bm.$$ | head -1 | sed 's/.*= //')
        printf '  %-10s %-10s pid=%-7s 마지막 종료=%s\n' "$j" "${st:-?}" "${pid:--}" "${ex:--}"
      else
        printf '  %-10s (안 깔림)\n' "$j"
      fi
    done
    rm -f /tmp/.bm.$$ ;;
  restart) launchctl kickstart -k "$DOMAIN/$PREFIX.server" && echo "재시작했다" ;;
  stop) launchctl bootout "$DOMAIN/$PREFIX.server" && echo "내렸다 (start 로 다시)" ;;
  start) launchctl bootstrap "$DOMAIN" "$DEST/$PREFIX.server.plist" && echo "올렸다" ;;
  logs) tail -n 100 -F "$LOGDIR/server.log" ;;
  health) curl -fsS "$(url)/v0/health"; echo ;;
  backup) launchctl kickstart "$DOMAIN/$PREFIX.backup" && sleep 2 && tail -n 5 "$LOGDIR/backup.log" ;;
  *) sed -n '2,10p' "$0"; exit 2 ;;
esac
