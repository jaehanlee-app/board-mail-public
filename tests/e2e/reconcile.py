#!/usr/bin/env python3
"""복구 뒤 대조 — 볼트(iCloud 마크다운)와 서버(`/v0/export`)를 **같은 id** 로 맞춘다.

  볼트에만 있음  → 서버에 같은 id 로 올린다(멱등 — 두 번 돌려도 한 통).  볼트 표시 pending→synced
  서버에만 있음  → 볼트에 같은 id 로 사본을 쓴다(synced).
  양쪽 다 있음   → 필드(from·to·cc·subject·body_md·impact·for_program)·본문 비교.
                   다르면 **고치지 않고** 불일치 목록에 올린다(볼트가 정본 — 사람이 판정).

쓰는 법:
  python3 tests/e2e/reconcile.py --vault ~/Vault --url http://dev1:8787 --admin-token $ADMIN
  python3 tests/e2e/reconcile.py ... --dry-run          # 바꾸지 않고 보고만
  python3 tests/e2e/reconcile.py ... --json report.json # 기계용 보고
  python3 tests/e2e/reconcile.py ... --tokens tokens.json  # 관리자 토큰으로 못 올리는 서버면 from 게시판 토큰 사용
반환: 0=불일치 0 · 1=불일치 있음 · 2=서버 접속 실패
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bm  # noqa: E402
import fallback as fb  # noqa: E402


def norm(x):
    """비교용 정규화. 서버 목록 원소·볼트 파싱 결과 둘 다 받는다."""
    if "markdown" in x and not x.get("body_md") and not x.get("body"):
        x = dict(fb.parse_markdown(x["markdown"]) or {}, id=bm.lid_of(x))
    as_list = lambda v: sorted(v) if isinstance(v, list) else sorted(
        s.strip() for s in str(v or "").strip("[]").split(",") if s.strip())
    # 다시 가리지 않는다 — 서버가 마스킹을 못 했으면 볼트(폴백 때 가림)와 달라서 불일치로 드러나야 한다
    body = str(x.get("body_md", x.get("body", "")) or "").rstrip()
    subj = str(x.get("subject", "") or "").strip()
    return {"id": bm.lid_of(x) or x.get("id"), "from": x.get("from", x.get("frm", "")),
            "to": as_list(x.get("to")), "cc": as_list(x.get("cc")), "subject": subj,
            "body_md": body, "impact": x.get("impact") or "", "for_program": x.get("for_program") or ""}


def diff(a, b):
    return [k for k in fb.FIELDS if a[k] != b[k]]


def reconcile(vault, admin, tokens=None, dry=False, base=None, timeout=10.0):
    tokens = tokens or {}
    srv_items, _ = admin.export_all()
    srv, srv_dup = {}, []
    for it in srv_items:
        n = norm(it)
        if n["id"] in srv:
            srv_dup.append(n["id"])
        srv[n["id"]] = (it, n)
    vlt, vlt_dup = fb.read_vault(vault)
    rep = {"server": len(srv), "vault": len(vlt), "uploaded": [], "written": [], "marked_synced": [],
           "same": 0, "mismatch": [], "upload_failed": [], "server_dup_ids": srv_dup,
           "vault_dup_ids": vlt_dup, "export_has_id_in_markdown": None}
    md_with_id = [("id: " + i) in (it.get("markdown") or "") for i, (it, _) in srv.items() if "markdown" in it]
    if md_with_id:
        rep["export_has_id_in_markdown"] = all(md_with_id)

    for lid, (path, x) in sorted(vlt.items()):
        v = norm(x)
        if lid not in srv:
            if not dry:
                tok = tokens.get(v["from"])
                c = bm.Client(base or admin.base, tok, timeout) if tok else admin
                try:
                    c.post(bm.letter(v["from"], v["to"], v["cc"], v["subject"], v["body_md"],
                                     v["impact"], v["for_program"], lid=lid))
                except Exception as e:      # 계속 대조하고 실패만 모은다(재시도는 다음 실행에서 같은 id)
                    rep["upload_failed"].append({"id": lid, "error": str(e)[:200]})
                    continue
                fb.mark_synced(path)
            rep["uploaded"].append(lid)
            continue
        s = srv[lid][1]
        d = diff(v, s)
        if d:
            rep["mismatch"].append({"id": lid, "fields": d, "path": path,
                                    "vault": {k: v[k] for k in d}, "server": {k: s[k] for k in d}})
            continue
        rep["same"] += 1
        if x.get("board_sync") == "pending":
            if not dry:
                fb.mark_synced(path)
            rep["marked_synced"].append(lid)

    for lid, (it, s) in sorted(srv.items()):
        if lid not in vlt:
            if not dry and os.path.exists(os.path.join(fb.box(vault), fb.fname(lid))):
                rep.setdefault("kept_existing", []).append(lid)   # 같은 이름 파일(원본)이 있다 — 덮지 않음(통합 F)
                continue
            if not dry:
                if it.get("markdown") and ("id: " + lid) in it["markdown"]:
                    fb.write_raw(vault, lid, it["markdown"])        # 서버 마크다운 그대로(meta·frontmatter 보존)
                else:
                    fb.write_vault(vault, s, "synced")
            rep["written"].append(lid)
    return rep


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", required=True)
    ap.add_argument("--url", required=True)
    ap.add_argument("--admin-token", default=os.environ.get("BOARD_ADMIN_TOKEN"))
    ap.add_argument("--tokens", help='{"boards": {"proj:x": "tok"}} — from 게시판 토큰으로 올릴 때')
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json")
    ap.add_argument("--timeout", type=float, default=10.0)
    a = ap.parse_args()
    toks = json.load(open(a.tokens, encoding="utf-8"))["boards"] if a.tokens else {}
    admin = bm.Client(a.url, a.admin_token, a.timeout)
    try:
        admin.health()
    except Exception as e:
        print(f"🔴 서버 접속 실패 — 폴백 유지: {e}")
        return 2
    rep = reconcile(a.vault, admin, toks, a.dry_run)
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump(rep, fh, ensure_ascii=False, indent=2)
    tag = "(dry-run) " if a.dry_run else ""
    print(f"🔁 {tag}대조 — 서버 {rep['server']}통 · 볼트(id 있는) {rep['vault']}통")
    print(f"   같음 {rep['same']} · 서버로 올림 {len(rep['uploaded'])} · 볼트로 씀 {len(rep['written'])}"
          f" · synced 표시 {len(rep['marked_synced'])} · 올림 실패 {len(rep['upload_failed'])}")
    for k, lab in (("server_dup_ids", "서버 중복 id"), ("vault_dup_ids", "볼트 중복 id")):
        if rep[k]:
            print(f"   🔴 {lab} {len(rep[k])}: {rep[k][:5]}")
    if rep["mismatch"]:
        print(f"   🔴 불일치 {len(rep['mismatch'])}통 — 볼트가 정본, 사람이 판정:")
        for m in rep["mismatch"]:
            print(f"      {m['id']}  {','.join(m['fields'])}  {m['path']}")
    else:
        print("   🟢 불일치 0")
    return 1 if rep["mismatch"] or rep["server_dup_ids"] or rep["vault_dup_ids"] else 0


if __name__ == "__main__":
    sys.exit(main())
