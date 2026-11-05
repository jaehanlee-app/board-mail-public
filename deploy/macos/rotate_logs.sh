#!/bin/bash
# board-mail 로그 회전 — launchd(com.board-mail.logrotate)가 매시 부른다. sudo 불필요.
#
#   rotate_logs.sh [로그폴더] [최대 바이트] [보관 개수]
#   기본: ~/Library/Logs/board-mail  10485760(10MB)  7
#
# 폴더 안 *.log 가 최대 크기를 넘으면 복사 후 비우기(copytruncate):
#   server.log → server.log.1.gz → … → server.log.<보관>.gz (넘치면 지움)
# 서버는 로그를 덧붙이기(>>, O_APPEND)로 열어 두므로 비워도 이어서 처음부터 쓴다(재시작 불필요).
# 큰 로그 한 번에 몇 줄 사라질 수는 있다(복사와 비우기 사이) — 운영 로그라 허용.
set -u
DIR="${1:-${BOARD_MAIL_LOG_DIR:-$HOME/Library/Logs/board-mail}}"
MAX="${2:-${BOARD_MAIL_LOG_MAX:-10485760}}"
KEEP="${3:-${BOARD_MAIL_LOG_KEEP:-7}}"

[ -d "$DIR" ] || exit 0
for f in "$DIR"/*.log; do
  [ -f "$f" ] || continue
  size=$(wc -c <"$f" | tr -d ' ')
  [ "$size" -gt "$MAX" ] || continue
  i=$KEEP
  rm -f "$f.$KEEP.gz"
  while [ "$i" -gt 1 ]; do
    p=$((i - 1))
    [ -f "$f.$p.gz" ] && mv -f "$f.$p.gz" "$f.$i.gz"
    i=$p
  done
  cp -p "$f" "$f.1" && : >"$f" && gzip -f "$f.1"
  echo "$(date '+%Y-%m-%d %H:%M:%S') [rotate] $f ${size}B → $f.1.gz" >>"$DIR/rotate.log.txt"
done
# rotate 자신의 기록도 크게 두지 않는다
if [ -f "$DIR/rotate.log.txt" ] && [ "$(wc -c <"$DIR/rotate.log.txt" | tr -d ' ')" -gt 1048576 ]; then
  tail -n 1000 "$DIR/rotate.log.txt" >"$DIR/rotate.log.txt.tmp" && mv -f "$DIR/rotate.log.txt.tmp" "$DIR/rotate.log.txt"
fi
exit 0
