#!/usr/bin/env python3
"""주소(게시판) 배정 — 직원 명단으로 게시판 토큰을 한꺼번에 발급하고 기기별로 나눈다 (WP6·WP7, 세션 H).

서버 호스트(dev1)에서, 서버 DB 에 직접 붙어 돈다(서버를 켠 채로 해도 된다 — SQLite 트랜잭션).

    python3 tools/assign_boards.py roster --from-vault ~/vault/_meta/handoffs > roster.csv   # 명단 초안
    python3 tools/assign_boards.py plan roster.csv                 # 누가 토큰이 있고 없는지
    python3 tools/assign_boards.py issue roster.csv --out ~/board-mail-tokens   # 없는 주소만 발급
    python3 tools/assign_boards.py issue roster.csv --out DIR --only-device dev2   # 한 기기분만

명단 CSV (머리줄 필수, `#` 줄은 주석):
    address,device,label,stage
    role:coordinator,dev2,메타,P1
    proj:server-tools,dev1,게시판 서버,P1
    role:r46,dev3,,P2
- address: `role:…`/`proj:…` (접두어 필수). device: dev1·dev2·dev3·win 등 세션이 도는 기기.
- stage: 이전 단계(P1·P2·P3). `--stage P2` 면 P1·P2 줄만 다룬다(누적).

발급 결과 (`--out DIR`, 폴더 0700·파일 0600):
    DIR/<기기>/tokens/<주소 url형>      # 예: dev2/tokens/role__coordinator — client/ 의 ~/.config/board-mail/tokens/ 에 그대로 복사
    DIR/<기기>/server                   # 서버 URL (--url)
    DIR/<기기>/install.sh               # 그 기기에서 한 번 돌리면 ~/.config/board-mail/ 에 깔린다
    DIR/assigned.csv                    # 주소·기기·토큰 id (토큰 원문 없음) — 폐기·교체 때 쓴다
원문 토큰은 이 폴더에만 있다. 기기에 옮긴 뒤 폴더를 지운다(`rm -rf DIR`).
"""
import argparse
import csv
import io
import os
import pathlib
import re
import stat
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from server.store import ADDR_RE, Store, addr_to_url  # noqa: E402

STAGES = ["P1", "P2", "P3"]


def read_roster(path, stage=None):
    rows = []
    with open(path, encoding="utf-8", newline="") as f:
        lines = [ln for ln in f if ln.strip() and not ln.lstrip().startswith("#")]
    for r in csv.DictReader(io.StringIO("".join(lines))):
        addr = (r.get("address") or "").strip()
        if not addr:
            continue
        if not ADDR_RE.match(addr):
            raise SystemExit("명단 주소 형식이 잘못됐다: %r (role:…/proj:…)" % addr)
        st = (r.get("stage") or "P3").strip().upper() or "P3"
        if stage and st in STAGES and STAGES.index(st) > STAGES.index(stage):
            continue
        rows.append({"address": addr, "device": (r.get("device") or "").strip() or "unassigned",
                     "label": (r.get("label") or "").strip(), "stage": st})
    seen = {}
    for r in rows:
        if r["address"] in seen:
            raise SystemExit("명단에 같은 주소가 두 번: %s" % r["address"])
        seen[r["address"]] = r
    return rows


def vault_addresses(folder):
    """볼트 편지들의 from·to·cc 에 나온 전체 주소(접두어 있는 것)와 횟수."""
    import vaultfmt
    cnt = {}
    for p in sorted(pathlib.Path(folder).rglob("*.md")):
        try:
            _, fm_body, _ = vaultfmt.split_letter(p.read_text(encoding="utf-8"))
        except (vaultfmt.NotALetter, UnicodeDecodeError):
            continue
        fm = vaultfmt.parse_fm(fm_body)
        for k in ("from", "to", "cc", "assignee"):
            v = fm.get(k, [])
            for a in (v if isinstance(v, list) else re.split(r"[,\s]+", str(v))):
                a = a.strip().strip("'\"")
                if ADDR_RE.match(a):
                    cnt[a] = cnt.get(a, 0) + 1
    return cnt


def existing(store):
    have = {}
    for t in store.list_tokens():
        if t.get("revoked_at"):
            continue
        if t.get("address"):
            have.setdefault(t["address"], []).append(t)
    return have


def _secure_write(path, text, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, mode)


