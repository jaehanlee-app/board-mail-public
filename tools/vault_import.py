#!/usr/bin/env python3
"""볼트 편지 폴더 → 게시판 일괄 가져오기 (WP4·WP7, 세션 H).

쓰는 법 (저장소 루트에서, 관리자 토큰 필요):
    python3 tools/vault_import.py ~/vault/_meta/handoffs --dry-run        # 계획만: 게시판별 배정표
    python3 tools/vault_import.py ~/vault/_meta/handoffs                   # 올리기
    python3 tools/vault_import.py ~/vault/_meta/handoffs --status open     # 열린 편지만
    python3 tools/vault_import.py DIR --report import-report.json          # 결과를 JSON 으로

서버·토큰: --server / BOARD_MAIL_URL(BOARD_URL) / ~/.config/board-mail/server,
          --token / BOARD_MAIL_ADMIN_TOKEN / BOARD_MAIL_TOKEN / ~/.config/board-mail/admin_token

하는 일
- 폴더의 `*.md`(기본: 그 폴더만, `--recursive` 면 하위까지)를 이름 순으로 읽는다.
  frontmatter 없는 파일은 건너뛴다(편지 아님).
- 편지마다 id 를 정한다: frontmatter `id:` → 없으면 파일 이름(확장자 뺀 것).
  같은 id 는 이번 실행 안에서 한 번만 올리고, 서버에 이미 있으면 서버가 중복으로 무시한다(멱등).
  그래서 몇 번을 다시 돌려도 게시판에 두 번 들어가지 않는다.
- 주소별 게시판 배정: `to`·`cc` 의 주소마다 그 게시판으로, `to: all` 은 방송(모든 게시판).
  접두어 없는 이름(`team-infra`)은 서버 규칙대로 같은 이름의 role:/proj: 게시판이 모두 받는다.
  `to` 가 비면 `for_program` 앞으로, 그것도 없으면 `--orphan-to`(기본 user = 폰) 앞으로.
  `to` 에 all 과 다른 주소가 섞이면 to=all, 나머지는 cc.
- 원문 frontmatter 가 서버 형식과 다르면 원문을 `meta.vault_fmt` 에 담아 `vault_export.py`
  가 바이트 그대로 되살린다(tools/vaultfmt.py).
- 올리기 전에 왕복을 자기 검증한다: 서버에 저장될 모습으로 다시 그려 원문과 다르면 오류로 센다.

종료 코드: 0 = 모두 성공(새로 올림·중복 무시) · 1 = 오류 있음 · 2 = 설정 오류
"""
import argparse
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import boardhttp  # noqa: E402
import icloud  # noqa: E402
import vaultfmt  # noqa: E402


def scan(folder, recursive=False):
    folder = pathlib.Path(folder)
    it = folder.rglob("*.md") if recursive else folder.glob("*.md")
    # 점(.)으로 시작하는 폴더(.orig 백업 등)는 편지 보관소가 아니다 — 거기 사본이 같은 이름·다른 내용이라
    # 중복 편지로 올라간 일이 있다(2026-11-10 메일룸 .orig, 359통)
    return sorted((p for p in it if p.is_file() and not any(x.startswith(".") for x in p.relative_to(folder).parts[:-1])),
                  key=lambda p: p.relative_to(folder).as_posix())


READ_BUDGET = 60   # 초 — plan() 한 번이 파일을 읽는 데 쓰는 최대 시간


class ReadTimeout(OSError):
    pass


def _read_once(p):
    with open(p, encoding="utf-8", newline="") as f:
        return f.read()


