#!/bin/bash
# board-mail — dev1(맥 미니) launchd 설치기.
#
#   bash deploy/macos/install.sh                       # 기본: Tailscale IP 에만 열고, 로그인 사용자 LaunchAgent
#   bash deploy/macos/install.sh --bind serve          # 127.0.0.1 + tailscale serve(HTTPS, tailnet 안에서만)
#   bash deploy/macos/install.sh --export-dir ~/vault/_meta/handoffs-board   # 볼트 사본 5분마다
#   sudo bash deploy/macos/install.sh --system         # LaunchDaemon(로그인 안 해도 부팅 때 뜸)
#   bash deploy/macos/install.sh --dry-run --out /tmp/x  # 파일만 만들어 본다(launchctl 안 부름)
#   bash deploy/macos/install.sh --uninstall           # 내리고 plist 지움(데이터·로그는 남김)
#
# 까는 것 (라벨 접두어 com.board-mail):
#   .server     서버 상시 구동 — RunAtLoad + KeepAlive(죽으면 10초 뒤 재시작)
#   .backup     매시 정각 DB 온라인 백업 (48개 보관)
#   .logrotate  매시 30분 로그 회전 (10MB 넘으면, 7개 보관, gzip)
#   .export     (선택 --export-dir) 게시판 → 볼트 사본 증분 내보내기 (5분)
#   .import     (선택 --import-dir) 볼트 → 게시판 다리, 바뀐 파일만 (2분) — P2 시범·장애 복구
#   .ntfy       (선택 --ntfy) 폰 푸시용 ntfy 서버(brew install ntfy 가 먼저). Tailscale IP:2586 에만 열고, 서버에 푸시 설정을 건다
# 서버 토큰은 plist 에 넣지 않는다. 서버는 DB 의 해시로 토큰을 확인한다.
set -eu

HERE="$(cd "$(dirname "$0")" && pwd)"
UHOME="$HOME"                       # sudo 로 돌려도 원래 사용자 집 폴더를 쓴다
if [ -n "${SUDO_USER:-}" ]; then UHOME="$(eval echo "~$SUDO_USER")"; fi
REPO="$(cd "$HERE/../.." && pwd)"
PYTHON="$(command -v python3 || true)"
PORT=8787
BIND=tailscale
DATA="$UHOME/Library/Application Support/board-mail"
BACKUPDIR=""
BACKUPKEEP=48
LOGDIR="$UHOME/Library/Logs/board-mail"
LOGMAX=10485760
LOGKEEP=7
EXPORTDIR=""
EXPORTEVERY=300
IMPORTDIR=""
IMPORTEVERY=120
NTFY=0
NTFYPORT=2586
NTFYIP=""
SYSTEM=0
DRY=0
OUT=""
UNINSTALL=0
START=1
PREFIX=com.board-mail

usage() { sed -n '2,20p' "$0"; exit "${1:-0}"; }
while [ $# -gt 0 ]; do
  case "$1" in
    --repo) REPO="$2"; shift ;;
    --python) PYTHON="$2"; shift ;;
    --port) PORT="$2"; shift ;;
    --bind) BIND="$2"; shift ;;
    --data) DATA="$2"; shift ;;
    --backup-dir) BACKUPDIR="$2"; shift ;;
    --backup-keep) BACKUPKEEP="$2"; shift ;;
    --logs) LOGDIR="$2"; shift ;;
    --log-max) LOGMAX="$2"; shift ;;
    --log-keep) LOGKEEP="$2"; shift ;;
    --export-dir) EXPORTDIR="$2"; shift ;;
    --export-every) EXPORTEVERY="$2"; shift ;;
    --import-dir) IMPORTDIR="$2"; shift ;;
    --import-every) IMPORTEVERY="$2"; shift ;;
    --ntfy) NTFY=1 ;;
    --ntfy-port) NTFYPORT="$2"; shift ;;
    --ntfy-ip) NTFYIP="$2"; shift ;;
    --system) SYSTEM=1 ;;
    --dry-run) DRY=1 ;;
    --out) OUT="$2"; shift ;;
    --uninstall) UNINSTALL=1 ;;
    --no-start) START=0 ;;
    -h|--help) usage 0 ;;
    *) echo "모르는 옵션: $1" >&2; usage 2 ;;
  esac
  shift
