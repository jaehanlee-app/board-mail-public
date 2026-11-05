#!/usr/bin/env python3
"""팀 명단 → 게시판 80개 + 직원별 토큰을 한 번에 만들고, 배포용 파일을 낸다 (WP6·WP7, 세션 H).

서버 호스트(dev1)에서, 서버 DB 에 직접 붙어 돈다(서버를 켠 채로 해도 된다).

    python3 tools/provision.py sample > tools/roster.sample.csv        # 합성 명단 80명
    python3 tools/provision.py check  tools/roster.sample.csv          # 명단 검사만
    python3 tools/provision.py run    roster.csv --out ~/bm-dist --url http://dev1:8787 --admin phone
    python3 tools/provision.py run    roster.csv --out ~/bm-dist --verify http://dev1:8787
    python3 tools/provision.py run    roster.csv --out ~/bm-dist --rotate          # 전원 토큰 교체

명단 CSV (머리줄 필수, `#` 줄은 주석):  address,team,device[,label]
    role:coordinator,meta,dev2,메타
    proj:server-tools,infra,dev1,게시판 서버

게시판 = 주소. 서버는 토큰이 있는 주소를 게시판으로 안다(`GET /v0/boards`).
그래서 직원마다 토큰 하나를 발급하면 게시판이 만들어진다.

출력 (`--out DIR`, 폴더 0700·토큰 파일 0600 — 토큰 원문은 여기에만 있다):
    DIR/staff/<주소url>/.config/board-mail/server             # 직원 한 명분 — 그 사람 집 폴더(~)에 그대로 풀면 된다
    DIR/staff/<주소url>/.config/board-mail/tokens/<주소url>
    DIR/devices/<기기>/.config/board-mail/{server,tokens/…}  # 기기 한 대에 모인 직원 전부(한 기기 여러 세션)
    DIR/devices/<기기>/install.sh                             # 그 기기에서 `sh install.sh` → ~/.config/board-mail/ 에 깔림
    DIR/admin_token                                           # --admin 을 줬을 때(폰·가져오기용 관리자)
    DIR/manifest.csv                                          # 주소·팀·기기·토큰 id·결과 (원문 없음)
<주소url> = 주소의 첫 `:` 를 `__` 로 (`role:coordinator` → `role__coordinator`) — client/ 의 토큰 파일 이름 규칙.

이미 토큰이 있는 주소는 건드리지 않는다(결과 `kept`, 원문이 없으니 파일도 없다). 다시 돌려도 안전하다.
`--rotate` 면 새로 발급하고 옛 토큰을 폐기한다(결과 `rotated`).
"""
import argparse
import csv
import io
import json
import os
import pathlib
import random
import re
import stat
import sys
import urllib.error
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from server.store import ADDR_RE, Store, addr_to_url  # noqa: E402

DEVICES = ["dev1", "dev2", "dev3", "win"]
INSTALL_SH = """#!/bin/sh
# board-mail 기기 설정 깔기 — 이 폴더에서: sh install.sh   (Windows: 이 폴더의 .config 를 %USERPROFILE% 에 복사)
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
DEST="${BOARD_MAIL_HOME:-$HOME/.config/board-mail}"
mkdir -p "$DEST/tokens" && chmod 700 "$DEST" "$DEST/tokens"
cp "$HERE/.config/board-mail/server" "$DEST/server"
n=0
for f in "$HERE"/.config/board-mail/tokens/*; do
  [ -f "$f" ] || continue
  cp "$f" "$DEST/tokens/" && chmod 600 "$DEST/tokens/$(basename "$f")" && n=$((n+1))
done
echo "깔았다: $DEST (토큰 $n개). 이 폴더는 지워라."
"""


class RosterError(ValueError):
    pass


