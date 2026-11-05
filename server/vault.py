#!/usr/bin/env python3
"""볼트 편지(마크다운+frontmatter) ↔ 게시판 — 가져오기·내보내기·대조 (WP4 바탕).

    python3 -m server.vault import  <파일|폴더>... [--write-id] [--dry-run]
    python3 -m server.vault export  <폴더> [--since CURSOR] [--cursor-file F] [--overwrite]
    python3 -m server.vault compare <폴더>

서버: --url (기본 $BOARD_MAIL_URL 또는 http://127.0.0.1:8787)
토큰: --token-file 또는 $BOARD_MAIL_TOKEN — import 는 관리자 토큰(남의 이름으로 올리므로),
      export·compare 도 관리자 토큰(/v0/export).

import
  - frontmatter 를 그대로 `meta` 로 올린다. 표준형으로 못 되살리는 모양은 `meta._fm` 에 원문을
    남기므로 export 하면 원문(+`id:` 한 줄)과 **바이트 단위로 같다**.
  - `id:` 가 없으면: `--write-id` 면 새 id 를 만들어 **올리기 전에** 파일 frontmatter 끝에 적는다
    (클라이언트 board_send 와 같은 방식). 아니면 파일 이름에서 정해지는 id
    (`<created>-000000_<from>_<sha256 12자>`)를 쓴다 → 다시 돌려도 같은 id 라 중복이 안 생긴다.
  - 같은 id 가 이미 서버에 있으면 중복으로 건너뛴다(멱등).

export
  - `/v0/export` 를 쪽마다 받아 폴더에 `<id>.md` 로 쓴다(`:` → `__`).
  - 폴더 안에 같은 `id:` 를 가진 파일이 이미 있으면(이름이 달라도) 새로 쓰지 않는다.
    내용이 같으면 「같음」, 다르면 「불일치」로 보고하고 건드리지 않는다(`--overwrite` 면 덮음).
  - `--cursor-file` 을 주면 마지막 커서를 저장해 다음에 이어 받는다.

compare
  - 서버 전체와 폴더를 id 로 맞대어 서버에만·폴더에만·내용 불일치를 센다. 고치지 않는다.

종료 코드: 0 정상 · 1 불일치/실패 있음 · 2 설정 오류 · 3 서버 불통
"""
import argparse
import hashlib
import json
import os
import pathlib
import re
import sys
import urllib.error
import urllib.request

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from server import letterfmt  # noqa: E402
from server.store import id_part, make_letter_id  # noqa: E402

DEFAULT_URL = "http://127.0.0.1:8787"
ID_LINE = re.compile(r"^id\s*:\s*(\S+)\s*$", re.M)


