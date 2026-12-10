#!/usr/bin/env python3
"""게시판 편지 → 볼트 형식 .md 내보내기 (WP4 사본, 세션 H).

쓰는 법 (관리자 토큰):
    python3 tools/vault_export.py OUT_DIR                     # 전부
    python3 tools/vault_export.py OUT_DIR --state export.json # 지난번 커서부터(증분) — 주기 실행용
    python3 tools/vault_export.py VAULT_DIR --check           # 쓰지 않고 대조만(없음·다름 목록)
    python3 tools/vault_export.py OUT_DIR --overwrite         # 내용이 다른 기존 파일도 바꿔 씀

형식
- `tools/vault_import.py` 로 가져온 편지: 원본 파일 이름·바이트 그대로(`meta.vault_fmt` 사용).
- 게시판에서 처음 쓴 편지: `<id>.md`, 서버 `letterfmt.to_markdown` 그대로
  (frontmatter 순서 type, domain, from, to, cc, for_program, created, updated, status, needs_review,
  impact, 나머지 meta, 맨 끝 id).

기존 파일
- 같은 id 의 편지가 다른 이름으로 이미 있으면(예: `client/board_send.py` 가 볼트에 쓰고 올린 원본) 쓰지 않는다
  (「다른 이름으로 있음」). frontmatter `id:` 또는 파일 이름으로 찾는다.
- 같은 내용 → 그대로(같음), 없음 → 씀(새로), 다름 → 기본은 건드리지 않고 「다름」으로 보고
  (볼트 쪽에서 처리 기록을 덧붙였을 수 있다 — 볼트가 정본). `--overwrite` 면 바꿔 쓴다.

iCloud 일시 오류(EDEADLK·EAGAIN·내려받는 중 멈춤): 읽기·쓰기를 3번(1초 간격) 다시 해 보고, 그래도 안 되면 그 편지만
건너뛴다(「일시 오류」 — 커서가 그 앞에서 멈춰 다음 틱에 다시 시도, 실패 횟수(fails)에는 안 센다). 한 번 읽기·쓰기는 8초 안에
안 끝나면 포기, 한 틱의 파일 입출력은 합쳐서 60초 예산.

종료 코드: 0 = 다름·오류 없음(일시 오류만 있어도 0) · 1 = 다름 또는 오류 있음 · 2 = 설정 오류
"""
import argparse
import errno
import json
import os
import pathlib
import sys
import tempfile
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import boardhttp  # noqa: E402
import icloud  # noqa: E402
import vaultfmt  # noqa: E402


IO_BUDGET = 60       # 초 — 한 틱의 파일 입출력 총 예산(iCloud 가 천천히 내려받을 때)


class IOTimeout(OSError):
    pass


# iCloud·파일 잠금 때문에 잠깐 생기는 오류만 일시로 본다. 권한(EACCES·EPERM)·디렉터리(EISDIR)·공간(ENOSPC)은 진짜 오류.
TRANSIENT_ERRNO = {errno.EDEADLK, errno.EAGAIN, errno.EBUSY, errno.EINTR, errno.ETIMEDOUT}
if hasattr(errno, "ECANCELED"):
    TRANSIENT_ERRNO.add(errno.ECANCELED)


def is_transient(e):
    return isinstance(e, IOTimeout) or (isinstance(e, OSError) and e.errno in TRANSIENT_ERRNO)


def retry_io(fn, tries=3, wait=1.0, timeout=8.0):
    """fn() 을 데몬 스레드에서 돌려 timeout 초 안에 안 끝나면 IOTimeout, OSError 면 tries 번 다시(wait 초 간격).
    스레드는 계속 돌아 iCloud 내려받기를 마치니 다음 틱엔 된다. 쓰기는 임시 파일+교체라 겹쳐도 같은 결과다."""
    for i in range(tries):
        box = {}

        def work():
            try:
                box["v"] = fn()
            except BaseException as e:  # noqa: BLE001
                box["err"] = e
        th = threading.Thread(target=work, daemon=True)
        th.start()
        th.join(timeout)
        if th.is_alive():
            raise IOTimeout("입출력이 %g초 안에 안 끝남(iCloud 내려받는 중?)" % timeout)
        if "err" not in box:
            return box.get("v")
        e = box["err"]
        if not is_transient(e) or i == tries - 1:
            raise e
        time.sleep(wait)


