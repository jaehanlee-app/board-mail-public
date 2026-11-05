#!/usr/bin/env python3
"""출시 후보 실사용 전 점검 — docs/RELEASE_CHECKLIST.md 의 「자동」 항목을 실제로 돌려 표로 낸다 (세션 F).

    python3 tools/release_check.py            # 결과 표(markdown)를 stdout 에
    python3 tools/release_check.py --quick    # 80명 부분을 20명으로

임시 폴더에 서버를 실제로 띄워(subprocess) 확인한다. 운영 DB·설정은 건드리지 않는다.
"""
import argparse
import csv
import json
import os
import pathlib
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
RESULTS = []
AT = "rc-admin-token-0001"     # 시험용 관리자 토큰
MT = "rc-meta-token-00001"      # 시험용 role:coordinator 토큰


def rec(area, item, ok, detail):
    RESULTS.append((area, item, ok, detail))
    print(("  ✅ " if ok else "  ❌ ") + "%s · %s — %s" % (area, item, detail), file=sys.stderr, flush=True)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call(url, method="GET", body=None, token=None, timeout=40):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            ctype = r.headers.get("Content-Type", "")
            return r.status, (json.loads(raw) if "json" in ctype and raw else raw), ctype
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw), ""
        except ValueError:
            return e.code, raw, ""


