#!/bin/sh
# 컨테이너 진입점.
#   server  — DB 준비 후 서버 (듣는 주소 BOARD_MAIL_HOST, 기본 127.0.0.1)
#   backup  — 매시 온라인 백업 루프 (/data/backups, BOARD_MAIL_BACKUP_KEEP 개)
#   그 밖   — 그대로 실행 (예: python3 -m server.admin issue --admin)
set -e
cd /app
python3 -m server.admin init >/dev/null
case "${1:-server}" in
  server)
    exec python3 -m server.app --host "${BOARD_MAIL_HOST:-127.0.0.1}" --port "${BOARD_MAIL_PORT:-8787}" --web-dir /app/web ;;
  backup)
    mkdir -p /data/backups
    while true; do
      python3 -m server.backup backup --dir /data/backups --keep "${BOARD_MAIL_BACKUP_KEEP:-48}" || true
      sleep "${BOARD_MAIL_BACKUP_EVERY:-3600}"
    done ;;
  *) exec "$@" ;;
esac