done

[ "$DRY" = 1 ] && [ -z "$OUT" ] && { echo "--dry-run 에는 --out <폴더> 가 필요하다" >&2; exit 2; }
[ -n "$BACKUPDIR" ] || BACKUPDIR="$DATA/backups"
DB="$DATA/board-mail.sqlite3"
JOBS="server backup logrotate"
[ -n "$EXPORTDIR" ] && JOBS="$JOBS export"
[ -n "$IMPORTDIR" ] && JOBS="$JOBS import"
[ "$NTFY" = 1 ] && JOBS="$JOBS ntfy"
NTFYCFG="$UHOME/.config/board-mail/ntfy.json"       # 서버 푸시 설정(주제 이름 = 열쇠, 0600)
NTFYYML="$UHOME/.config/ntfy/server.yml"            # ntfy 서버 설정(0600)
NTFYBIN=""

if [ "$SYSTEM" = 1 ]; then
  DEST="${OUT:-/Library/LaunchDaemons}"
  DOMAIN=system
  RUNUSER="${SUDO_USER:-${USER:-$(id -un)}}"
else
  DEST="${OUT:-$UHOME/Library/LaunchAgents}"
  DOMAIN="gui/$(id -u)"
  RUNUSER=""
fi

lctl() {
  if [ "$DRY" = 1 ]; then echo "  (dry-run) launchctl $*"; return 0; fi
  launchctl "$@"
}

# --- 내리기 --------------------------------------------------------------------
if [ "$UNINSTALL" = 1 ]; then
  for j in server backup logrotate export import ntfy; do
    lctl bootout "$DOMAIN/$PREFIX.$j" 2>/dev/null || true
    rm -f "$DEST/$PREFIX.$j.plist"
  done
  echo "내렸다. 데이터($DATA)·로그($LOGDIR)는 남겼다."
  exit 0
fi

# --- 점검 ----------------------------------------------------------------------
[ -n "$PYTHON" ] || { echo "python3 를 못 찾았다 (--python 으로 지정)" >&2; exit 1; }
"$PYTHON" -c 'import sys; assert sys.version_info >= (3, 8), sys.version' \
  || { echo "Python 3.8 이상이 필요하다: $PYTHON" >&2; exit 1; }
[ -f "$REPO/server/app.py" ] || { echo "저장소가 아니다: $REPO" >&2; exit 1; }
case "$REPO" in
  "$HOME/Documents"*|"$HOME/Desktop"*|"$HOME/Downloads"*|*"Mobile Documents"*)
    echo "⚠️  저장소가 $REPO 에 있다. launchd 작업은 macOS 개인정보 보호(TCC) 때문에 문서·데스크탑·iCloud 폴더를"
    echo "    못 읽을 수 있다. ~/board-mail 같은 곳으로 옮기기를 권한다(또는 python3 에 전체 디스크 접근 권한)." ;;
esac
# export·import 는 /bin/bash 를 거치지 않고 Python.app 실행 파일을 launchd 가 바로 부르게 한다 — macOS 개인정보 보호(TCC)의
# 「책임 프로세스」가 그 파이썬이 되어, iCloud 볼트 접근 권한(전체 디스크 접근)을 /bin/bash 가 아닌 그 파이썬 하나에만 주면 된다.
PYAPP="$("$PYTHON" -c 'import os,sys; p=os.path.join(sys.base_prefix,"Resources","Python.app","Contents","MacOS","Python"); print(p if os.access(p,os.X_OK) else "")' 2>/dev/null || true)"
case "$BIND" in
  tailscale|serve) ;;
  0.0.0.0|::) echo "0.0.0.0 은 쓰지 않는다 — tailscale 또는 serve 를 쓰라" >&2; exit 2 ;;
