#!/bin/bash
# board-mail 주기 작업 껍데기 — launchd(backup·export)가 부른다.
#
#   run_job.sh backup        # 서버 DB 온라인 백업 (BOARD_MAIL_BACKUP_DIR, BOARD_MAIL_BACKUP_KEEP)
#   run_job.sh export        # 게시판 → 볼트 사본 (BOARD_MAIL_EXPORT_DIR, 증분 커서 파일)
#   run_job.sh import        # 볼트 → 게시판 다리 (BOARD_MAIL_IMPORT_DIR, 바뀐 파일만) — P2 시범·장애 복구용
#
# export·import 는 관리자 토큰이 필요하다: ~/.config/board-mail/admin_token (0600) 또는
# 키체인 항목 board-mail-admin-token (security add-generic-password -s board-mail-admin-token …).
set -u
REPO="${BOARD_MAIL_REPO:-$(cd "$(dirname "$0")/../.." && pwd)}"
PY="${BOARD_MAIL_PYTHON:-python3}"
LOGDIR="${BOARD_MAIL_LOG_DIR:-$HOME/Library/Logs/board-mail}"
mkdir -p "$LOGDIR"
cd "$REPO" || exit 1
ts() { date '+%Y-%m-%d %H:%M:%S'; }

# 서버 주소: BOARD_MAIL_URL 이 비었으면 듣는 방식대로 정한다. tailscale 모드의 서버는 100.x 에만 열린다.
if [ -z "${BOARD_MAIL_URL:-}" ]; then
  if [ "${BOARD_MAIL_BIND:-tailscale}" = tailscale ]; then
    TS="${TAILSCALE_BIN:-}"
    if [ -z "$TS" ]; then
      for c in tailscale /opt/homebrew/bin/tailscale /usr/local/bin/tailscale /Applications/Tailscale.app/Contents/MacOS/Tailscale; do
        if command -v "$c" >/dev/null 2>&1; then TS="$(command -v "$c")"; break; fi
      done
    fi
    IP="$([ -n "$TS" ] && "$TS" ip -4 2>/dev/null | head -n 1)"
    BOARD_MAIL_URL="http://${IP:-127.0.0.1}:${BOARD_MAIL_PORT:-8787}"
  else
    BOARD_MAIL_URL="http://127.0.0.1:${BOARD_MAIL_PORT:-8787}"
  fi
fi
export BOARD_MAIL_URL

case "${1:-}" in
  backup)
    exec >>"$LOGDIR/backup.log" 2>&1
    echo "$(ts) [backup] 시작"
    exec "$PY" -m server.backup backup --keep "${BOARD_MAIL_BACKUP_KEEP:-48}" \
      ${BOARD_MAIL_BACKUP_DIR:+--dir "$BOARD_MAIL_BACKUP_DIR"} ;;
  export|import)
    exec >>"$LOGDIR/$1.log" 2>&1
    if [ -z "${BOARD_MAIL_ADMIN_TOKEN:-}" ]; then
      f="${BOARD_MAIL_HOME:-$HOME/.config/board-mail}/admin_token"
      if [ -f "$f" ]; then
        BOARD_MAIL_ADMIN_TOKEN="$(cat "$f")"
      elif command -v security >/dev/null 2>&1; then
        BOARD_MAIL_ADMIN_TOKEN="$(security find-generic-password -a "$USER" -s board-mail-admin-token -w 2>/dev/null || true)"
      fi
    fi
    if [ -z "${BOARD_MAIL_ADMIN_TOKEN:-}" ]; then echo "$(ts) [$1] 관리자 토큰 없음"; exit 2; fi
    export BOARD_MAIL_ADMIN_TOKEN
    if [ "$1" = import ]; then
      : "${BOARD_MAIL_IMPORT_DIR:?BOARD_MAIL_IMPORT_DIR 가 필요하다}"
      STATE="${BOARD_MAIL_IMPORT_STATE:-$HOME/Library/Application Support/board-mail/import-state.json}"
      mkdir -p "$(dirname "$STATE")"
      echo "$(ts) [import] ← $BOARD_MAIL_IMPORT_DIR"
      exec "$PY" tools/vault_import.py "$BOARD_MAIL_IMPORT_DIR" --recursive --state "$STATE" --ack "${BOARD_MAIL_IMPORT_ACK:-closed}" --sync-status --quiet
    fi
    : "${BOARD_MAIL_EXPORT_DIR:?BOARD_MAIL_EXPORT_DIR 가 필요하다}"
    STATE="${BOARD_MAIL_EXPORT_STATE:-$HOME/Library/Application Support/board-mail/export-state.json}"
    mkdir -p "$(dirname "$STATE")"
    echo "$(ts) [export] → $BOARD_MAIL_EXPORT_DIR"
    exec "$PY" tools/vault_export.py "$BOARD_MAIL_EXPORT_DIR" --state "$STATE" ;;
  *) echo "쓰는 법: run_job.sh backup|export|import" >&2; exit 2 ;;
esac