def _read_file(path):
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def write_atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-", suffix=".md")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def safe_rel(rel):
    p = pathlib.PurePosixPath(rel)
    if p.is_absolute() or ".." in p.parts or not p.parts:
        raise ValueError("파일 경로가 이상하다: %r" % rel)
    return pathlib.Path(*p.parts)


def index_ids(out):
    """볼트 폴더의 편지 id → 상대 경로. frontmatter `id:` 가 있으면 그것, 없으면 파일 이름."""
    idx = {}
    if not out.is_dir():
        return idx
    for p in sorted(out.rglob("*.md")):
        rel = p.relative_to(out).as_posix()
        if any(x.startswith(".") for x in rel.split("/")[:-1]):   # .orig 같은 점 폴더는 건너뛴다
            continue
        try:
            head = retry_io(lambda p=p: _read_file(p))     # frontmatter 가 길어도 id 를 놓치지 않게 전부(편지는 작다)
            _, fm_body, _ = vaultfmt.split_letter(head)
            lid = vaultfmt.parse_fm(fm_body).get("id")
        except (vaultfmt.NotALetter, UnicodeDecodeError, OSError):
            continue
        if not isinstance(lid, str) or not lid:
            lid = vaultfmt.derive_id(rel)
        idx.setdefault(lid, rel)
    return idx


GIVE_UP = 3      # 같은 편지가 이만큼 연속으로 실패하면 커서를 더 붙잡지 않는다(상태 파일 fails 에 남아 매번 보고)


def _status_synced(old, server_status, lt=None):
    """볼트 파일의 frontmatter `status: open` 한 줄만 서버가 닫은 상태로 바꾼 본문. 바꿀 게 없으면 None.

    서버에서 done·ack·닫힘이 된 편지가 볼트 파일에선 계속 open 으로 남아 inbox.py 가 「묵은 high 🔴」를 띄우는
    어긋남(261211)을 줄인다. 안전 규칙: 파일이 open 이고 서버가 open 이 아닐 때만, frontmatter 안의 그 한 줄만 바꾼다
    (본문·다른 줄·줄 끝 형식 그대로). 다시 열기(서버 open·파일 closed)는 건드리지 않는다(볼트가 정본)."""
    if not server_status or server_status == "open" or not old.startswith("---"):
        return None
    if lt is not None and not _single_recipient(lt):
        return None
    end = old.find("\n---", 3)
    if end < 0:
        return None
    head, rest = old[:end], old[end:]
    import re
    m = re.search(r"(?m)^status:[ \t]*open[ \t]*(\r?)$", head)
    if not m:
        return None
    new_head = head[:m.start()] + "status: " + str(server_status) + m.group(1) + head[m.end():]
    return new_head + rest


def _single_recipient(lt):
    """to 하나·cc 없음·방송 아님. 여러 수신자 편지는 sync-status 대상이 아니다 — 한 수신자의 done 이 파일 status 로 적히면
    가져오기(--ack closed)가 그 편지를 받는 게시판 전부 읽음 처리해 다른 수신자 편지를 지운다(board-server 주의 1)."""
    to, cc = lt.get("to") or [], lt.get("cc") or []
    to = [to] if isinstance(to, str) else list(to)
    cc = [cc] if isinstance(cc, str) else list(cc)
    return len(to) == 1 and to != ["all"] and not cc