esac

# 작업(백업 말고 사본·다리)이 쓸 서버 주소. tailscale 모드는 IP 가 바뀔 수 있어 비워 두고
# run_job.sh 가 실행 때마다 `tailscale ip -4` 로 정한다(서버는 그 IP 에만 열려 127.0.0.1 로는 안 닿는다).
if [ "$BIND" = tailscale ]; then
  LOCALURL=""
elif [ "$BIND" = serve ]; then
  LOCALURL="http://127.0.0.1:$PORT"
else
  LOCALURL="http://$BIND:$PORT"
fi

# --- ntfy (선택) -----------------------------------------------------------------
if [ "$NTFY" = 1 ]; then
  NTFYBIN="$(command -v ntfy || true)"
  [ -z "$NTFYBIN" ] && [ -x /opt/homebrew/bin/ntfy ] && NTFYBIN=/opt/homebrew/bin/ntfy
  [ -n "$NTFYBIN" ] || { echo "ntfy 가 없다 — brew install ntfy 를 먼저(사용자 승인 필요)" >&2; exit 1; }
  if [ -z "$NTFYIP" ]; then
    for c in tailscale /opt/homebrew/bin/tailscale /usr/local/bin/tailscale /Applications/Tailscale.app/Contents/MacOS/Tailscale; do
      NTFYIP="$("$c" ip -4 2>/dev/null | head -1 || true)"
      case "$NTFYIP" in [0-9]*.[0-9]*.[0-9]*.[0-9]*) break ;; *) NTFYIP="" ;; esac
    done
  fi
  [ -n "$NTFYIP" ] || { echo "Tailscale IP 를 못 찾았다 (--ntfy-ip 로 지정)" >&2; exit 1; }
  case "$NTFYIP" in 0.0.0.0|::|127.*) echo "ntfy 는 Tailscale IP 에만 연다: $NTFYIP" >&2; exit 2 ;; esac
  if [ "$DRY" = 0 ]; then NTFYCFG_OUT="$NTFYCFG"; NTFYYML_OUT="$NTFYYML"; else NTFYCFG_OUT="$OUT/ntfy.json"; NTFYYML_OUT="$OUT/server.yml"; fi
  mkdir -p "$(dirname "$NTFYCFG_OUT")" "$(dirname "$NTFYYML_OUT")" "$UHOME/Library/Application Support/ntfy"
  NTFYIP="$NTFYIP" NTFYPORT="$NTFYPORT" PORT="$PORT" CFG="$NTFYCFG_OUT" YML="$NTFYYML_OUT" UHOME="$UHOME" "$PYTHON" - <<'PYEOF'
import json, os, secrets
cfg, yml = os.environ["CFG"], os.environ["YML"]
ip, port = os.environ["NTFYIP"], os.environ["NTFYPORT"]
if not os.path.exists(yml):    # upstream-base-url 은 일부러 넣지 않는다(ntfy.sh 로 나가는 신호 없음 — 켜려면 사용자 결정)
    with open(yml, "w", encoding="utf-8") as f:
        f.write("base-url: http://%s:%s\nlisten-http: \"%s:%s\"\ncache-file: \"%s/Library/Application Support/ntfy/cache.db\"\ncache-duration: \"72h\"\n"
                % (ip, port, ip, port, os.environ["UHOME"]))
    os.chmod(yml, 0o600)
if not os.path.exists(cfg):    # 있으면 건드리지 않는다(주제 이름 유지)
    with open(cfg, "w", encoding="utf-8") as f:
        json.dump({"server": "http://%s:%s" % (ip, port), "topic": secrets.token_urlsafe(24), "boards": ["user"],
                   "detail": "subject", "min_impact": "", "click": "http://%s:%s/web/" % (ip, os.environ["PORT"]),
                   "max_per_minute": 30}, f, ensure_ascii=False, indent=2)
    os.chmod(cfg, 0o600)