def read_text(p, tries=3, wait=1.0, timeout=8.0):
    # newline="" — CRLF 도 그대로 읽어 바이트 왕복을 지킨다
    # iCloud 가 파일을 내려받는 중이면 읽기가 몇 초~몇 분 멈추거나 OSError(EDEADLK·EAGAIN·ECANCELED…)가 난다
    # (2026-11-08: 옮겨진 gpu-alert 수백 통 때문에 2분 주기 import 가 멈췄다). 그래서
    #  - 읽기를 별도 데몬 스레드에서 하고 timeout 초 안에 안 끝나면 ReadTimeout 으로 그 파일만 건너뛴다
    #    (스레드는 계속 돌아 내려받기를 마치니 다음 틱엔 읽힌다),
    #  - OSError 는 tries 번(wait 초 간격) 다시 읽는다. 끝내 안 되면 OSError 를 올리고 부르는 쪽이 그 파일만 건너뛴다.
    import threading
    import time
    for i in range(tries):
        box = {}

        def work():
            try:
                box["text"] = _read_once(p)
            except BaseException as e:  # noqa: BLE001
                box["err"] = e
        th = threading.Thread(target=work, daemon=True)
        th.start()
        th.join(timeout)
        if th.is_alive():
            raise ReadTimeout("읽기가 %g초 안에 안 끝남(iCloud 내려받는 중?)" % timeout)
        if "text" in box:
            return box["text"]
        e = box["err"]
        if not isinstance(e, OSError):
            raise e
        if i == tries - 1:
            raise e
        time.sleep(wait)


def plan(folder, recursive=False, status=None, from_prefix="role", orphan_to="user", unchanged=None,
         known_ids=None, known=()):
    """→ (항목 목록, 건너뛴 목록). 항목: {path, rel, post, info, selfcheck, sig}.
    unchanged: {rel: [mtime_ns, size]} — 같으면 읽지 않고 건너뛴다(--state)."""
    folder = pathlib.Path(folder)
    items, skipped = [], []
    slow = 0
    import time
    t_end = time.monotonic() + READ_BUDGET
    for p in scan(folder, recursive):
        rel = p.relative_to(folder).as_posix()
        if time.monotonic() > t_end:   # 한 틱의 읽기 예산(iCloud 가 천천히 내려받을 때) — 읽은 것까지 처리·기록, 나머지는 다음 틱
            skipped.append({"rel": "(이후 파일)", "why": "일시 오류: 읽기 시간 예산 %d초 소진 — 이번 틱은 여기까지" % READ_BUDGET,
                            "transient": True})
            break
        try:
            st = p.stat()
        except OSError as e:   # 스캔 뒤 옮겨졌다 — 일시 오류로 건너뛴다(다음 틱에 다시)
            skipped.append({"rel": rel, "why": "일시 오류(읽지 못함): %s" % e, "transient": True})
            continue
        sig = [st.st_mtime_ns, st.st_size]
        if unchanged is not None and unchanged.get(rel) == sig:
            continue
        try:
            text = read_text(p)
            post, info = vaultfmt.build_post(text, rel, from_prefix, orphan_to, known=known)
        except vaultfmt.NotALetter as e:
            skipped.append({"rel": rel, "why": str(e)})
            continue
        except UnicodeDecodeError:
            skipped.append({"rel": rel, "why": "UTF-8 아님"})
            continue
        except OSError as e:   # 재시도 뒤에도 못 읽음 — 이 파일만 건너뛴다. state 에 안 적으니 다음 틱에 자연 재시도
            icloud.request_download(p)   # 내려받기를 스스로 요청 — 다음 틱엔 읽힌다
            skipped.append({"rel": rel, "why": "일시 오류(읽지 못함): %s" % e, "transient": True})
            if isinstance(e, ReadTimeout):
                slow += 1
                if slow >= 5:   # iCloud 가 한꺼번에 내려받는 중 — 이번 틱은 여기서 접고 읽은 것까지만 처리, 나머지는 다음 틱
                    skipped.append({"rel": "(이후 파일)", "why": "일시 오류: 읽기 지연 %d건 — 이번 틱은 여기까지" % slow,
                                    "transient": True})
                    break
            continue
        if status and str(post["meta"].get("status", "")) not in status:
            skipped.append({"rel": rel, "why": "status=%s" % post["meta"].get("status", "")})
            continue
        sim = dict(post, created_at="")
        try:
            r_rel, r_text = vaultfmt.render_letter(sim)
            ok = (r_rel == rel and r_text == text)
        except Exception as e:  # noqa: BLE001 — 보고만
            ok, r_rel = False, str(e)
        items.append({"path": str(p), "rel": rel, "post": post, "info": info, "sig": sig, "text": text,
                      "selfcheck": ok or (info["masked"] > 0 and "masked"), "args": (from_prefix, orphan_to), "known": known})
    _split_name_clashes(items, folder, known_ids or {})
    return items, skipped


