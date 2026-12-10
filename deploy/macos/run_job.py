#!/usr/bin/env python3
"""board-mail export·import 주기 작업 — launchd 가 파이썬을 직접 부르는 판 (run_job.sh 의 export|import 와 같은 일).

왜 따로 있나: run_job.sh 는 /bin/bash 로 시작한다. macOS 의 개인정보 보호(TCC)는 launchd 가 띄운 첫 프로그램을
「책임 프로세스」로 볼 수 있어, iCloud 폴더(Mobile Documents) 접근 권한을 /bin/bash 에 줘야 한다 — 범위가 너무 넓다.
이 파일은 plist 가 Python.app 실행 파일로 바로 시작하게 해, 권한을 그 파이썬 하나에만 주면 되게 한다.

    <Python.app 실행 파일> deploy/macos/run_job.py export|import      (환경변수는 plist 의 EnvironmentVariables)

환경변수는 run_job.sh 와 같다: BOARD_MAIL_REPO · BOARD_MAIL_URL(비면 tailscale ip) · BOARD_MAIL_BIND · BOARD_MAIL_PORT ·
BOARD_MAIL_LOG_DIR · BOARD_MAIL_HOME · BOARD_MAIL_ADMIN_TOKEN · BOARD_MAIL_EXPORT_DIR/STATE · BOARD_MAIL_IMPORT_DIR/STATE/ACK.
관리자 토큰은 값을 출력하지 않는다.
"""
import os
import pathlib
import subprocess
import sys
import time

HOME = pathlib.Path(os.environ.get("HOME") or os.path.expanduser("~"))


def ts():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def server_url():
    url = os.environ.get("BOARD_MAIL_URL", "")
    if url:
        return url
    port = os.environ.get("BOARD_MAIL_PORT", "8787")
    if os.environ.get("BOARD_MAIL_BIND", "tailscale") != "tailscale":
        return "http://127.0.0.1:%s" % port
    cands = [os.environ.get("TAILSCALE_BIN", ""), "/opt/homebrew/bin/tailscale", "/usr/local/bin/tailscale",
             "/Applications/Tailscale.app/Contents/MacOS/Tailscale"]
    ip = ""
    for c in cands:
        if c and os.path.exists(c):
            try:
                out = subprocess.run([c, "ip", "-4"], capture_output=True, text=True, timeout=15).stdout.split()
                if out and _is_ipv4(out[0]):      # launchd 에선 CLI 가 IP 대신 오류 문장을 낼 수 있다 — 형식을 확인한다
                    ip = out[0]
                    break
            except Exception:  # noqa: BLE001
                continue
    if not ip:   # 기기에 배포된 서버 주소 파일(토큰 아님)로 대체
        f = pathlib.Path(os.environ.get("BOARD_MAIL_HOME") or HOME / ".config" / "board-mail") / "server"
        if f.is_file():
            first = f.read_text(encoding="utf-8").strip().splitlines()[:1]
            if first and first[0].startswith("http"):
                return first[0].rstrip("/")
    return "http://%s:%s" % (ip or "127.0.0.1", port)


def _is_ipv4(s):
    import ipaddress
    try:
        return isinstance(ipaddress.ip_address(s), ipaddress.IPv4Address)
    except ValueError:
        return False


def admin_token():
    tok = os.environ.get("BOARD_MAIL_ADMIN_TOKEN", "")
    if tok:
        return tok
    f = pathlib.Path(os.environ.get("BOARD_MAIL_HOME") or HOME / ".config" / "board-mail") / "admin_token"
    if f.is_file():
        return f.read_text(encoding="utf-8").strip()
    try:   # 키체인 항목 board-mail-admin-token (run_job.sh 와 같은 자리)
        r = subprocess.run(["security", "find-generic-password", "-a", os.environ.get("USER", ""),
                            "-s", "board-mail-admin-token", "-w"], capture_output=True, text=True, timeout=15)
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:  # noqa: BLE001
        return ""


FULL_SYNC_EVERY = 3600       # 초 — 옛 편지의 상태 변경은 증분(--state)이 못 보므로 이만큼마다 전체 1회