PYEOF
  echo "  ntfy 설정 $NTFYYML_OUT · $NTFYCFG_OUT (주제 이름은 파일에만 있다)"
fi

# --- 파일 만들기 -----------------------------------------------------------------
if [ "$DRY" = 0 ]; then
  mkdir -p "$DATA" "$BACKUPDIR" "$LOGDIR"
  chmod 700 "$DATA"
fi
[ "$DRY" = 1 ] && [ -n "$OUT" ] && mkdir -p "$OUT"
mkdir -p "$DEST"
chmod +x "$HERE"/*.sh 2>/dev/null || true

render() {   # render <틀> <결과>
  REPO="$REPO" PYTHON_BIN="$PYTHON" DB="$DB" PORT="$PORT" BIND="$BIND" LOGDIR="$LOGDIR" \
  BACKUPDIR="$BACKUPDIR" BACKUPKEEP="$BACKUPKEEP" EXPORTDIR="$EXPORTDIR" IMPORTDIR="$IMPORTDIR" IMPORTEVERY="$IMPORTEVERY" LOCALURL="$LOCALURL" \
  NTFY_BIN="$NTFYBIN" NTFY_YML="$NTFYYML" NTFY_CFG="${NTFYCFG_ENV:-}" PYAPP="$PYAPP" UHOME="$UHOME" LOGMAX="$LOGMAX" LOGKEEP="$LOGKEEP" EXPORTEVERY="$EXPORTEVERY" LABEL_PREFIX="$PREFIX" RUNUSER="$RUNUSER" \
  "$PYTHON" - "$1" "$2" <<'PYEOF'
import os, sys
from xml.sax.saxutils import escape
src, dst = sys.argv[1], sys.argv[2]
t = open(src, encoding="utf-8").read()
keys = ["UHOME", "REPO", "DB", "PORT", "BIND", "LOGDIR", "BACKUPDIR", "BACKUPKEEP", "EXPORTDIR", "IMPORTDIR", "IMPORTEVERY", "LOCALURL",
        "LOGMAX", "LOGKEEP", "EXPORTEVERY", "LABEL_PREFIX", "NTFY_BIN", "NTFY_YML"]
for k in keys:
    t = t.replace("@%s@" % k, escape(os.environ[k]))
t = t.replace("@PYTHON@", escape(os.environ["PYTHON_BIN"]))
nc = os.environ.get("NTFY_CFG")      # 서버 plist 에만: 푸시 설정 파일 경로(--ntfy 일 때)
t = t.replace("@NTFY_ENV@\n", ("    <key>BOARD_MAIL_NTFY_CONFIG</key><string>%s</string>\n" % escape(nc)) if nc else "")
app = os.environ.get("PYAPP")
if app:      # Python.app 직접 호출 (export·import 만 이 자리를 쓴다)
    prog = "    <string>%s</string>\n    <string>%s/deploy/macos/run_job.py</string>" % (escape(app), escape(os.environ["REPO"]))
else:        # 못 찾으면 예전 방식(/bin/bash 껍데기)
    prog = "    <string>/bin/bash</string>\n    <string>%s/deploy/macos/run_job.sh</string>" % escape(os.environ["REPO"])
t = t.replace("@JOB_PROG@", prog)
u = os.environ.get("RUNUSER")
t = t.replace("@USERNAME_KEY@\n", ("  <key>UserName</key><string>%s</string>\n" % escape(u)) if u else "")
import re
left = re.findall(r"@[A-Z_]+@", t)
assert not left, "채우지 못한 자리: %s" % left
import plistlib
plistlib.loads(t.encode("utf-8"))           # 문법 확인
open(dst, "w", encoding="utf-8").write(t)
PYEOF
}

[ "$NTFY" = 1 ] && NTFYCFG_ENV="$NTFYCFG"
for j in $JOBS; do
  render "$HERE/$PREFIX.$j.plist.in" "$DEST/$PREFIX.$j.plist"
  [ "$SYSTEM" = 1 ] && [ "$DRY" = 0 ] && chown root:wheel "$DEST/$PREFIX.$j.plist" && chmod 644 "$DEST/$PREFIX.$j.plist"
  echo "  만듦 $DEST/$PREFIX.$j.plist"
done
[ "$DRY" = 1 ] && [ -n "$OUT" ] && cp "$HERE/run_server.sh" "$HERE/run_job.sh" "$HERE/rotate_logs.sh" "$OUT/" 2>/dev/null || true

# DB 준비(없으면 만든다 — 있으면 그대로)
if [ "$DRY" = 0 ]; then
  (cd "$REPO" && BOARD_MAIL_DB="$DB" "$PYTHON" -m server.admin init >/dev/null)
  [ "$SYSTEM" = 1 ] && [ -n "$RUNUSER" ] && chown -R "$RUNUSER" "$DATA" "$LOGDIR" 2>/dev/null || true
fi

# --- 올리기 ----------------------------------------------------------------------
if [ "$START" = 1 ]; then
  for j in $JOBS; do
    lctl bootout "$DOMAIN/$PREFIX.$j" 2>/dev/null || true
    # bootout 은 비동기로 끝날 수 있다 — 내려갈 때까지(최대 10초) 기다린 뒤 올린다
    if [ "$DRY" = 0 ]; then
      n=0
      while launchctl print "$DOMAIN/$PREFIX.$j" >/dev/null 2>&1 && [ "$n" -lt 20 ]; do sleep 0.5; n=$((n + 1)); done
    fi
    lctl enable "$DOMAIN/$PREFIX.$j" || true          # 예전에 disable 됐으면 bootstrap 이 거절한다 — 먼저 켠다
    if ! lctl bootstrap "$DOMAIN" "$DEST/$PREFIX.$j.plist"; then
      sleep 2
      lctl bootstrap "$DOMAIN" "$DEST/$PREFIX.$j.plist" || { echo "⚠️  $PREFIX.$j 올리기 실패 — bash $HERE/ctl.sh status 로 보라" >&2; }
    fi
  done
fi

if [ "$BIND" = serve ]; then
  TS="$(command -v tailscale || ls /Applications/Tailscale.app/Contents/MacOS/Tailscale 2>/dev/null || true)"
  CMD="\"$TS\" serve --bg --https=443 http://127.0.0.1:$PORT"
  if [ "$DRY" = 1 ] || [ -z "$TS" ]; then
    echo "  tailscale serve 를 켜라: $CMD"
  else
    eval "$CMD" || echo "  ⚠️ tailscale serve 실패 — 관리 콘솔에서 HTTPS 인증서를 켰는지 보라. 명령: $CMD"
  fi
fi

if [ "$DRY" = 0 ] && [ "$START" = 1 ]; then
  sleep 3
  if [ "$BIND" = tailscale ]; then
    TS="$(command -v tailscale || echo /Applications/Tailscale.app/Contents/MacOS/Tailscale)"
    IP="$("$TS" ip -4 2>/dev/null | head -n 1 || true)"
    URL="http://${IP:-?}:$PORT"
  else
    URL="$LOCALURL"
  fi
  if curl -fsS "$URL/v0/health" >/dev/null 2>&1; then
    echo "✅ 서버 응답: $URL/v0/health"
  else
    echo "⚠️  아직 응답 없음: $URL — bash $HERE/ctl.sh logs 로 보라 (Tailscale 이 늦게 뜨면 저절로 다시 시도한다)"
  fi
fi

cat <<EOF

다음 할 일
  1. 관리자 토큰(폰·가져오기용):  cd "$REPO" && BOARD_MAIL_DB="$DB" $PYTHON -m server.admin issue --admin --label phone
  2. 직원 토큰 일괄 발급:         cd "$REPO" && BOARD_MAIL_DB="$DB" $PYTHON tools/provision.py check roster.csv
  3. 상태·재시작·로그:            bash "$HERE/ctl.sh" status | restart | logs | health
EOF
