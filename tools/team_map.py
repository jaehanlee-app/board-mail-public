#!/usr/bin/env python3
"""볼트 팀 한 장(_meta/teams/*.md) → 게시판 조직 정보(team·lead·display_name)를 서버에 넣는다.

    python3 tools/team_map.py <teams 폴더>             # 서버에 반영 (관리자 토큰 필요)
    python3 tools/team_map.py <teams 폴더> --dry-run   # 매핑만 출력

규칙은 볼트 _meta/tools/mailroom.py 의 load_teams 와 같다: 파일 프론트매터 `scope:` = 팀장, `## 명단` 표/목록의
`주소` = 팀원(취소선 ~~ 줄 제외, `-wide`·`@dev2` 줄임 풀이). team 은 파일 이름(infra.md → infra).
서버는 볼트를 읽지 않는다 — 이 도구가 볼트(정본)를 읽어 통째로 교체한다(없어진 팀원은 지워진다).
"""
import argparse
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import boardhttp  # noqa: E402

FM_RE = re.compile(r"\A---\n(.*?)\n---\n", re.S)
ADDR_RE = re.compile(r"^(role|proj):[A-Za-z0-9][A-Za-z0-9_.@-]*$")


def _frontmatter(text):
    m = FM_RE.match(text)
    fm = {}
    if m:
        for line in m.group(1).splitlines():
            if ":" in line and not line.startswith((" ", "\t", "-")):
                k, v = line.split(":", 1)
                fm[k.strip()] = v.strip()
    return fm


def load_names():
    f = pathlib.Path(__file__).resolve().parent / "display_names.json"
    try:
        return {k: v for k, v in json.loads(f.read_text(encoding="utf-8")).items() if not k.startswith("_")}
    except (OSError, ValueError):
        return {}


def build(teams_dir):
    """[{address, team, lead, display_name}] — 팀장이 팀원으로도 먼저 들어간다. 한 주소는 첫 팀만."""
    entries, seen = [], set()
    names = load_names()

    def add(addr, team, lead):
        if addr in seen or not ADDR_RE.match(addr):
            return
        seen.add(addr)
        entries.append({"address": addr, "team": team, "lead": lead, "display_name": names.get(addr, addr)})

    for p in sorted(pathlib.Path(teams_dir).glob("*.md")):
        text = p.read_text(encoding="utf-8", errors="replace")
        lead = _frontmatter(text).get("scope", "").strip()
        if not lead.startswith(("role:", "proj:")):
            continue
        team = p.stem
        add(lead, team, lead)
        sec = re.search(r"^## (?:\d+\. )?명단[^\n]*\n(.*?)(?=^## |\Z)", text, re.S | re.M)
        if not sec:
            continue
        for row in sec.group(1).splitlines():
            if row.startswith("|"):
                cell = row.split("|")[1]
            elif row.startswith("- "):
                cell = row
            else:
                continue
            if "~~" in cell:
                continue
            last = None
            for a in re.findall(r"`([^`\s]+)`", cell):
                if a.startswith("-") and last:
                    a = last.rsplit("-", 1)[0] + a
                elif a.startswith("@") and last:
                    a = last.split("@")[0] + a
                elif not a.startswith(("role:", "proj:")):
                    continue
                last = a
                add(a, team, lead)
                add(a.split("@")[0], team, lead)
    return entries


def main(argv=None):
    ap = argparse.ArgumentParser(description="팀 한 장 → 게시판 조직 정보")
    ap.add_argument("teams_dir")
    ap.add_argument("--server")
    ap.add_argument("--token", help="관리자 토큰 (가능하면 환경변수로)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--state", help="팀 한 장이 안 바뀌었고 마지막 실행이 24시간 안이면 건너뛴다(주기 작업용)")
    a = ap.parse_args(argv)
    d = pathlib.Path(a.teams_dir)
    if not d.is_dir():
        print("폴더가 없다: %s" % d, file=sys.stderr)
        return 2
    entries = build(d)
    sig = None
    if a.state:
        import time
        sig = json.dumps(sorted((p.name, int(p.stat().st_mtime), p.stat().st_size) for p in d.glob("*.md")))
        sp = pathlib.Path(a.state)
        try:
            old = json.loads(sp.read_text(encoding="utf-8"))
            if old.get("sig") == sig and time.time() - old.get("at", 0) < 86400:
                return 0
        except (OSError, ValueError):
            pass
    if a.dry_run:
        for e in entries:
            print("%-28s %-10s lead=%s" % (e["address"], e["team"], e["lead"]))
        print("팀 %d · 주소 %d" % (len({e["team"] for e in entries}), len(entries)))
        return 0
    token = boardhttp.resolve_token(a.token)
    if not token:
        print("관리자 토큰이 없다 (--token 또는 BOARD_MAIL_ADMIN_TOKEN)", file=sys.stderr)
        return 2
    cli = boardhttp.Client(boardhttp.resolve_url(a.server), token)
    try:
        _, out = cli.req("POST", "/v0/admin/boards/meta", {"entries": entries})
    except boardhttp.HttpError as e:
        print("서버 거절: %s" % e, file=sys.stderr)
        return 1
    if sig is not None:
        import time
        pathlib.Path(a.state).write_text(json.dumps({"sig": sig, "at": time.time()}), encoding="utf-8")
    print("팀 %d · 주소 %d 반영" % (len({e["team"] for e in entries}), out.get("count", 0)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