class Api:
    def __init__(self, url, token, timeout=30):
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def req(self, method, path, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        r = urllib.request.Request(self.url + path, data=data, method=method, headers={
            "Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=self.timeout) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8") or "null")
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, {"error": "http", "message": raw[:200]}

    def export_all(self, since="0", page=500):
        while True:
            st, b = self.req("GET", "/v0/export?since=%s&limit=%d" % (since, page))
            if st != 200:
                raise RuntimeError("export %d: %s" % (st, b))
            for item in b["letters"]:
                yield item
            if b["letters"]:
                since = b.get("next_cursor", since)
            if not b["letters"] or not b.get("has_more", False):
                break
        self.last_cursor = since


def md_files(paths):
    for p in paths:
        p = pathlib.Path(p)
        if p.is_dir():
            yield from sorted(x for x in p.rglob("*.md") if not x.name.startswith("."))
        elif p.suffix == ".md":
            yield p


def stable_id(path, data):
    created = str(data.get("meta", {}).get("created", ""))
    day = created if re.match(r"^\d{6}$", created) else "000000"
    h = hashlib.sha256(path.name.encode("utf-8")).hexdigest()[:12]
    return "%s-000000_%s_%s" % (day, id_part(data["from"]), h)


def write_id_into(path, text, lid):
    """frontmatter 끝(닫는 --- 바로 앞)에 `id:` 줄을 넣는다. 원자적으로 바꾼다."""
    nl = "\r\n" if "\r\n" in text else "\n"
    t = text.replace("\r\n", "\n")
    m = re.match(r"---\n(.*?\n)?---(\n|$)", t, re.S)
    if not m:
        raise ValueError("frontmatter 가 없다")
    fm = m.group(1) or ""
    new = "---\n" + fm + "id: %s\n" % lid + t[m.end(1) if m.group(1) else 4:]
    if nl == "\r\n":
        new = new.replace("\n", "\r\n")
    tmp = path.with_name("." + path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:   # Path.write_text(newline=) 는 3.10+
        fh.write(new)
    os.replace(tmp, path)
    return new


def cmd_import(api, a):
    n_new = n_dup = n_bad = 0
    for path in md_files(a.paths):
        # read_text 는 \r\n 을 \n 으로 바꿔 읽는다(보편 줄바꿈) — 바이트로 읽어야 CRLF 편지가 바이트 왕복된다
        text = path.read_bytes().decode("utf-8")
        try:
            data = letterfmt.parse_markdown(text)
        except ValueError as e:
            print("⚠️  건너뜀 %s: %s" % (path, e))
            n_bad += 1
            continue
        if not data["from"] or not data["to"]:
            print("⚠️  건너뜀 %s: from/to 없음" % path)
            n_bad += 1
            continue
        if "id" not in data:
            if a.write_id and not a.dry_run:
                data["id"] = make_letter_id(data["from"])
                text = write_id_into(path, text, data["id"])
                data = letterfmt.parse_markdown(text)
            else:
                data["id"] = stable_id(path, data)
        if a.dry_run:
            print("· %s → %s" % (path.name, data["id"]))
            continue
        st, b = api.req("POST", "/v0/letters", data)
        if st == 201:
            n_new += 1
        elif st == 200:
            n_dup += 1
        else:
            n_bad += 1
            print("❌ %s: %d %s" % (path, st, b.get("message", b)))
    print("가져오기: 새로 %d · 중복 %d · 실패 %d" % (n_new, n_dup, n_bad))
    return 1 if n_bad else 0


def index_dir(d):
    """폴더 안 `id:` → 파일 경로."""
    out = {}
    for p in md_files([d]):
        try:
            head = p.read_bytes()[:16000].decode("utf-8", "replace").lstrip("\ufeff").replace("\r\n", "\n")
        except (OSError, UnicodeDecodeError):
            continue
        m = re.match(r"---\n(.*?\n)?---", head, re.S)
        if m and m.group(1):
            mm = ID_LINE.search(m.group(1))
            if mm:
                out.setdefault(mm.group(1), p)
    return out


def cmd_export(api, a):
    d = pathlib.Path(a.dir)
    d.mkdir(parents=True, exist_ok=True)
    have = index_dir(d)
    since = a.since
    cf = pathlib.Path(a.cursor_file) if a.cursor_file else None
    if since is None:
        since = cf.read_text().strip() if cf and cf.exists() else "0"
    n_new = n_same = n_diff = n_over = 0
    for item in api.export_all(since):
        md = item["markdown"]
        path = have.get(item["id"]) or d / item["filename"]
        if path.exists():
            cur = path.read_bytes().decode("utf-8", "replace")
            if cur == md:
                n_same += 1
                continue
            if not a.overwrite:
                n_diff += 1
                print("≠ 불일치 %s (id %s)" % (path, item["id"]))
                continue
            n_over += 1
        else:
            n_new += 1
        tmp = path.with_name("." + path.name + ".tmp")
        tmp.write_bytes(md.encode("utf-8"))
        os.replace(tmp, path)
    last = getattr(api, "last_cursor", since)
    if cf:
        cf.write_text(str(last))
    print("내보내기: 새로 %d · 같음 %d · 불일치 %d · 덮어씀 %d · 커서 %s"
          % (n_new, n_same, n_diff, n_over, last))
    return 1 if n_diff else 0


def cmd_compare(api, a):
    have = index_dir(a.dir)
    server_ids = set()
    only_server, diff = [], []
    for item in api.export_all("0"):
        server_ids.add(item["id"])
        p = have.get(item["id"])
        if p is None:
            only_server.append(item["id"])
        elif p.read_bytes().decode("utf-8", "replace") != item["markdown"]:
            diff.append(item["id"])
    only_vault = sorted(set(have) - server_ids)
    print("대조: 서버 %d · 폴더 %d · 서버에만 %d · 폴더에만 %d · 불일치 %d"
          % (len(server_ids), len(have), len(only_server), len(only_vault), len(diff)))
    for name, ids in (("서버에만", only_server), ("폴더에만", only_vault), ("불일치", diff)):
        for i in ids[:50]:
            print("  %s  %s" % (name, i))
    return 1 if (only_server or only_vault or diff) else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="볼트 편지 ↔ 게시판")
    ap.add_argument("--url", default=os.environ.get("BOARD_MAIL_URL", DEFAULT_URL))
    ap.add_argument("--token-file", help="관리자 토큰 파일 (없으면 $BOARD_MAIL_TOKEN)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("import")
    p.add_argument("paths", nargs="+")
    p.add_argument("--write-id", action="store_true", help="id 없는 파일에 새 id 를 적는다")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("export")
    p.add_argument("dir")
    p.add_argument("--since", default=None)
    p.add_argument("--cursor-file", default=None)
    p.add_argument("--overwrite", action="store_true")
    p = sub.add_parser("compare")
    p.add_argument("dir")
    a = ap.parse_args(argv)
    token = (pathlib.Path(a.token_file).read_text().strip() if a.token_file
             else os.environ.get("BOARD_MAIL_TOKEN", ""))
    if not token and not (a.cmd == "import" and a.dry_run):
        print("토큰이 없다 — --token-file 또는 $BOARD_MAIL_TOKEN", file=sys.stderr)
        return 2
    api = Api(a.url, token)
    try:
        return {"import": cmd_import, "export": cmd_export, "compare": cmd_compare}[a.cmd](api, a)
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        print("서버 불통: %s" % e, file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
