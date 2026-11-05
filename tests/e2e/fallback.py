#!/usr/bin/env python3
"""폴백 — 서버가 안 받으면 iCloud 볼트 마크다운 편지로 쓴다(같은 id).

SPEC 설계 원칙 「폴백: 서버 장애 시 현행 iCloud 편지로 전환한다. 복구 뒤 ID를 대조해 양쪽 기록을 맞춘다.」
여기서 쓴 편지는 현행 `reference/inbox.py` 가 그대로 읽는 frontmatter 형식이고, 대조용으로
`id:` 와 `board_sync:`(pending=서버에 아직 없음 / synced=서버와 같음) 두 줄을 더한다.

쓰는 법(시험·수동 모두):
  python3 tests/e2e/fallback.py --vault ~/Vault --url http://dev1:8787 --token $TOK \\
      --from proj:a --to proj:b --subject 제목 --body-file 본문.md
반환: 0=서버 전달 · 3=서버 실패로 볼트 폴백 · 2=사용법 오류
"""
import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bm  # noqa: E402

FIELDS = ("from", "to", "cc", "subject", "body_md", "impact", "for_program")
# 서버 마스킹이 없을 때(=폴백 경로) 볼트에 비밀이 들어가지 않게 같은 수준으로 가린다(WP5).
SECRET = re.compile(r"(sk-ant-[A-Za-z0-9_\-]{8,}|ghp_[A-Za-z0-9]{20,}|xox[bp]-[A-Za-z0-9\-]{10,}"
                    r"|AKIA[0-9A-Z]{16}|(?i:bearer)\s+[A-Za-z0-9._\-]{20,})")


_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:                          # 저장소 안이면 서버와 **같은** 마스킹 — 다르면 대조가 영영 불일치(통합 F 검토)
    sys.path.insert(0, _ROOT)
    from server.masking import mask_text as _server_mask   # noqa: E402
except ImportError:
    _server_mask = None
try:
    sys.path.insert(0, os.path.join(_ROOT, "tools"))
    from vaultfmt import derive_id as _derive_id            # noqa: E402
except ImportError:
    _derive_id = None


def mask(s):
    if _server_mask is not None:
        return _server_mask(s or "")
    return SECRET.subn("[MASKED]", s or "")


def box(vault):
    return os.path.join(vault, "_meta", "handoffs")


def fname(lid):
    return re.sub(r"[^0-9A-Za-z_\-]", "-", lid) + ".md"


def to_markdown(d, sync):
    lst = lambda v: "[" + ", ".join(v) + "]" if v else "[]"
    to = "all" if list(d["to"]) == ["all"] else lst(d["to"])
    day = d["id"][:6] if re.match(r"\d{6}-", d["id"]) else bm.kst_today()
    return ("---\n"
            "type: handoff\n"
            f"id: {d['id']}\n"
            f"from: {d['from']}\n"
            f"to: {to}\n"
            f"cc: {lst(d.get('cc') or [])}\n"
            f"for_program: {d.get('for_program') or ''}\n"
            f"created: {day}\n"
            f"updated: {bm.kst_today()}\n"
            "status: open\n"
            "needs_review: false\n"
            f"impact: {d.get('impact') or ''}\n"
            f"board_sync: {sync}\n"
            "---\n\n"
            f"# {d.get('subject') or ''}\n\n"
            f"{(d.get('body_md') or '').rstrip()}\n")


def parse_markdown(text):
    """볼트 편지 → 필드. `inbox.py fm()` 과 같은 규칙(한 줄 `k: v`, [] 벗김) + 목록 분해."""
    m = re.match(r"---\n(.*?)\n---\n?(.*)", text, re.S)
    if not m:
        return None
    f = {}
    for line in m.group(1).split("\n"):
        if ":" in line:
            k, v = line.split(":", 1)
            f[k.strip()] = v.strip()
    split = lambda v: [s.strip().strip("'\"") for s in re.split(r",", v.strip().strip("[]")) if s.strip()]
    rest = m.group(2).lstrip("\n")
    subject, body = "", rest
    h = re.match(r"# ([^\n]*)\n?", rest)
    if h:
        subject, body = h.group(1).strip(), rest[h.end():].lstrip("\n")
    return {"id": f.get("id", ""), "from": f.get("from", ""), "to": split(f.get("to", "")),
            "cc": split(f.get("cc", "")), "subject": subject, "body_md": body.rstrip(),
            "impact": f.get("impact", ""), "for_program": f.get("for_program", ""),
            "board_sync": f.get("board_sync", ""), "_fm": f}