def ack_boards(cli, post, pool):
    """관리자 토큰으로 받는 게시판마다 대신 ack. 수신 게시판이 아니면(403) 건너뛴다."""
    done = []
    for bd in vaultfmt.recipients(post, pool):
        if bd.startswith(("*:", "(")):
            continue
        try:
            _, r = cli.req("POST", "/v0/letters/%s/ack" % post["id"].replace(":", "%3A"), {"board": bd})
            if not (r or {}).get("already"):
                done.append(bd)
        except boardhttp.HttpError:
            pass
    return done


# 서버가 편지 내용 때문에 거절한 것 — 다시 보내도 결과가 같다(주소 모호·다른 발신자의 같은 id·회신 대상 불일치)
PERMANENT_REJECT = {"ambiguous_address", "id_conflict", "reply_target_mismatch", "unknown_recipient"}
# 서버의 거절 규칙이 바뀌면 올린다 — 상태 파일의 버전이 다르면 지난 판정(영구 거절 포함)을 믿지 않고 한 번 다시 훑는다
RULES_VERSION = 2


def _notice_id(post, code):
    import hashlib
    return "reject-" + hashlib.sha1(("%s|%s" % (post.get("id"), code)).encode("utf-8")).hexdigest()[:12]

_HOW_TO_FIX = {
    "reply_target_mismatch": "회신이면 `to:` 에 원 편지를 보낸 주소를 넣어라(role:X 와 proj:X 를 헷갈린 경우가 많다). "
                             "일부러 다른 곳에 보내는 거라면 frontmatter 에 `force: true` 를 더해 다시 저장하라.",
    "ambiguous_address": "꼬리 없는 주소가 여러 기기에 걸려 있다. 메시지의 후보 중 하나로 `to:` 를 고쳐라.",
    "unknown_recipient": "받는 주소가 게시판에 없다(오타이거나 지워진 주소). 사유 줄의 후보 중 하나로 `to:`/`cc:` 를 고쳐라. "
                         "새 세션이면 토큰 발급을 먼저 요청하라.",
    "id_conflict": "같은 id 의 다른 발신자 편지가 이미 있다. frontmatter `id:` 를 바꿔라.",
}


def notify_rejected(cli, post, payload):
    """서버가 거절한 편지의 발신자에게 알림 편지를 한 통 보낸다(같은 편지·같은 사유는 한 번만 — id 가 정해져 있다).
    보내지 못해도 가져오기는 계속한다. 알렸으면 True."""
    code = payload.get("error") if isinstance(payload, dict) else None
    frm = post.get("from")
    if not frm or not vaultfmt.ADDR_FULL_RE.match(frm):
        return False
    if str((post.get("meta") or {}).get("status", "open")) != "open":
        return False                      # 이미 닫힌 옛 편지는 알려도 할 일이 없다
    nid = _notice_id(post, code)
    msg = (payload.get("message") if isinstance(payload, dict) else str(payload)) or ""
    body = ("# 편지가 게시판에 들어가지 않았다\n\n"
            "- 편지: `%s` (제목: %s)\n- 사유: `%s` — %s\n\n%s\n\n"
            "고쳐서 저장하면 다음 가져오기 때 다시 시도한다. 지금 상태로는 받는 쪽에 가지 않았다.\n"
            % (post.get("id"), post.get("subject") or "(없음)", code, msg, _HOW_TO_FIX.get(code, "")))
    try:
        _, out = cli.req("POST", "/v0/letters", {"id": nid, "from": "proj:server-tools", "to": [frm],
                                        "subject": "[거부] 편지가 서버에 안 들어갔다: %s" % post.get("id"),
                                        "body_md": body, "impact": "high"})
        return not (out or {}).get("duplicate")        # 새로 보낸 알림만 센다(이미 보낸 알림 재시도는 세지 않는다)
    except (boardhttp.HttpError, OSError):
        return False