def full_sync_pass(log, out_dir, appsup, now=None):
    """마지막 전체 패스가 FULL_SYNC_EVERY 초보다 오래됐으면 --state 없이 --sync-status 전체 1회. 그 종료코드(안 돌렸으면 0).
    1(다름·오류 있음)은 증분과 같은 뜻이라 그대로 돌려주되 marker 는 갱신한다(안 그러면 매 틱 전체를 돈다)."""
    marker = appsup / "export-fullsync.marker"
    now = time.time() if now is None else now
    if marker.exists() and now - marker.stat().st_mtime < FULL_SYNC_EVERY:
        return 0
    log.write("%s [export] 전체 --sync-status 패스\n" % ts())
    rc = subprocess.call([sys.executable, "tools/vault_export.py", out_dir, "--sync-status"], stdout=log, stderr=log)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(str(int(now)), encoding="utf-8")
    return rc


def main(argv):
    job = argv[1] if len(argv) > 1 else ""
    if job not in ("export", "import"):
        print("쓰는 법: run_job.py export|import", file=sys.stderr)
        return 2
    repo = pathlib.Path(os.environ.get("BOARD_MAIL_REPO") or pathlib.Path(__file__).resolve().parents[2])
    logdir = pathlib.Path(os.environ.get("BOARD_MAIL_LOG_DIR") or HOME / "Library" / "Logs" / "board-mail")
    logdir.mkdir(parents=True, exist_ok=True)
    log = open(logdir / ("%s.log" % job), "a", encoding="utf-8", buffering=1)
    os.chdir(repo)
    os.environ["BOARD_MAIL_URL"] = server_url()
    tok = admin_token()
    if not tok:
        log.write("%s [%s] 관리자 토큰 없음\n" % (ts(), job))
        return 2
    os.environ["BOARD_MAIL_ADMIN_TOKEN"] = tok
    appsup = HOME / "Library" / "Application Support" / "board-mail"
    if job == "import":
        d = os.environ.get("BOARD_MAIL_IMPORT_DIR")
        if not d:
            log.write("%s [import] BOARD_MAIL_IMPORT_DIR 가 필요하다\n" % ts())
            return 2
        state = os.environ.get("BOARD_MAIL_IMPORT_STATE") or str(appsup / "import-state.json")
        pathlib.Path(state).parent.mkdir(parents=True, exist_ok=True)
        log.write("%s [import] ← %s\n" % (ts(), d))
        cmd = [sys.executable, "tools/vault_import.py", d, "--recursive", "--state", state,
               "--ack", os.environ.get("BOARD_MAIL_IMPORT_ACK", "closed"), "--sync-status", "--quiet"]
    else:
        d = os.environ.get("BOARD_MAIL_EXPORT_DIR")
        if not d:
            log.write("%s [export] BOARD_MAIL_EXPORT_DIR 가 필요하다\n" % ts())
            return 2
        state = os.environ.get("BOARD_MAIL_EXPORT_STATE") or str(appsup / "export-state.json")
        pathlib.Path(state).parent.mkdir(parents=True, exist_ok=True)
        log.write("%s [export] → %s\n" % (ts(), d))
        cmd = [sys.executable, "tools/vault_export.py", d, "--state", state]
        if os.environ.get("BOARD_MAIL_EXPORT_SYNC") == "1":      # 서버가 닫은 편지의 볼트 파일 status 되적기(PR #43)
            cmd.append("--sync-status")
    rc = subprocess.call(cmd, stdout=log, stderr=log)
    if job == "export" and os.environ.get("BOARD_MAIL_EXPORT_SYNC") == "1":
        rc = max(rc, full_sync_pass(log, d, appsup))
    if job == "import":   # 팀 한 장(볼트) → 게시판 조직 정보. 바뀌었거나 하루 한 번만 실제로 보낸다. 실패해도 import 결과는 그대로
        teams = os.environ.get("BOARD_MAIL_TEAMS_DIR") or str(pathlib.Path(d).parent / "teams")
        if os.path.isdir(teams):
            tstate = os.environ.get("BOARD_MAIL_TEAMS_STATE") or str(appsup / "team-map-state.json")
            trc = subprocess.call([sys.executable, "tools/team_map.py", teams, "--state", tstate], stdout=log, stderr=log)
            if trc:
                log.write("%s [teams] team_map 종료코드 %d (서버가 옛 버전이면 정상)\n" % (ts(), trc))
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv))
