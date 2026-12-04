#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""install_team_board — 팀 내부 게시판 설치 한 줄 (표준 라이브러리만, macOS launchd).

    python3 tools/install_team_board.py --team tfm --members addresses.txt --main-url http://100.x.y.z:8787 --lead proj:p36

만드는 것(다시 돌려도 안전 — 이미 있는 토큰·포트는 그대로 둔다)
  <data>/                 board-mail.sqlite3 · logs/ · team.json · members.txt · roster.csv · relay-state/
  <team-home>/            server(팀 주소) · tokens/<주소>(팀 토큰, 0600) · admin_token(0600) · team_env.sh
  LaunchAgents            com.board-mail.team-<팀>.server / .relay / .guard   (서버·중계기 KeepAlive, 탐지기 10분마다)
팀원 세션은 `source <team-home>/team_env.sh` 로 BOARD_MAIL_HOME 만 바꾸면 기존 클라이언트가 팀 게시판을 본다.
중계기는 본 게시판 토큰을 `--main-tokens`(기본 ~/.config/board-mail/tokens)에서 읽는다 — **본 관리자 토큰은 쓰지 않는다.**

옵션: --device 이름(끊김 탐지 명단용, 기본 호스트명) · --data DIR · --team-home DIR · --python 경로 · --no-start(plist 만) ·
      --prefix DIR(시험용: plist 를 이 폴더에 쓰고 launchctl 은 안 부른다) · --dry-run · --uninstall(데이터·토큰 보존) · --check(점검만)