def export(cli, out, since="0", check=False, overwrite=False, give_up=(), sync_status=False):
    counts = {"new": 0, "same": 0, "different": 0, "overwritten": 0, "missing": 0, "error": 0,
              "in_vault": 0, "transient": 0, "synced": 0, "would_sync": 0}
    rows = []
    cursor = since
    idx = index_ids(out)
    hold = None          # 실패한 편지 바로 앞 커서 — 상태 파일은 여기서 멈춰 다음 실행이 다시 시도한다
    t_end = time.monotonic() + IO_BUDGET
    for lt, cur in cli.paged("/v0/letters", since):
        cursor = str(lt.get("cursor") or lt.get("seq") or cur)
        if time.monotonic() > t_end:     # 입출력 예산 소진 — 여기서 멈추고 다음 틱이 이어서(커서가 이 편지 앞에 머문다)
            counts["transient"] += 1
            rows.append({"id": lt.get("id"), "result": "transient", "error": "입출력 시간 예산 %d초 소진 — 이번 틱은 여기까지" % IO_BUDGET})
            hold = _hold(hold, lt)
            break
        try:
            rel, text = vaultfmt.render_letter(lt)
            path = out / safe_rel(rel)
        except Exception as e:  # noqa: BLE001
            counts["error"] += 1
            rows.append({"id": lt.get("id"), "result": "error", "error": str(e)})
            if lt.get("id") not in give_up:
                hold = _hold(hold, lt)
            continue
        other = idx.get(lt["id"])
        if other is not None and other != rel and not path.exists():
            # 같은 id 의 편지가 볼트에 다른 이름으로 이미 있다(board_send.py 가 쓴 원본 등) — 사본을 또 만들지 않는다
            res = "in_vault"
            if sync_status:
                try:
                    op = out / safe_rel(other)
                    old = retry_io(lambda: _read_file(op))
                    synced = _status_synced(old, lt.get("status"), lt)
                    if synced is not None:
                        if check:
                            res = "would_sync"      # --check: 쓰지 않고 세기만(첫 배포 전 허위 🔴 크기 측정)
                        else:
                            retry_io(lambda: write_atomic(op, synced))
                            res = "synced"
                except (OSError, UnicodeDecodeError):
                    pass            # 다음 틱에 다시 — 상태 맞추기는 덤이라 커서를 붙잡지 않는다
            counts[res] += 1
            rows.append({"id": lt["id"], "file": other, "result": res})
            continue
        try:
            if path.exists():
                old = retry_io(lambda: _read_file(path))
                synced = _status_synced(old, lt.get("status"), lt) if sync_status else None
                if synced is not None:      # 가져온 편지의 사본은 원본 바이트라 old == text 여도 서버 상태는 다를 수 있다
                    if check:
                        res = "would_sync"
                    else:
                        retry_io(lambda: write_atomic(path, synced))
                        res = "synced"
                elif old == text:
                    res = "same"
                elif check or not overwrite:
                    res = "different"
                elif lt.get("masked_count"):
                    # 서버 사본은 마스킹된 본문 — 볼트 원본(정본)을 그것으로 덮으면 원문이 영영 사라진다(통합 F 검토)
                    res = "different"
                else:
                    retry_io(lambda: write_atomic(path, text))
                    res = "overwritten"
            elif check:
                res = "missing"
            else:
                retry_io(lambda: write_atomic(path, text))
                res = "new"
        except OSError as e:
            if not is_transient(e):
                counts["error"] += 1
                rows.append({"id": lt["id"], "file": rel, "result": "error", "error": str(e)})
                if lt.get("id") not in give_up:
                    hold = _hold(hold, lt)
                continue
            # iCloud 일시 오류 — 3번 다시 해 봐도 안 됐다. 이 편지만 건너뛰고 다음 틱에 다시(실패 횟수에는 안 센다)
            counts["transient"] += 1
            rows.append({"id": lt["id"], "file": rel, "result": "transient", "error": str(e)})
            if path.exists():
                icloud.request_download(path)   # 내려받기를 스스로 요청
            hold = _hold(hold, lt)
            continue
        except UnicodeDecodeError as e:
            counts["error"] += 1
            rows.append({"id": lt["id"], "file": rel, "result": "error", "error": str(e)})
            if lt.get("id") not in give_up:
                hold = _hold(hold, lt)
            continue
        counts[res] += 1
        rows.append({"id": lt["id"], "file": rel, "result": res})
    cursor = getattr(cli, "last_cursor", cursor) or cursor
    if hold is not None and int(hold) < int(cursor or 0):
        cursor = hold
    return counts, rows, cursor


def _hold(hold, lt):
    seq = int(lt.get("seq") or lt.get("cursor") or 0)
    h = str(max(seq - 1, 0))
    return h if hold is None or int(h) < int(hold) else hold