INSTALL_SH = """#!/bin/sh
# board-mail 기기 설정 깔기 — 이 폴더에서: sh install.sh
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
DEST="${BOARD_MAIL_HOME:-$HOME/.config/board-mail}"
mkdir -p "$DEST/tokens" && chmod 700 "$DEST" "$DEST/tokens"
cp "$HERE/server" "$DEST/server"
for f in "$HERE"/tokens/*; do
  [ -f "$f" ] || continue
  cp "$f" "$DEST/tokens/" && chmod 600 "$DEST/tokens/$(basename "$f")"
done
echo "깔았다: $DEST (토큰 $(ls "$HERE"/tokens | wc -l | tr -d ' ')개). 이 폴더는 지워라."
"""


def main(argv=None):
    ap = argparse.ArgumentParser(description="게시판 주소 배정·토큰 일괄 발급")
    ap.add_argument("--db", default=None, help="서버 DB (기본 BOARD_MAIL_DB 또는 server/data/)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("roster", help="볼트 편지에서 명단 초안 CSV 를 만든다")
    p.add_argument("--from-vault", required=True)
    p.add_argument("--device", default="", help="기기 칸 기본값")
    for name in ("plan", "issue"):
        p = sub.add_parser(name)
        p.add_argument("roster")
        p.add_argument("--stage", choices=STAGES)
        if name == "issue":
            p.add_argument("--out", required=True)
            p.add_argument("--url", default=os.environ.get("BOARD_MAIL_URL", "http://dev1:8787"),
                           help="기기에 적을 서버 URL (Tailscale 이름 권장, 기본 http://dev1:8787)")
            p.add_argument("--only-device")
            p.add_argument("--reissue", action="store_true",
                           help="이미 토큰이 있는 주소도 새로 발급(교체 — 옛 토큰은 따로 revoke)")
    a = ap.parse_args(argv)

    if a.cmd == "roster":
        cnt = vault_addresses(a.from_vault)
        print("address,device,label,stage")
        print("# 볼트 편지 %d개 주소 — 편지 수 많은 순. device·stage 를 채워라" % len(cnt))
        for addr, n in sorted(cnt.items(), key=lambda x: (-x[1], x[0])):
            print("%s,%s,편지 %d통,P3" % (addr, a.device, n))
        return 0

    rows = read_roster(a.roster, a.stage)
    store = Store(a.db)
    store.init()
    have = existing(store)
    if a.cmd == "plan":
        by_dev = {}
        for r in rows:
            by_dev.setdefault(r["device"], []).append(r)
        miss = [r for r in rows if r["address"] not in have]
        print("📋 명단 %d명 · 토큰 있음 %d · 없음 %d  (DB %s)" % (len(rows), len(rows) - len(miss),
                                                       len(miss), store.path))
        for dev in sorted(by_dev):
            rs = by_dev[dev]
            print("  %-10s %3d명  없음 %d" % (dev, len(rs), sum(r["address"] not in have for r in rs)))
        for r in miss:
            print("   · 없음 %-32s %s %s" % (r["address"], r["device"], r["stage"]))
        extra = sorted(set(have) - {r["address"] for r in rows})
        if extra:
            print("  명단 밖인데 토큰 있는 주소: %s" % ", ".join(extra))
        return 0

    out = pathlib.Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    os.chmod(out, stat.S_IRWXU)
    issued, kept = [], 0
    for r in rows:
        if a.only_device and r["device"] != a.only_device:
            continue
        if r["address"] in have and not a.reissue:
            kept += 1
            continue
        t = store.issue_token(r["address"], label=(r["device"] + " " + r["label"]).strip())
        dev = out / r["device"]
        _secure_write(dev / "tokens" / addr_to_url(r["address"]), t["token"] + "\n")
        _secure_write(dev / "server", a.url + "\n", 0o644)
        _secure_write(dev / "install.sh", INSTALL_SH, 0o755)
        issued.append((r, t["id"]))
    log = out / "assigned.csv"
    new = not log.exists()
    with open(log, "a", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["address", "device", "stage", "token_id"])
        for r, tid in issued:
            w.writerow([r["address"], r["device"], r["stage"], tid])
    print("🔑 새로 발급 %d · 이미 있어 건너뜀 %d → %s" % (len(issued), kept, out))
    print("   기기마다 %s/<기기>/ 폴더를 옮겨 `sh install.sh` → 옮긴 뒤 폴더를 지운다." % out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