def read_vault(vault):
    """id → (경로, 필드). id 없는 편지(현행 손편지)는 대조 대상이 아니다."""
    out, dup = {}, []
    d = box(vault)
    if not os.path.isdir(d):
        return out, dup
    for n in sorted(os.listdir(d)):
        if not n.endswith(".md"):
            continue
        p = os.path.join(d, n)
        with open(p, encoding="utf-8") as fh:
            x = parse_markdown(fh.read())
        if x and not x["id"] and _derive_id is not None and x["from"]:
            # vault_import 와 같은 규칙: id 가 없으면 파일 이름이 id(통합 F 검토 — 안 그러면 「서버에만 있음」으로
            # 보고 같은 이름으로 다시 써 원본을 덮었다)
            x["id"] = _derive_id(n)
        if not x or not x["id"]:
            continue
        if x["id"] in out:
            dup.append(x["id"])
        out[x["id"]] = (p, x)
    return out, dup


def mark_synced(path):
    """볼트 원본은 건드리지 않고 `board_sync:` 한 줄만 synced 로 바꾼다(정본 보존 — 다른 frontmatter·본문 그대로)."""
    with open(path, encoding="utf-8", newline="") as fh:
        t = fh.read()
    t2, n = re.subn(r"(?m)^board_sync:[ \t]*\S*[ \t]*$", "board_sync: synced", t, count=1)
    if n and t2 != t:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as fh:
            fh.write(t2)
        os.replace(tmp, path)


def write_raw(vault, lid, text):
    """서버 export 마크다운을 바이트 그대로 볼트에 쓴다(id 는 frontmatter 에 있음)."""
    os.makedirs(box(vault), exist_ok=True)
    p = os.path.join(box(vault), fname(lid))
    with open(p + ".tmp", "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    os.replace(p + ".tmp", p)
    return p


def write_vault(vault, d, sync):
    os.makedirs(box(vault), exist_ok=True)
    p = os.path.join(box(vault), fname(d["id"]))
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(to_markdown(d, sync))
    os.replace(tmp, p)       # iCloud 가 반쯤 쓴 파일을 올리지 않게 원자적 교체
    return p


def send(client, vault, d, copy_to_vault=False):
    """서버로 보낸다. 실패(연결 거부·시간 초과·5xx)면 볼트에 pending 으로 쓴다.

    4xx(인증·형식 오류)는 폴백하지 않고 올린다 — 서버 장애가 아니라 편지가 틀린 것이다.
    돌려주는 값: ("server"|"vault", 경로 또는 None)
    """
    d = dict(d)
    d.setdefault("id", bm.new_id(d["from"]))
    try:
        client.post(d)
    except bm.HTTPFail as e:
        if e.status < 500:
            raise
        d["subject"], _ = mask(d.get("subject"))
        d["body_md"], _ = mask(d.get("body_md"))
        return "vault", write_vault(vault, d, "pending"), d["id"]
    except OSError:          # URLError·ConnectionRefused·timeout 모두 OSError 계열
        d["subject"], _ = mask(d.get("subject"))
        d["body_md"], _ = mask(d.get("body_md"))
        return "vault", write_vault(vault, d, "pending"), d["id"]
    p = write_vault(vault, d, "synced") if copy_to_vault else None
    return "server", p, d["id"]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", required=True)
    ap.add_argument("--url", required=True)
    ap.add_argument("--token", default=os.environ.get("BOARD_TOKEN"))
    ap.add_argument("--from", dest="frm", required=True)
    ap.add_argument("--to", required=True, help="쉼표 구분")
    ap.add_argument("--cc", default="")
    ap.add_argument("--subject", required=True)
    ap.add_argument("--body-file")
    ap.add_argument("--impact", default="low")
    ap.add_argument("--for-program", default="")
    ap.add_argument("--timeout", type=float, default=5.0)
    a = ap.parse_args()
    body = open(a.body_file, encoding="utf-8").read() if a.body_file else sys.stdin.read()
    sp = lambda s: [x.strip() for x in s.split(",") if x.strip()]
    d = bm.letter(a.frm, sp(a.to), sp(a.cc), a.subject, body, a.impact, a.for_program)
    where, p, lid = send(bm.Client(a.url, a.token, a.timeout), a.vault, d)
    print(f"{where}\t{lid}\t{p or ''}")
    return 0 if where == "server" else 3


if __name__ == "__main__":
    sys.exit(main())
