#!/bin/bash
# board-mail 서버 — macOS(dev1) launchd 상시 구동 설치.
#
#   bash server/install_macos.sh                 # 설치(또는 다시 설치) 후 시작·확인
#   bash server/install_macos.sh --host 100.x.y.z --port 8787
#   bash server/install_macos.sh --system        # 로그인 없이도 도는 LaunchDaemon (sudo 필요)
#   bash server/install_macos.sh --status        # 상태
#   bash server/install_macos.sh --uninstall     # 내리고 plist 지움 (DB·백업은 남김)
#   bash server/install_macos.sh --dry-run       # 무엇을 할지만 보여 줌(plist 내용 출력)
#
# 만드는 것
#   <LaunchAgents 또는 LaunchDaemons>/com.board-mail.server.plist   서버 (죽으면 다시 띄움)
#   <LaunchAgents 또는 LaunchDaemons>/com.board-mail.backup.plist   매시 정각 백업 (--keep 개수)
#   <데이터 폴더>/board-mail.sqlite3, backups/, logs/
#     logs/server.log    접근·오류 로그 — 서버가 10MB × 7 개로 스스로 회전
#     logs/launchd.log   시작 줄·죽을 때 출력(작다)
# 토큰·비밀은 plist 에 넣지 않는다. 푸시(ntfy)를 쓰려면 <데이터 폴더>/ntfy.json (chmod 600) 을
# 만들고 --ntfy 로 설치한다 (server/README.md §7).
set -euo pipefail

LABEL=com.board-mail.server
BLABEL=com.board-mail.backup
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="$(command -v python3 || echo /usr/bin/python3)"
HOST=""
PORT=8787
KEEP=48
SYSTEM=0
ACTION=install
DRY=0
NTFY=0
DATA=""
PREFIX=""          # 시험용: plist 를 이 폴더에 쓴다(launchctl 은 부르지 않는다)
RUN_USER="$(id -un)"

usage() { sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }

while [ $# -gt 0 ]; do
  case "$1" in
    --host) HOST="$2"; shift 2;;
    --port) PORT="$2"; shift 2;;
    --data) DATA="$2"; shift 2;;
    --python) PY="$2"; shift 2;;
    --keep) KEEP="$2"; shift 2;;
    --system) SYSTEM=1; shift;;
    --ntfy) NTFY=1; shift;;
    --user) RUN_USER="$2"; shift 2;;
    --uninstall) ACTION=uninstall; shift;;
    --status) ACTION=status; shift;;
    --dry-run) DRY=1; shift;;
    --prefix) PREFIX="$2"; shift 2;;
    -h|--help) usage 0;;
    *) echo "모르는 옵션: $1" >&2; usage 2;;
  esac
done

if [ "$SYSTEM" = 1 ]; then
  PLIST_DIR=/Library/LaunchDaemons
  DOMAIN=system
  : "${DATA:=/usr/local/var/board-mail}"
else
  PLIST_DIR="$HOME/Library/LaunchAgents"
  DOMAIN="gui/$(id -u)"
  : "${DATA:=$HOME/Library/Application Support/board-mail}"
fi
[ -n "$PREFIX" ] && PLIST_DIR="$PREFIX"
DB="$DATA/board-mail.sqlite3"
LOGS="$DATA/logs"
SPLIST="$PLIST_DIR/$LABEL.plist"
BPLIST="$PLIST_DIR/$BLABEL.plist"

say() { echo "board-mail: $*"; }
run() { if [ "$DRY" = 1 ]; then echo "  (dry-run) $*"; else "$@"; fi; }
have_launchctl() { [ -z "$PREFIX" ] && command -v launchctl >/dev/null 2>&1; }

if [ -z "$HOST" ]; then
  if command -v tailscale >/dev/null 2>&1 && tailscale ip -4 >/dev/null 2>&1; then
    HOST="$(tailscale ip -4 | head -1)"
  elif [ -x /Applications/Tailscale.app/Contents/MacOS/Tailscale ] && \
       /Applications/Tailscale.app/Contents/MacOS/Tailscale ip -4 >/dev/null 2>&1; then
    HOST="$(/Applications/Tailscale.app/Contents/MacOS/Tailscale ip -4 | head -1)"
  else
    HOST=127.0.0.1
    say "Tailscale IP 를 못 찾아 127.0.0.1 로 연다 (--host 로 바꿀 것)"
  fi
fi

xml_escape() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }

server_plist() {
  local ntfy_args=""
  if [ "$NTFY" = 1 ]; then
    ntfy_args="    <string>--ntfy-config</string><string>$(xml_escape "$DATA/ntfy.json")</string>"
  fi
  local user_key=""
  [ "$SYSTEM" = 1 ] && user_key="  <key>UserName</key><string>$(xml_escape "$RUN_USER")</string>"
  cat <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
$user_key
  <key>WorkingDirectory</key><string>$(xml_escape "$REPO")</string>
  <key>ProgramArguments</key>
  <array>
    <string>$(xml_escape "$PY")</string><string>-m</string><string>server.app</string>
    <string>--host</string><string>$(xml_escape "$HOST")</string>
    <string>--port</string><string>$(xml_escape "$PORT")</string>
    <string>--db</string><string>$(xml_escape "$DB")</string>
    <string>--log-file</string><string>$(xml_escape "$LOGS/server.log")</string>
    <string>--log-max-mb</string><string>10</string>
    <string>--log-backups</string><string>7</string>
$ntfy_args
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PYTHONUNBUFFERED</key><string>1</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>5</integer>
  <key>ProcessType</key><string>Interactive</string>
  <key>SoftResourceLimits</key><dict><key>NumberOfFiles</key><integer>4096</integer></dict>
  <key>StandardOutPath</key><string>$(xml_escape "$LOGS/launchd.log")</string>
  <key>StandardErrorPath</key><string>$(xml_escape "$LOGS/launchd.log")</string>
</dict>
</plist>
EOF
}