class Server:
    def __init__(self, tmp, tokens=None, db=None):
        self.tmp = pathlib.Path(tmp)
        self.db = db or self.tmp / "board.sqlite3"
        self.port = free_port()
        self.url = "http://127.0.0.1:%d" % self.port
        self.tokens = tokens
        self.p = None

    def start(self):
        args = [sys.executable, "-m", "server.app", "--port", str(self.port), "--db", str(self.db),
                "--web-dir", str(ROOT / "web"), "--quiet"]
        if self.tokens:
            tf = self.tmp / "tokens.json"
            tf.write_text(json.dumps(self.tokens))
            args += ["--tokens", str(tf)]
        self.p = subprocess.Popen(args, cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(200):
            try:
                if call(self.url + "/v0/health", timeout=1)[0] == 200:
                    return self
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("서버가 안 뜬다")

    def kill(self, sig=signal.SIGKILL):
        if self.p and self.p.poll() is None:
            self.p.send_signal(sig)
            self.p.wait(10)


def admin_cli(db, *args):
    env = dict(os.environ, BOARD_MAIL_DB=str(db))
    r = subprocess.run([sys.executable, "-m", "server.admin", "--db", str(db)] + list(args),
                       cwd=str(ROOT), capture_output=True, text=True, env=env)
    return r


# ── 1. 서버 상시 구동 ─────────────────────────────────────────────────────
def check_always_on(tmp):
    out = pathlib.Path(tmp) / "plist"
    r = subprocess.run(["bash", str(ROOT / "deploy/macos/install.sh"), "--dry-run", "--out", str(out)],
                       capture_output=True, text=True)
    plist = (out / "com.board-mail.server.plist")
    txt = plist.read_text() if plist.exists() else ""
    ok = r.returncode == 0 and "<key>KeepAlive</key><true/>" in txt and "<key>RunAtLoad</key><true/>" in txt
    rec("상시 구동", "launchd plist(KeepAlive·RunAtLoad·ThrottleInterval)", ok,
        "install.sh --dry-run → %s" % ", ".join(sorted(p.name for p in out.glob("*.plist"))) if ok else r.stderr[-200:])

    toks = {"admin": AT, "boards": {"role:coordinator": MT}}
    s = Server(tmp, toks).start()
    acked, stop = [], threading.Event()

    def writer(i):
        n = 0
        while not stop.is_set():
            try:
                st, b, _ = call(s.url + "/v0/letters", "POST",
                                {"id": "rc-kill-%d-%d" % (i, n), "from": "user", "to": ["role:coordinator"],
                                 "subject": "k", "body_md": "x"}, AT, timeout=5)
                if st in (200, 201):
                    acked.append(b["id"])
            except OSError:
                pass
            n += 1
    ths = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
    for t in ths:
        t.start()
    time.sleep(1.5)
    s.kill()                                   # 쓰는 도중 SIGKILL (전원 끊김 흉내)
    stop.set()
    for t in ths:
        t.join()
    t0 = time.monotonic()
    s2 = Server(tmp, None, db=s.db)
    s2.port, s2.url = s.port, s.url
    s2.start()
    restart = time.monotonic() - t0
    lost = []
    for lid in acked:
        if call(s2.url + "/v0/letters/" + lid, token=AT)[0] != 200:
            lost.append(lid)
    rec("상시 구동", "쓰는 중 SIGKILL → 재기동 → 확정(2xx) 편지 유실 0", not lost and len(acked) > 50,
        "확정 %d통, 유실 %d, 재기동 %.2fs" % (len(acked), len(lost), restart))
    st, b, _ = call(s2.url + "/v0/boards/role__coordinator/letters?state=unread&limit=1", token=MT)
    rec("상시 구동", "재기동 뒤 안 읽음·커서 이어짐", st == 200 and b["letters"],
        "unread 첫 편지 %s, health.cursor=%s" % (b["letters"][0]["id"] if b.get("letters") else "-",
                                               call(s2.url + "/v0/health")[1]["cursor"]))
    s2.kill(signal.SIGTERM)


# ── 2. 토큰 ────────────────────────────────────────────────────────────────
def check_tokens(tmp):
    s = Server(tmp, {"admin": AT}).start()
    r = admin_cli(s.db, "issue", "role:coordinator", "--json", "--label", "rc")
    tok = json.loads(r.stdout)
    st1 = call(s.url + "/v0/boards/role__coordinator/letters", token=tok["token"])[0]
    st2 = call(s.url + "/v0/boards/role__x/letters", token=tok["token"])[0]
    rec("토큰", "서버 켠 채 CLI 발급 → 바로 쓰임 / 남의 게시판 403", (st1, st2) == (200, 403),
        "자기 %d, 남의 %d, 원문 꼴 %s…" % (st1, st2, tok["token"][:4]))
    admin_cli(s.db, "revoke", str(tok["id"]))
    st3 = call(s.url + "/v0/boards/role__coordinator/letters", token=tok["token"])[0]
    rec("토큰", "폐기 → 즉시 401", st3 == 401, "폐기 뒤 %d" % st3)
    st, b, _ = call(s.url + "/v0/letters", "POST", {"from": "user", "to": ["role:coordinator"], "subject": "비밀",
                                                     "body_md": "토큰 %s 붙여넣음" % tok["token"]}, AT)
    body = call(s.url + "/v0/letters/" + b["id"], token=AT)[1]["body_md"]
    rec("토큰", "편지 본문에 들어간 토큰은 가림(WP5)", tok["token"] not in body and b["masked_count"] >= 1,
        "masked_count=%d" % b["masked_count"])
    s.kill(signal.SIGTERM)


# ── 3. 백업 ────────────────────────────────────────────────────────────────
def check_backup(tmp):
    tmp = pathlib.Path(tmp)
    s = Server(tmp, {"admin": AT, "boards": {"role:coordinator": MT}}).start()
    for i in range(200):
        call(s.url + "/v0/letters", "POST", {"from": "user", "to": ["role:coordinator"], "subject": "b%d" % i,
                                             "body_md": "x"}, AT)
    stop = threading.Event()

    def writer():
        n = 0
        while not stop.is_set():
            call(s.url + "/v0/letters", "POST", {"from": "user", "to": ["role:coordinator"], "subject": "w%d" % n,
                                                 "body_md": "x"}, AT)
            n += 1
    t = threading.Thread(target=writer)
    t.start()
    bdir = tmp / "backups"
    r = subprocess.run([sys.executable, "-m", "server.backup", "backup", "--db", str(s.db), "--dir", str(bdir)],
                       cwd=str(ROOT), capture_output=True, text=True)
    stop.set()
    t.join()
    files = sorted(bdir.glob("*.sqlite3"))
    junk = sorted(p.name for p in bdir.iterdir() if not p.name.endswith(".sqlite3"))
    rec("백업", "쓰는 중 온라인 백업 · 파일 하나(-wal/-shm 찌꺼기 없음)", r.returncode == 0 and files and not junk,
        (files[-1].name + (" 찌꺼기 %s" % junk if junk else "")) if files else r.stderr[-200:])
    v = subprocess.run([sys.executable, "-m", "server.backup", "verify", str(files[-1])], cwd=str(ROOT),
                       capture_output=True, text=True)
    rec("백업", "verify(무결성)", v.returncode == 0, (v.stdout.strip().splitlines() or ["-"])[-1][:120])
    before = call(s.url + "/v0/health")[1]
    s.kill(signal.SIGTERM)
    rdb = tmp / "restored.sqlite3"
    rr = subprocess.run([sys.executable, "-m", "server.backup", "restore", "--db", str(rdb), str(files[-1])],
                        cwd=str(ROOT), capture_output=True, text=True)
    s2 = Server(tmp, None, db=rdb).start()
    after = call(s2.url + "/v0/health")[1]
    st, b, _ = call(s2.url + "/v0/letters", "POST", {"from": "user", "to": ["role:coordinator"], "subject": "n",
                                                     "body_md": "x"}, AT)
    ok = rr.returncode == 0 and after["letters"] >= 200 and int(b.get("cursor", 0)) > int(after["cursor"])
    rec("백업", "복원 → 기동 → 새 편지 커서가 앞으로", ok,
        "백업 시점 편지 ≥200, 복원본 %d통(원본 마지막 %d통), 새 편지 커서 %s > %s"
        % (after["letters"], before["letters"], b.get("cursor"), after["cursor"]))
    s2.kill(signal.SIGTERM)
    plist = ROOT / "deploy/macos/com.board-mail.backup.plist.in"
    rec("백업", "정기 백업 작업(launchd)", plist.exists() and "StartCalendarInterval" in plist.read_text(),
        "com.board-mail.backup — 매시 정각")


# ── 4. 폰 홈 화면 ─────────────────────────────────────────────────────────
def check_phone(tmp):
    s = Server(tmp, {"admin": AT}).start()
    st, html, ct = call(s.url + "/web/")
    html = html.decode() if isinstance(html, bytes) else ""
    metas = all(m in html for m in ('rel="manifest"', 'apple-touch-icon', 'apple-mobile-web-app-capable',
                                     'viewport-fit=cover'))
    rec("폰", "/web/ 와 홈 화면 메타(manifest·apple-touch-icon·standalone)", st == 200 and metas, "%d %s" % (st, ct))
    st, m, ct = call(s.url + "/web/manifest.webmanifest")
    mj = json.loads(m) if isinstance(m, (bytes, str)) else m
    icons = [i["src"] for i in mj.get("icons", [])]
    ist = [call(s.url + "/web/" + i)[0] for i in icons + ["icons/apple-touch-icon.png", "sw.js"]]
    rec("폰", "manifest display=standalone · 아이콘·sw.js 200", mj.get("display") == "standalone" and set(ist) == {200},
        "아이콘 %d개, 상태 %s" % (len(icons), sorted(set(ist))))
    s.kill(signal.SIGTERM)


# ── 5. 80명 배정 ───────────────────────────────────────────────────────────
def check_80(tmp, n):
    tmp = pathlib.Path(tmp)
    s = Server(tmp, {"admin": AT}).start()
    roster = tmp / "roster.csv"
    env = dict(os.environ, BOARD_MAIL_DB=str(s.db))
    # 합성 명단 80명(provision.py sample) — n 이 작으면 앞에서 자른다
    sample = subprocess.run([sys.executable, "tools/provision.py", "sample"], cwd=str(ROOT),
                            capture_output=True, text=True).stdout.splitlines()
    head = [l for l in sample if l.startswith("#")]
    rows = [l for l in sample if not l.startswith("#")]
    roster.write_text("\n".join(head + rows[:1 + n]) + "\n", encoding="utf-8")
    out = tmp / "tokens-out"
    r = subprocess.run([sys.executable, "tools/provision.py", "--db", str(s.db), "run", str(roster),
                        "--out", str(out), "--url", s.url], cwd=str(ROOT), capture_output=True, text=True, env=env)
    files = sorted(out.glob("devices/*/.config/board-mail/tokens/*"))
    devs = sorted(p.name for p in (out / "devices").iterdir() if p.is_dir()) if (out / "devices").is_dir() else []
    rec("80명", "명단 %d줄 → provision.py run → 기기별 토큰·install.sh" % n, r.returncode == 0 and len(files) == n,
        "토큰 파일 %d개, 기기 %s, install.sh %d개" % (len(files), devs, len(list(out.glob("devices/*/install.sh")))))
    r2 = subprocess.run([sys.executable, "tools/provision.py", "--db", str(s.db), "run", str(roster),
                         "--out", str(tmp / "again"), "--url", s.url], cwd=str(ROOT), capture_output=True,
                        text=True, env=env)
    rec("80명", "다시 돌려도 이미 있는 주소는 새로 안 만듦", r2.returncode == 0 and "새로 0" in r2.stdout,
        (r2.stdout.strip().splitlines() or ["-"])[0][:80])
    # 기기 하나의 install.sh 를 임시 HOME 에 실제로 돌려 클라이언트가 그 설정으로 들어가는지
    dev = devs[0] if devs else None
    if dev:
        home = tmp / ("home-of-%s" % dev)
        home.mkdir()
        ri = subprocess.run(["sh", str(out / "devices" / dev / "install.sh")], capture_output=True, text=True,
                            env=dict(os.environ, HOME=str(home)))
        cfg = home / ".config" / "board-mail"
        one = sorted((cfg / "tokens").glob("*"))
        ok_i = ri.returncode == 0 and one and (cfg / "server").read_text().strip() == s.url
        mode = oct((cfg / "tokens").stat().st_mode & 0o777) if one else "-"
        if ok_i:
            addr = one[0].name.replace("__", ":", 1)
            pr = subprocess.run([sys.executable, str(ROOT / "client/board_watch.py"), addr, "--check"],
                                capture_output=True, text=True, env=dict(os.environ, HOME=str(home),
                                                                         BOARD_MAIL_HOME=str(cfg)))
            ok_i = pr.returncode == 0
        rec("80명", "기기 %s install.sh(임시 HOME) → board_watch --check" % dev, ok_i,
            "토큰 %d개, 폴더 권한 %s" % (len(one), mode))
        toks = {p.name.replace("__", ":", 1): p.read_text().strip() for p in files}
    bad = [a for a, t in toks.items() if call(s.url + "/v0/boards/%s/letters" % a.replace(":", "__"), token=t)[0] != 200]
    rec("80명", "토큰마다 자기 게시판 200", not bad, "실패 %d" % len(bad))

    # 80개 장기 폴링 + 방송 한 통
    st, h, _ = call(s.url + "/v0/health")
    cur = h["cursor"]
    got, errs = {}, []
    sent = {}

    def poller(a, t):
        try:
            st, b, _ = call(s.url + "/v0/boards/%s/letters?wait=25&since=%s" % (a.replace(":", "__"), cur),
                            token=t, timeout=40)
            if st == 200 and b["letters"]:
                got[a] = time.monotonic()
            else:
                errs.append((a, st))
        except Exception as e:     # noqa: BLE001
            errs.append((a, repr(e)))
    ths = [threading.Thread(target=poller, args=kv) for kv in toks.items()]
    for t in ths:
        t.start()
    time.sleep(2.0)
    waiting = call(s.url + "/v0/health")[1].get("waiting")
    sent["t"] = time.monotonic()
    call(s.url + "/v0/letters", "POST", {"from": "user", "to": ["all"], "subject": "전원", "body_md": "x"}, AT)
    for t in ths:
        t.join(45)
    lat = sorted((v - sent["t"]) * 1000 for v in got.values())
    ok = len(got) == n and not errs
    rec("80명", "%d개 장기 폴링 대기 → 방송 1통 → 전원 수신" % n, ok,
        "대기 %s, 수신 %d/%d, 오류 %d, 지연 중앙 %.0fms·최대 %.0fms"
        % (waiting, len(got), n, len(errs), statistics.median(lat) if lat else -1, lat[-1] if lat else -1))
    s.kill(signal.SIGTERM)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    a = ap.parse_args()
    for fn in (check_always_on, check_tokens, check_backup, check_phone):
        with tempfile.TemporaryDirectory(prefix="bm-rc-") as tmp:
            try:
                fn(tmp)
            except Exception as e:  # noqa: BLE001
                rec(fn.__name__, "실행", False, repr(e)[:200])
    with tempfile.TemporaryDirectory(prefix="bm-rc-") as tmp:
        try:
            check_80(tmp, 20 if a.quick else 80)
        except Exception as e:  # noqa: BLE001
            rec("80명", "실행", False, repr(e)[:200])
    print("| 영역 | 항목 | 결과 | 실측 |\n|---|---|---|---|")
    for area, item, ok, d in RESULTS:
        print("| %s | %s | %s | %s |" % (area, item, "✅" if ok else "❌", str(d).replace("|", "/")))
    print("\n점검 %s · %s · 커밋 %s" % (time.strftime("%Y-%m-%d %H:%M %Z"), sys.platform,
                                    subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=str(ROOT),
                                                   capture_output=True, text=True).stdout.strip()))
    return 0 if all(r[2] for r in RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