def read_roster(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        lines = [ln for ln in f if ln.strip() and not ln.lstrip().startswith("#")]
    rd = csv.DictReader(io.StringIO("".join(lines)))
    need = {"address", "team", "device"}
    if not rd.fieldnames or not need <= {h.strip() for h in rd.fieldnames}:
        raise RosterError("머리줄에 address,team,device 가 있어야 한다 (지금: %s)" % rd.fieldnames)
    rows, errs, seen = [], [], {}
    for n, r in enumerate(rd, start=2):
        r = {k.strip(): (v or "").strip() for k, v in r.items() if k}
        a = r["address"]
        if not ADDR_RE.match(a):
            errs.append("%d행: 주소 형식 %r (role:…/proj:…)" % (n, a))
            continue
        if a in seen:
            errs.append("%d행: %s 가 %d행과 겹친다" % (n, a, seen[a]))
            continue
        if not r["device"]:
            errs.append("%d행: %s 의 device 가 비었다" % (n, a))
            continue
        if not re.match(r"^[A-Za-z0-9_.\-]+$", r["device"]):
            errs.append("%d행: device 이름 %r (영숫자·_.-)" % (n, r["device"]))
            continue
        seen[a] = n
        rows.append({"address": a, "team": r["team"] or "-", "device": r["device"],
                     "label": r.get("label", "")})
    if errs:
        raise RosterError("\n".join(errs))
    return rows


def sample_roster(n=80, seed=261105):
    """합성 명단: 실제 자리(meta·team-infra·board-server …) + 팀별 직원. 기기 dev1/dev2/dev3/win."""
    r = random.Random(seed)
    fixed = [("role:coordinator", "meta", "dev2", "메타"), ("role:lead", "infra", "dev2", "인프라 팀장"),
             ("proj:server-tools", "infra", "dev1", "게시판 서버"), ("proj:client-tools", "infra", "dev1", "게시판 클라이언트"),
             ("proj:p29", "infra", "dev3", "에이전트 콘솔"), ("role:resource-dev1", "infra", "dev1", "dev1 자원"),
             ("role:r09", "infra", "dev2", "dev2 자원"), ("role:r10", "infra", "dev3", "dev3 자원"),
             ("role:r11", "infra", "win", "win 자원"), ("role:r40", "infra", "dev2", "비밀 관리"),
             ("role:r39", "infra", "dev2", "기록"), ("proj:p09", "infra", "dev2", "배선"),
             ("role:r04", "policy", "dev3", "보안 감사"), ("role:r46", "news", "dev3", "뉴스"),
             ("role:r44", "news", "dev3", "데스크"), ("role:r13", "sidebiz", "win", "부업 팀장")]
    teams = {"meta": ["planner", "scheduler", "reviewer"],
             "infra": ["vault-sync", "fanout", "ladder", "backup-ops", "net-ops", "build"],
             "policy": ["team-policy", "coordination", "rules", "audit-log"],
             "news": ["daily-brief", "editor", "factcheck", "translator", "archive", "headline"],
             "sidebiz": ["shop", "pricing", "support", "listing", "ads", "ledger"],
             "research": ["team-research", "papers", "survey", "bench", "datasets", "notes"],
             "design": ["team-design", "ui-kit", "icons", "copy", "layout"],
             "ops": ["team-ops", "calendar", "mailroom", "billing", "inventory", "travel"]}
    rows = list(fixed)
    used = {a for a, *_ in rows}
    pool = [(t, nm) for t, names in teams.items() for nm in names]
    r.shuffle(pool)
    i = 0
    while len(rows) < n:
        t, nm = pool[i % len(pool)]
        kind = "role" if nm.startswith("team-") or r.random() < 0.4 else "proj"
        a = "%s:%s" % (kind, nm if i < len(pool) else "%s-%d" % (nm, i // len(pool) + 1))
        i += 1
        if a in used:
            continue
        used.add(a)
        rows.append((a, t, r.choice(DEVICES), ""))
    out = io.StringIO()
    out.write("# 합성 명단 %d명 (tools/provision.py sample, seed %d) — 실제 명단은 팀 한 장 명단에서 만든다\n" % (n, seed))
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["address", "team", "device", "label"])
    for row in rows[:n]:
        w.writerow(row)
    return out.getvalue()


def _write(path, text, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    for d in [path.parent, path.parent.parent]:
        if d.name in ("tokens", "board-mail"):
            os.chmod(d, stat.S_IRWXU)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, mode)


def active_tokens(store):
    have = {}
    for t in store.list_tokens():
        if not t.get("revoked_at") and t.get("address"):
            have.setdefault(t["address"], []).append(t)
    return have


def provision(store, rows, out, url, rotate=False, admin_label=None):
    """→ (결과 행 목록, 관리자 토큰 또는 None). 결과: new | kept | rotated."""
    out = pathlib.Path(out)
    out.mkdir(parents=True, exist_ok=True)
    os.chmod(out, stat.S_IRWXU)
    have = active_tokens(store)
    results = []
    for r in rows:
        a = r["address"]
        old = have.get(a, [])
        if old and not rotate:
            results.append(dict(r, token_id=",".join(str(t["id"]) for t in old), result="kept"))
            continue
        t = store.issue_token(a, label=("%s %s %s" % (r["device"], r["team"], r["label"])).strip())
        for o in old:
            store.revoke_token(o["id"])
        u = addr_to_url(a)
        for base in (out / "staff" / u, out / "devices" / r["device"]):
            _write(base / ".config" / "board-mail" / "tokens" / u, t["token"] + "\n")
            _write(base / ".config" / "board-mail" / "server", url + "\n", 0o644)
        _write(out / "devices" / r["device"] / "install.sh", INSTALL_SH, 0o755)
        results.append(dict(r, token_id=str(t["id"]), result="rotated" if old else "new"))
    admin = None
    if admin_label:
        admin = store.issue_token(admin=True, label=admin_label)["token"]
        _write(out / "admin_token", admin + "\n")
    with open(out / "manifest.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["address", "team", "device", "token_id", "result"])
        for r in results:
            w.writerow([r["address"], r["team"], r["device"], r["token_id"], r["result"]])
    return results, admin


def verify(url, out, rows, timeout=10):
    """배포 파일의 토큰으로 서버에 실제로 들어가 본다 → (성공 수, 실패 목록)."""
    ok, bad = 0, []
    for r in rows:
        u = addr_to_url(r["address"])
        f = pathlib.Path(out) / "staff" / u / ".config" / "board-mail" / "tokens" / u
        if not f.is_file():
            continue
        req = urllib.request.Request("%s/v0/boards/%s/letters?limit=1" % (url.rstrip("/"), u),
                                     headers={"Authorization": "Bearer " + f.read_text().strip()})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = json.loads(resp.read())
            if body.get("board") == r["address"]:
                ok += 1
            else:
                bad.append((r["address"], "다른 게시판: %s" % body.get("board")))
        except (urllib.error.URLError, OSError, ValueError) as e:
            bad.append((r["address"], str(e)))
    return ok, bad


def main(argv=None):
    ap = argparse.ArgumentParser(description="명단 → 게시판·토큰 일괄 발급·배포 파일")
    ap.add_argument("--db", default=None, help="서버 DB (기본 BOARD_MAIL_DB 또는 server/data/)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("sample", help="합성 명단 CSV 를 표준출력으로")
    p.add_argument("--n", type=int, default=80)
    p.add_argument("--seed", type=int, default=261105)
    p = sub.add_parser("check", help="명단 검사")
    p.add_argument("roster")
    p = sub.add_parser("run", help="발급·배포 파일")
    p.add_argument("roster")
    p.add_argument("--out", required=True)
    p.add_argument("--url", default=os.environ.get("BOARD_MAIL_URL", "http://dev1:8787"),
                   help="배포 파일에 적을 서버 주소 (기본 http://dev1:8787)")
    p.add_argument("--rotate", action="store_true", help="이미 있는 토큰도 새로 발급하고 옛것 폐기")
    p.add_argument("--admin", metavar="LABEL", help="관리자 토큰도 하나 (예: phone)")
    p.add_argument("--verify", metavar="URL", help="만든 토큰으로 이 서버에 들어가 본다")
    a = ap.parse_args(argv)

    if a.cmd == "sample":
        sys.stdout.write(sample_roster(a.n, a.seed))
        return 0
    try:
        rows = read_roster(a.roster)
    except RosterError as e:
        print("❌ 명단 오류\n" + str(e), file=sys.stderr)
        return 2
    by_team, by_dev = {}, {}
    for r in rows:
        by_team[r["team"]] = by_team.get(r["team"], 0) + 1
        by_dev[r["device"]] = by_dev.get(r["device"], 0) + 1
    if a.cmd == "check":
        print("✅ 명단 %d명 · 팀 %s · 기기 %s" % (len(rows), dict(sorted(by_team.items())), dict(sorted(by_dev.items()))))
        return 0

    store = Store(a.db)
    store.init()
    results, admin = provision(store, rows, a.out, a.url, a.rotate, a.admin)
    cnt = {k: sum(r["result"] == k for r in results) for k in ("new", "kept", "rotated")}
    print("🔑 명단 %d명 → 새로 %d · 그대로 %d · 교체 %d%s  (DB %s)"
          % (len(rows), cnt["new"], cnt["kept"], cnt["rotated"], " · 관리자 1" if admin else "", store.path))
    print("   기기별: %s" % ", ".join("%s %d명" % kv for kv in sorted(by_dev.items())))
    print("   배포: %s/devices/<기기>/ 를 그 기기로 옮겨 `sh install.sh` → 옮긴 뒤 %s 를 지운다." % (a.out, a.out))
    if cnt["kept"]:
        print("   그대로 둔 %d명은 토큰 파일이 없다(원문은 발급 때만 있다). 새로 필요하면 --rotate." % cnt["kept"])
    rc = 0
    if a.verify:
        ok, bad = verify(a.verify, a.out, rows)
        print("   확인: %s 에 토큰 %d개 로그인 성공, 실패 %d" % (a.verify, ok, len(bad)))
        for addr, why in bad[:20]:
            print("     ❌ %s %s" % (addr, why))
        rc = 1 if bad else 0
    return rc


if __name__ == "__main__":
    sys.exit(main())