def _sync_status(cli, post):
    """볼트 status(open 아님) → 게시판. 게시판이 아직 open 일 때만 바꾼다(게시판에서 따로 닫힌 것은 그대로)."""
    lid = post["id"].replace(":", "%3A")
    _, cur = cli.req("GET", "/v0/letters/" + lid)
    if cur.get("status") != "open":
        return "kept"
    cli.req("POST", "/v0/letters/%s/status" % lid, {"status": str(post["meta"]["status"]), "by": "vault-sync"})
    return "synced"


def _split_name_clashes(items, folder=None, known_ids=None):
    """id 를 파일 이름에서 정한(frontmatter id 없는) 편지끼리 id 가 같은데 내용이 다르면(하위 폴더의 같은 이름 등)
    맨 위 폴더·이름 순 첫 파일만 그 id 를 쓰고 나머지는 경로 해시를 붙인다. 내용까지 같으면 진짜 사본 → 그대로
    (「폴더 안 같은 id」로 하나만 올린다)."""
    groups = {}
    for it in items:
        if not it["info"]["had_id"]:
            groups.setdefault(it["post"]["id"], []).append(it)
    here = {it["rel"] for it in items}
    taken = {}                       # 지난 실행(--state)에서 그 id 를 쓴 다른 파일 — 아직 있으면 겹침, 없으면 옮긴 것
    for rel, lid in (known_ids or {}).items():
        if rel not in here and folder is not None and (pathlib.Path(folder) / rel).is_file():
            taken.setdefault(lid, rel)
    for lid, grp in groups.items():
        if lid in taken:
            for it in grp:
                _reassign(it, taken[lid])
            continue
        if len(grp) < 2:
            continue
        grp.sort(key=lambda it: (it["rel"].count("/"), it["rel"]))
        first = grp[0]["text"]
        for it in grp[1:]:
            if it["text"] == first:
                continue
            _reassign(it, grp[0]["rel"])


def _reassign(it, other_rel):
    post, info = vaultfmt.build_post(it["text"], it["rel"], *it["args"], force_id=vaultfmt.unique_id(it["rel"]),
                                     known=it.get("known", ()))
    info["notes"].append("같은 이름의 다른 편지(%s)와 겹쳐 id 를 %s 로" % (other_rel, post["id"]))
    sim = dict(post, created_at="")
    r_rel, r_text = vaultfmt.render_letter(sim)
    it.update(post=post, info=info,
              selfcheck=(r_rel == it["rel"] and r_text == it["text"]) or (info["masked"] > 0 and "masked"))


def stored_rel(letter):
    """서버 편지가 가져올 때 어느 파일이었나(vault_fmt 의 파일 이름, 없으면 <id>.md)."""
    h = (letter.get("meta") or {}).get(vaultfmt.HINT_KEY)
    if not h:
        return None
    try:
        _, payload = vaultfmt.decode_hint(h)
    except ValueError:
        return None
    return payload.get("f") or (letter["id"] + ".md")