backup_plist() {
  local user_key=""
  [ "$SYSTEM" = 1 ] && user_key="  <key>UserName</key><string>$(xml_escape "$RUN_USER")</string>"
  cat <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$BLABEL</string>
$user_key
  <key>WorkingDirectory</key><string>$(xml_escape "$REPO")</string>
  <key>ProgramArguments</key>
  <array>
    <string>$(xml_escape "$PY")</string><string>-m</string><string>server.backup</string>
    <string>backup</string>
    <string>--db</string><string>$(xml_escape "$DB")</string>
    <string>--dir</string><string>$(xml_escape "$DATA/backups")</string>
    <string>--keep</string><string>$(xml_escape "$KEEP")</string>
  </array>
  <key>StartCalendarInterval</key><dict><key>Minute</key><integer>0</integer></dict>
  <key>StandardOutPath</key><string>$(xml_escape "$LOGS/backup.log")</string>
  <key>StandardErrorPath</key><string>$(xml_escape "$LOGS/backup.log")</string>
</dict>
</plist>
EOF
}

unload() {
  local label="$1" plist="$2"
  if have_launchctl; then
    run launchctl bootout "$DOMAIN/$label" 2>/dev/null || run launchctl unload "$plist" 2>/dev/null || true
  fi
}

load() {
  local plist="$1"
  if have_launchctl; then
    run launchctl bootstrap "$DOMAIN" "$plist" 2>/dev/null || run launchctl load -w "$plist"
  fi
}

write_plist() {
  local path="$1" content="$2"
  if [ "$DRY" = 1 ]; then
    echo "----- $path"; echo "$content"; return
  fi
  local tmp="$path.tmp.$$"
  printf '%s\n' "$content" > "$tmp"
  if command -v plutil >/dev/null 2>&1; then plutil -lint "$tmp" >/dev/null; fi
  mv "$tmp" "$path"
  chmod 644 "$path"
}

health() {
  local url="http://$HOST:$PORT/v0/health" i
  for i in $(seq 1 30); do
    if out="$(curl -fsS --max-time 2 "$url" 2>/dev/null)"; then echo "$out"; return 0; fi
    sleep 0.5
  done
  return 1
}

case "$ACTION" in
  status)
    if have_launchctl; then launchctl print "$DOMAIN/$LABEL" 2>/dev/null | grep -E "state|pid|last exit" || echo "서버 등록 안 됨"; fi
    health || echo "health 응답 없음 ($HOST:$PORT)"
    exit 0;;
  uninstall)
    unload "$LABEL" "$SPLIST"; unload "$BLABEL" "$BPLIST"
    run rm -f "$SPLIST" "$BPLIST"
    say "내렸다. DB·백업은 남겼다: $DATA"
    exit 0;;
esac

# --- 설치 ---------------------------------------------------------------------
"$PY" -c 'import sys; assert sys.version_info >= (3, 8), sys.version' \
  || { echo "Python 3.8 이상이 필요하다: $PY" >&2; exit 2; }
say "저장소 $REPO · python $PY · $HOST:$PORT · 데이터 $DATA · $([ "$SYSTEM" = 1 ] && echo LaunchDaemon || echo LaunchAgent)"
if [ "$NTFY" = 1 ] && [ ! -f "$DATA/ntfy.json" ] && [ "$DRY" = 0 ]; then
  echo "--ntfy 인데 $DATA/ntfy.json 이 없다 (server/README.md §7)" >&2; exit 2
fi
run mkdir -p "$DATA/backups" "$LOGS" "$PLIST_DIR"
run chmod 700 "$DATA"
(cd "$REPO" && run "$PY" -m server.admin --db "$DB" init)
unload "$LABEL" "$SPLIST"; unload "$BLABEL" "$BPLIST"
write_plist "$SPLIST" "$(server_plist)"
write_plist "$BPLIST" "$(backup_plist)"
load "$SPLIST"; load "$BPLIST"
if have_launchctl && [ "$DRY" = 0 ]; then
  if out="$(health)"; then
    say "떴다: $out"
  else
    say "health 응답이 없다 — 로그를 봐라: $LOGS/server.log"; exit 1
  fi
fi
cat <<EOF

다음 할 일
  관리자 토큰(폰):  "$REPO/server/board-admin" --db "$DB" token issue --admin --label phone
  게시판 만들기:    "$REPO/server/board-admin" --db "$DB" board create role:coordinator --token --label dev2
  통계:             "$REPO/server/board-admin" --db "$DB" stats
  폰 웹:            http://$HOST:$PORT/web/
  로그:             tail -f "$LOGS/server.log"
  상태·제거:        bash server/install_macos.sh --status | --uninstall
EOF