"""
import argparse
import json
import os
import plistlib
import socket
import subprocess
import sys
import time
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "client"))

RELAY_ADDR = "role:r28"
GUARD_ADDR = "role:r26"


def say(m):
    print(m, flush=True)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def read_members(path):
    out = []
    with open(path, encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if ln and not ln.startswith("#") and not ln.lower().startswith("address"):
                ad = ln.split(",")[0].strip()
                if ad and ad not in out:
                    out.append(ad)
    return out


def url_addr(a):
    return a.replace(":", "__", 1)


def write_private(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, 0o600)


def job(label, args, env, workdir, out_path, keepalive=True, interval=None):
    d = {"Label": label, "ProgramArguments": args, "WorkingDirectory": workdir, "EnvironmentVariables": env,
         "RunAtLoad": True, "StandardOutPath": out_path, "StandardErrorPath": out_path}
    if keepalive:
        d["KeepAlive"] = True
        d["ThrottleInterval"] = 10
    if interval:
        d["StartInterval"] = interval
    return d


def layout(a):
    home = os.path.expanduser("~")
    data = a.data or os.path.join(home, "Library", "Application Support", "board-mail-team", a.team)
    th = a.team_home or os.path.join(home, ".config", "board-mail-team", a.team)
    return data, th


def labels(team):
    return [f"com.board-mail.team-{team}.{k}" for k in ("server", "relay", "guard")]


def launch_dir(a):
    return a.prefix or os.path.join(os.path.expanduser("~"), "Library", "LaunchAgents")


def launchctl(*args):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def uid():
    return str(os.getuid())


def wait_health(url, secs=15):
    end = time.time() + secs
    while time.time() < end:
        try:
            with urllib.request.urlopen(url + "/v0/health", timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:  # noqa: BLE001
            time.sleep(0.4)
    return False


def install(a):
    data, th = layout(a)
    members = read_members(a.members)
    if not members:
        say("❌ 팀원 목록이 비었다")
        return 2
    lead = a.lead or members[0]
    if lead not in members:
        say(f"❌ --lead {lead} 는 팀원 목록에 있어야 한다(팀 안 주소로 요약 편지를 받는다)")
        return 2
    device = a.device or socket.gethostname().split(".")[0]
    py = a.python or sys.executable
    cfg_path = os.path.join(data, "team.json")
    cfg = {}
    if os.path.exists(cfg_path):
        with open(cfg_path, encoding="utf-8") as f:
            cfg = json.load(f)
    port = cfg.get("port") or free_port()
    url = f"http://127.0.0.1:{port}"
    tokdir = os.path.join(th, "tokens")
    main_tokens = a.main_tokens or os.path.join(os.path.expanduser("~"), ".config", "board-mail", "tokens")
    ld = launch_dir(a)
    plans = [
        f"데이터 폴더      {data}", f"팀 설정 폴더    {th}", f"팀 게시판       {url} (루프백 전용)",
        f"팀원 {len(members)}명      " + ", ".join(members), f"요약 편지 수신  {lead}", f"본 게시판       {a.main_url}",
        f"launchd 파일    {ld}/ 아래 " + " · ".join(x + ".plist" for x in labels(a.team)),
    ]
    say("📦 팀 게시판 설치 계획\n  " + "\n  ".join(plans))
    if a.dry_run:
        say("(dry-run — 아무것도 만들지 않았다)")
        return 0
    for d in (data, os.path.join(data, "logs"), os.path.join(data, "relay-state"), th, tokdir):
        os.makedirs(d, exist_ok=True)
    os.chmod(th, 0o700)
    os.chmod(tokdir, 0o700)
    # 팀 DB — 게시판·토큰 (이미 있는 토큰 파일은 그대로)
    from server.store import Store
    st = Store(os.path.join(data, "board-mail.sqlite3"))
    new = 0
    for ad in members + [RELAY_ADDR, GUARD_ADDR]:
        tf = os.path.join(tokdir, url_addr(ad))
        if os.path.exists(tf):
            continue
        try:
            st.create_board(ad)
        except Exception:  # noqa: BLE001 — 이미 있는 게시판
            pass
        write_private(tf, st.issue_token(ad)["token"])
        new += 1
    af = os.path.join(th, "admin_token")
    if not os.path.exists(af):
        write_private(af, st.issue_token(admin=True, label=f"team-{a.team}")["token"])
        new += 1
    st.close()
    write_private(os.path.join(th, "server"), url + "\n")
    with open(os.path.join(th, "team_env.sh"), "w", encoding="utf-8") as f:
        f.write(f"# 팀 {a.team} 게시판을 보게 한다 — 세션에서: source {th}/team_env.sh\n"
                f"export BOARD_MAIL_HOME='{th}'\nexport BOARD_URL='{url}'\n")
    with open(os.path.join(data, "members.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(members) + "\n")
    with open(os.path.join(data, "roster.csv"), "w", encoding="utf-8") as f:
        f.write("address,device\n" + "".join(f"{x},{device}\n" for x in members + [RELAY_ADDR]))
    cfg = {"team": a.team, "port": port, "url": url, "device": device, "main_url": a.main_url, "lead": lead,
           "members": members, "data": data, "team_home": th, "main_tokens": main_tokens}
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)
    # launchd
    env = {"PYTHONPATH": REPO, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1", "LANG": "ko_KR.UTF-8",
           "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin", "HOME": os.path.expanduser("~")}
    lg = os.path.join(data, "logs")
    sl, rl, gl = labels(a.team)
    jobs = [
        job(sl, [py, "-m", "server.app", "--host", "127.0.0.1", "--port", str(port),
                 "--db", os.path.join(data, "board-mail.sqlite3"), "--log-file", os.path.join(lg, "server.log"), "--quiet"],
            env, REPO, os.path.join(lg, "server.launchd.log")),
        job(rl, [py, os.path.join(REPO, "client", "team_relay.py"), "--team-url", url, "--team-admin-token-file", af,
                 "--main-url", a.main_url, "--members-file", os.path.join(data, "members.txt"),
                 "--main-tokens", main_tokens, "--state-dir", os.path.join(data, "relay-state"), "--team", a.team],
            env, REPO, os.path.join(lg, "relay.log")),
        # 탐지기는 관리자 토큰을 <BOARD_MAIL_HOME>/admin_token 에서 읽는다(명령줄에 안 둔다)
        job(gl, [py, os.path.join(REPO, "client", "watch_guard.py"), "--roster", os.path.join(data, "roster.csv"),
                 "--from", GUARD_ADDR, "--lead", lead, "--redirect", f"{RELAY_ADDR}={lead}"],
            dict(env, BOARD_MAIL_HOME=th, BOARD_URL=url), REPO, os.path.join(lg, "guard.log"), keepalive=False, interval=600),
    ]
    os.makedirs(ld, exist_ok=True)
    paths = []
    for d in jobs:
        pp = os.path.join(ld, d["Label"] + ".plist")
        with open(pp, "wb") as f:
            plistlib.dump(d, f)
        paths.append(pp)
    say(f"✅ 파일 생성(새 토큰 {new}개) — plist {len(paths)}개")
    if a.prefix or a.no_start:
        say("(launchctl 은 부르지 않았다)")
        return 0
    for pp, lab in zip(paths, labels(a.team)):
        launchctl("bootout", f"gui/{uid()}/{lab}")
        r = launchctl("bootstrap", f"gui/{uid()}", pp)
        if r.returncode != 0:
            say(f"❌ {lab} 등록 실패: {r.stderr.strip()}")
            return 1
    ok = wait_health(url)
    say(("✅" if ok else "❌") + f" 팀 서버 건강 확인 {url}")
    say(f"👉 팀원 세션: source {th}/team_env.sh   (BOARD_MAIL_HOME 만 바뀐다)")
    return 0 if ok else 1


def uninstall(a):
    data, th = layout(a)
    ld = launch_dir(a)
    for lab in labels(a.team):
        if not (a.prefix or a.no_start):
            launchctl("bootout", f"gui/{uid()}/{lab}")
        pp = os.path.join(ld, lab + ".plist")
        if os.path.exists(pp):
            os.remove(pp)
            say(f"🗑 {pp}")
    say(f"데이터·토큰은 남겼다: {data} · {th}")
    return 0


TOKEN_GAP = 0.5          # 초 — 토큰 확인 사이 간격
MAX_RETRY_WAIT = 65.0    # 초 — 429 Retry-After 상한(제한 창 한 분)


def probe_token(url, token, addr, sleep=None):
    """본 게시판 토큰 확인 1건. 429 면 Retry-After(없으면 5초)만큼 쉬고 딱 1번 다시 해 본다."""
    from board_common import ApiError, Client
    sleep = sleep or time.sleep
    try:
        return Client(url, token).all_letters(addr, state="unread", limit=1)
    except ApiError as e:
        if e.status != 429:
            raise
        sleep(min(getattr(e, "retry_after", None) or 5.0, MAX_RETRY_WAIT))
        return Client(url, token).all_letters(addr, state="unread", limit=1)


def check(a):
    """점검 — 팀 서버 건강 · 팀 안 왕복 · 본 게시판 연결(각 팀원 본 토큰으로 자기 게시판만) · launchd · 중계기 대기."""
    from board_common import ApiError, Client, Unreachable
    data, th = layout(a)
    try:
        with open(os.path.join(data, "team.json"), encoding="utf-8") as f:
            cfg = json.load(f)
    except OSError:
        say("❌ 설치된 팀 설정이 없다(team.json)")
        return 1
    bad = [0]

    def res(ok, msg):
        say(("✅ " if ok else "❌ ") + msg)
        bad[0] += 0 if ok else 1

    url = cfg["url"]
    res(wait_health(url, 3), f"팀 서버 건강 {url}")

    def tok(addr):
        with open(os.path.join(th, "tokens", url_addr(addr)), encoding="utf-8") as f:
            return f.read().strip()
    mem = cfg["members"]
    if len(mem) >= 2:
        try:
            s, r = Client(url, tok(mem[0])), Client(url, tok(mem[1]))
            lid = f"check-{int(time.time())}_{url_addr(mem[0])}"
            s.post({"id": lid, "from": mem[0], "to": [mem[1]], "subject": "[점검] 팀 안 왕복", "impact": "low",
                    "body_md": "설치 점검 — 무시해도 된다"})
            got = [x["id"] for x in r.all_letters(mem[1], state="unread")[0]]
            r.ack(lid)
            res(lid in got, f"팀 안 왕복 {mem[0]} → {mem[1]}")
        except (ApiError, Unreachable, OSError) as e:
            res(False, f"팀 안 왕복 실패: {e}")
    try:
        with urllib.request.urlopen(cfg["main_url"] + "/v0/health", timeout=5) as r:
            res(r.status == 200, f"본 게시판 건강 {cfg['main_url']}")
    except Exception as e:  # noqa: BLE001
        res(False, f"본 게시판 건강 실패: {e}")
    first = True
    for m in mem:
        tf = os.path.join(cfg["main_tokens"], url_addr(m))
        if not os.path.exists(tf):
            res(False, f"{m} 의 본 게시판 토큰 파일이 없다({tf}) — 그 팀원 편지는 팀 밖으로 못 나간다")
            continue
        if not first:
            time.sleep(TOKEN_GAP)                # 공개 관문 속도 제한(분당 120/기기)에 걸리지 않게 순차·간격
        first = False
        try:
            with open(tf, encoding="utf-8") as f:
                tok = f.read().strip()
            probe_token(cfg["main_url"], tok, m)
            res(True, f"본 게시판 토큰 {m}")
        except (ApiError, Unreachable) as e:
            res(False, f"본 게시판 토큰 {m}: {e}")
    if not (a.prefix or a.no_start):
        for lab in labels(cfg["team"]):
            res(launchctl("print", f"gui/{uid()}/{lab}").returncode == 0, f"launchd {lab}")
    try:
        with open(os.path.join(th, "admin_token"), encoding="utf-8") as f:
            adm = Client(url, f.read().strip())
        w = (adm.request("GET", "/admin/waiting") or {}).get("boards", {}).get(RELAY_ADDR, {})
        res(bool(w.get("waiting")), "중계기가 팀 게시판에서 대기 중")
    except (ApiError, Unreachable, OSError) as e:
        res(False, f"중계기 대기 확인 실패: {e}")
    say("모두 정상" if not bad[0] else f"문제 {bad[0]}건")
    return 1 if bad[0] else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="팀 내부 게시판 설치")
    ap.add_argument("--team", required=True)
    ap.add_argument("--members", help="팀원 주소 목록 파일(한 줄에 하나 또는 CSV 첫 칸)")
    ap.add_argument("--main-url")
    ap.add_argument("--lead", help="기기 끊김 요약 편지를 받을 팀 안 주소(기본 첫 팀원)")
    ap.add_argument("--device")
    ap.add_argument("--data")
    ap.add_argument("--team-home")
    ap.add_argument("--main-tokens")
    ap.add_argument("--python")
    ap.add_argument("--prefix")
    ap.add_argument("--no-start", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--uninstall", action="store_true")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    if a.uninstall:
        return uninstall(a)
    if a.check:
        return check(a)
    if not a.members or not a.main_url:
        ap.error("--members 와 --main-url 이 필요하다")
    return install(a)


if __name__ == "__main__":
    sys.exit(main())