def main(argv=None):
    ap = argparse.ArgumentParser(description="볼트 편지 → 게시판 일괄 가져오기")
    ap.add_argument("folder")
    ap.add_argument("--server")
    ap.add_argument("--token", help="관리자 토큰 (가능하면 환경변수로)")
    ap.add_argument("--recursive", action="store_true")
    ap.add_argument("--status", action="append", help="이 status 만 (여러 번 가능: --status open)")
    ap.add_argument("--from-prefix", default="role", help="접두어 없는 from 에 붙일 것 (기본 role)")
    ap.add_argument("--orphan-to", default="user", help="to·for_program 모두 빈 편지의 받는 곳")
    ap.add_argument("--ack", choices=["none", "closed", "closed+broadcast", "all"], default="none",
                    help="받는 게시판들에서 읽음 처리: closed = status 가 open 이 아닌 편지 전부(이미 있던 것 포함 —"
                         " 전환 때 묵은 편지로 깨우지 않기, 볼트에서 닫은 것 반영), all = 이번에 새로 든 편지 전부"
                         " (장애 중 볼트로 이미 전달된 편지 메우기), closed+broadcast = closed 에 더해 열린 방송(to: all)도"
                         " — 볼트 방송은 열린 채 남기 쉬워 P3 첫날 80명이 묵은 방송 100여 통으로 깨던 것(통합 F 2라운드)")
    ap.add_argument("--sync-status", action="store_true",
                    help="볼트에서 닫힌(done·closed 등 open 이 아닌) 편지가 게시판에선 아직 open 이면 그 status 로 맞춘다"
                         " (by=vault-sync). 볼트→게시판 한 방향뿐: 게시판에서만 닫힌 편지·볼트가 open 인 편지는 건드리지 않는다")
    ap.add_argument("--dry-run", action="store_true", help="서버에 올리지 않고 배정표만")
    ap.add_argument("--state", help="파일 상태 기록(JSON) — 지난번과 같은 파일(mtime·크기)은 건너뛴다. 주기 실행용")
    ap.add_argument("--report", help="결과 JSON 파일")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)

    folder = pathlib.Path(a.folder)
    if not folder.is_dir():
        print("폴더가 없다: %s" % folder, file=sys.stderr)
        return 2
    state_path = pathlib.Path(a.state) if a.state else None
    state, state_ids, rejected_prev = {}, {}, {}
    if state_path and state_path.is_file():
        _st = json.loads(state_path.read_text(encoding="utf-8"))
        state, state_ids = _st.get("files", {}), _st.get("ids", {})
        rejected_prev = _st.get("rejected", {})
        if _st.get("rv") != RULES_VERSION:      # 규칙이 바뀌었다 — 지난 「끝」·「거절」 판정을 버리고 전체를 한 번 다시 훑는다
            state = {}
    cli = None
    known = []
    if not a.dry_run:
        token = boardhttp.resolve_token(a.token)
        if not token:
            print("관리자 토큰이 없다 (--token 또는 BOARD_MAIL_ADMIN_TOKEN)", file=sys.stderr)
            return 2
        cli = boardhttp.Client(boardhttp.resolve_url(a.server), token)
        try:
            _, b = cli.req("GET", "/v0/boards")
            known = [x["address"] for x in b.get("boards", [])]
        except boardhttp.HttpError as e:
            print("게시판 목록 실패 (관리자 토큰인가?): %s" % e, file=sys.stderr)
            return 2

    items, skipped = plan(folder, a.recursive, set(a.status) if a.status else None,
                          a.from_prefix, a.orphan_to, state if state_path else None, known_ids=state_ids, known=known)

    # 배정표용 — 서버가 아는 게시판 + 이번 편지들에 나오는 전체 주소
    pool = set(known)
    for it in items:
        for a_ in [it["post"]["from"]] + it["post"]["to"] + it["post"]["cc"]:
            if ":" in a_:
                pool.add(a_)
    pool = sorted(pool)

    # 이번 실행 안의 같은 id
    seen = {}
    results = []
    counts = {"new": 0, "duplicate": 0, "same_id_in_folder": 0, "error": 0,
              "skipped": len(skipped), "selfcheck_fail": 0, "masked": 0, "noncanonical": 0,
              "acked": 0, "status_synced": 0, "rejected": 0}
    boards = {}
    for it in items:
        post, rel = it["post"], it["rel"]
        res = {"rel": rel, "id": post["id"], "notes": it["info"]["notes"]}
        if not it["info"]["canonical"]:
            counts["noncanonical"] += 1
        if it["info"]["masked"]:
            counts["masked"] += 1
            res["masked"] = it["info"]["masked"]
        if it["selfcheck"] is False:
            counts["selfcheck_fail"] += 1
            res["selfcheck"] = "fail"
        # 내용 비교: id 와 meta.vault_fmt(파일 이름이 섞인 왕복 꼬리표)는 뺀다
        body_sig = json.dumps({k: ({mk: mv for mk, mv in v.items() if mk != "vault_fmt"} if k == "meta" else v)
                               for k, v in post.items() if k != "id"}, ensure_ascii=False, sort_keys=True)
        if post["id"] in seen:
            res["first"] = seen[post["id"]][0]
            if seen[post["id"]][1] == body_sig:
                counts["same_id_in_folder"] += 1
                res["result"] = "same_id_in_folder"
            else:
                # id 가 같은데 내용이 다르다 — 하위 폴더의 같은 파일 이름(id 없는 편지는 파일 이름이 id).
                # 조용히 건너뛰면 그 편지는 영영 안 들어간다 → 오류로 세고 상태에도 「끝」으로 적지 않는다(통합 F 검토)
                counts["error"] += 1
                res["result"] = "error"
                res["error"] = "같은 id(%s)·다른 내용이 %s 에도 있다 — 한쪽 frontmatter 에 id: 를 달아라" % (
                    post["id"], seen[post["id"]][0])
            results.append(res)
            continue
        seen[post["id"]] = (rel, body_sig)
        for bd, why in vaultfmt.recipients(post, pool).items():
            row = boards.setdefault(bd, {"to": 0, "cc": 0, "all": 0})
            for w in why:
                row[w] += 1
        if a.dry_run:
            res["result"] = "planned"
        else:
            closed_ = str(post["meta"].get("status", "open")) != "open"
            if a.ack == "closed+broadcast" and post.get("to") == ["all"]:
                closed_ = True
            body = post
            if (a.ack in ("closed", "closed+broadcast") and closed_) or a.ack == "all":
                # 저장과 읽음을 한 트랜잭션에서(서버 ⊕ ack_for) — 긴 폴링 감시가 ack 보다 먼저 깨지 않게.
                # 이미 있던 편지면 서버는 ack_for 를 무시한다 → 아래 ack_boards 가 맞춘다(옛 서버도 같다).
                targets = [b for b in vaultfmt.recipients(post, pool)
                           if b == "user" or vaultfmt.ADDR_FULL_RE.match(b)]   # 서버 목록의 접두어 없는 이름은 뺀다
                body = dict(post, ack_for=targets) if targets else post
            try:
                st, out = cli.req("POST", "/v0/letters", body)
                if out.get("duplicate") and not it["info"]["had_id"]:
                    # 파일 이름에서 만든 id 가 서버의 다른 편지와 겹쳤나? (다른 파일이 아직 있고 본문이 다르면 겹침)
                    _, old = cli.req("GET", "/v0/letters/" + post["id"].replace(":", "%3A"))
                    orel = stored_rel(old)
                    if orel and orel != rel and (folder / orel).is_file() and old.get("body_md") != post["body_md"]:
                        _reassign(it, orel)
                        post = it["post"]
                        res["id"], res["notes"] = post["id"], it["info"]["notes"]
                        body = dict(post, ack_for=body["ack_for"]) if "ack_for" in body else post
                        st, out = cli.req("POST", "/v0/letters", body)
                res["result"] = "duplicate" if out.get("duplicate") else "new"
                res["cursor"] = out.get("cursor")
                counts[res["result"]] += 1
                prev = rejected_prev.pop(rel, None)
                if prev and res["result"] == "new":                      # 전에 거절됐다가 고쳐서 들어갔다 — 열려 있던 [거부] 알림을 닫는다
                    try:
                        cli.req("POST", "/v0/letters/%s/status" % prev["nid"].replace(":", "%3A"),
                                {"status": "done", "by": "vault-sync"})
                        res["notice_closed"] = prev["nid"]
                    except (boardhttp.HttpError, OSError):
                        pass
                closed = closed_
                # closed: 닫힌 편지는 새로 들었든 이미 있었든 받는 게시판 전부에서 읽음(ack 는 멱등).
                #   — 그때 없던 게시판(나중에 발급)·볼트에서 뒤늦게 닫은 편지까지 맞춘다.
                # all: 새로 든 편지만(이미 있던 열린 편지를 읽음으로 바꾸지 않는다).
                if (a.ack in ("closed", "closed+broadcast") and closed) or (a.ack == "all" and res["result"] == "new"):
                    res["acked"] = list(out.get("acked_for") or []) + [
                        b for b in ack_boards(cli, post, pool) if b not in (out.get("acked_for") or [])]
                    counts["acked"] += len(res["acked"])
                if a.sync_status and closed_ and res["result"] == "duplicate":
                    res["status_sync"] = _sync_status(cli, post)
                    if res["status_sync"] == "synced":
                        counts["status_synced"] += 1
            except boardhttp.HttpError as e:
                code = e.payload.get("error") if isinstance(e.payload, dict) else None
                if code in PERMANENT_REJECT:
                    # 서버가 내용 때문에 영구 거절한 옛 편지 — 다시 보내도 같은 답이다. 상태에 적어 파일이 바뀔 때까지
                    # 건너뛴다(그동안 매 틱 오류로 세어 작업이 늘 「실패」로 보이던 것 · infra 261206)
                    res["result"] = "rejected"
                    res["error"] = e.payload
                    res["notified"] = notify_rejected(cli, post, e.payload)
                    counts["rejected"] += 1
                    counts["notified"] = counts.get("notified", 0) + (1 if res["notified"] else 0)
                    rejected_prev[rel] = {"nid": _notice_id(post, code), "code": code}
                else:
                    res["result"] = "error"
                    res["error"] = e.payload
                    counts["error"] += 1
            except OSError as e:
                res["result"] = "error"
                res["error"] = "서버 불통: %s" % e
                counts["error"] += 1
        results.append(res)

    unknown = sorted(b for b in boards if b not in known and not b.startswith(("*:", "(")) and b != "user")
    if not a.quiet:
        print("📥 %s — 편지 %d통 (건너뜀 %d)%s" % (folder, len(items), len(skipped),
                                             "  [계획만]" if a.dry_run else ""))
        print("   새로 %(new)d · 서버 중복 무시 %(duplicate)d · 폴더 안 같은 id %(same_id_in_folder)d"
              " · 오류 %(error)d · 원문 보존 %(noncanonical)d · 마스킹 %(masked)d"
              " · 자기검증 실패 %(selfcheck_fail)d · 읽음 처리 %(acked)d" % counts)
        if a.sync_status:
            print("   status 반영 %d" % counts["status_synced"])
        print("   게시판 배정 (to/cc/all):")
        for bd in sorted(boards):
            r = boards[bd]
            print("     %-32s %4d %4d %4d" % (bd, r["to"], r["cc"], r["all"]))
        if not a.dry_run and unknown:
            print("   ⚠️ 토큰이 없던 주소 %d개 — tools/assign_boards.py 로 발급하라: %s"
                  % (len(unknown), ", ".join(unknown[:12]) + (" …" if len(unknown) > 12 else "")))
        for r in results:
            if r.get("result") == "error" or r.get("selfcheck") == "fail":
                print("   ❌ %s  %s" % (r["rel"], r.get("error") or "왕복 자기검증 실패"))
            elif r.get("result") == "rejected":
                print("   ⛔ 영구 거절(다음부터 건너뜀) %s  %s" % (r["rel"], r.get("error")))
        for s in skipped[:20]:
            print("   · 건너뜀 %s (%s)" % (s["rel"], s["why"]))
    n_tr = sum(1 for x in skipped if x.get("transient"))
    if n_tr and a.quiet:
        print("일시 오류 %d건 건너뜀 (다음 틱에 다시 읽음)" % n_tr)
    if a.quiet and a.sync_status and not a.dry_run:   # 상시 작업은 --quiet — 로그에 한 줄은 남긴다
        print("status 반영 %d · 오류 %d · 영구 거절 %d(건너뜀 · 발신자 알림 %d)"
              % (counts["status_synced"], counts["error"], counts["rejected"], counts.get("notified", 0)))
    if state_path and not a.dry_run:
        ok = {r["rel"] for r in results if r.get("result") in ("new", "duplicate", "same_id_in_folder", "rejected")}
        for it in items:
            if it["rel"] in ok:
                state[it["rel"]] = it["sig"]
                state_ids[it["rel"]] = it["post"]["id"]
        tmp = state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"files": state, "ids": state_ids, "rejected": rejected_prev, "rv": RULES_VERSION},
                                    ensure_ascii=False), encoding="utf-8")
        tmp.replace(state_path)
    if a.report:
        pathlib.Path(a.report).write_text(json.dumps(
            {"counts": counts, "boards": boards, "unknown_boards": unknown,
             "results": results, "skipped": skipped}, ensure_ascii=False, indent=1), encoding="utf-8")
    return 1 if (counts["error"] or counts["selfcheck_fail"]) else 0


if __name__ == "__main__":
    sys.exit(main())