def main(argv=None):
    ap = argparse.ArgumentParser(description="게시판 → 볼트 형식 .md 내보내기")
    ap.add_argument("out")
    ap.add_argument("--server")
    ap.add_argument("--token")
    ap.add_argument("--since", default="0", help="이 커서 뒤부터 (기본 처음부터)")
    ap.add_argument("--state", help="커서 상태 파일 — 있으면 그 커서부터, 끝나면 갱신")
    ap.add_argument("--check", action="store_true", help="쓰지 않고 대조만")
    ap.add_argument("--overwrite", action="store_true")
    ap.add_argument("--sync-status", action="store_true",
                    help="볼트 파일이 status: open 인데 서버가 닫은 편지는 그 한 줄만 서버 상태로 맞춘다"
                         "(증분 --state 로는 옛 편지 상태 변경을 못 볼 수 있으니 가끔 --state 없이 전체로 한 번)")
    ap.add_argument("--report", help="결과 JSON 파일")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)

    token = boardhttp.resolve_token(a.token)
    if not token:
        print("관리자 토큰이 없다 (--token 또는 BOARD_MAIL_ADMIN_TOKEN)", file=sys.stderr)
        return 2
    cli = boardhttp.Client(boardhttp.resolve_url(a.server), token)
    out = pathlib.Path(a.out)
    if not a.check:
        out.mkdir(parents=True, exist_ok=True)
    since = a.since
    state = pathlib.Path(a.state) if a.state else None
    fails = {}
    if state and state.is_file():
        _st = json.loads(state.read_text(encoding="utf-8"))
        since, fails = _st.get("cursor", since), _st.get("fails", {})
    give_up = {k for k, n in fails.items() if n >= GIVE_UP}
    try:
        try:
            counts, rows, cursor = export(cli, out, since, a.check, a.overwrite, give_up, a.sync_status)
        except boardhttp.HttpError as e:
            if e.status != 409 or "cursor_ahead" not in str(e.payload):
                raise
            # 서버 DB 가 바뀌었다(새 DB·복원) — 처음부터 다시. 같은 id 파일은 「같음」이라 겹치지 않는다(통합 F)
            print("ℹ️ 상태 커서(%s)가 서버보다 앞 — 처음부터 다시 내보낸다" % since, file=sys.stderr)
            since = "0"
            counts, rows, cursor = export(cli, out, since, a.check, a.overwrite, give_up, a.sync_status)
    except boardhttp.HttpError as e:
        print("서버 거절: %s" % e, file=sys.stderr)
        return 2
    except OSError as e:
        print("서버 불통: %s" % e, file=sys.stderr)
        return 1
    if state and not a.check:
        tmp = state.with_suffix(".tmp")
        bad = {r["id"] for r in rows if r["result"] == "error"}
        fails = {k: (n + 1 if k in bad else n) for k, n in fails.items() if k in bad or n >= GIVE_UP}
        for k in bad - set(fails):
            fails[k] = 1
        tmp.write_text(json.dumps({"cursor": cursor, "fails": fails}, ensure_ascii=False), encoding="utf-8")
        stuck = sorted(k for k, n in fails.items() if n >= GIVE_UP)
        if stuck and not a.quiet:
            print("   ⚠️ %d번 넘게 실패해 커서를 넘긴 편지 %d통 — 손으로 보라: %s" % (GIVE_UP, len(stuck), ", ".join(stuck[:10])))
        os.replace(tmp, state)
    if not a.quiet:
        print("📤 %s — 새로 %d · 같음 %d · 다른 이름으로 있음 %d · 다름 %d · 바꿔 씀 %d · 없음 %d · 오류 %d"
              "  (커서 %s → %s)"
              % (out, counts["new"], counts["same"], counts["in_vault"], counts["different"],
                 counts["overwritten"], counts["missing"], counts["error"], since, cursor))
        if counts["synced"]:
            print("   🔄 status 맞춤 %d건 (볼트 open → 서버가 닫은 상태)" % counts["synced"])
        if counts["would_sync"]:
            print("   🔎 status 맞출 편지 %d건 (--check 라 쓰지 않음)" % counts["would_sync"])
        if counts["transient"]:
            print("   ⏳ 일시 오류 %d건 건너뜀 (다음 틱에 다시 시도)" % counts["transient"])
        for r in rows:
            if r["result"] in ("different", "missing", "error", "transient"):
                print("   %s %s %s" % ({"different": "≠", "missing": "∅", "error": "❌", "transient": "⏳"}[r["result"]],
                                       r.get("file", r.get("id")), r.get("error", "")))
    if a.report:
        pathlib.Path(a.report).write_text(json.dumps({"counts": counts, "cursor": cursor, "rows": rows},
                                                     ensure_ascii=False, indent=1), encoding="utf-8")
    return 1 if (counts["different"] or counts["error"] or counts["missing"]) else 0


if __name__ == "__main__":
    sys.exit(main())
