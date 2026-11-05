"""볼트 편지 ↔ 게시판 편지 — 바이트 단위 왕복을 위한 공통 규칙 (WP4, 세션 H).

가져오기(`vault_import.py`)와 내보내기(`vault_export.py`)가 함께 쓴다.

원칙
- 구조 필드(from·to·cc·for_program·impact·meta)는 서버에 그대로 들어가 게시판·폰 웹이 쓴다.
- 본문(`body_md`)은 frontmatter 닫는 줄 **바로 뒤의 바이트 전부**를 손대지 않고 올린다
  (빈 줄·끝 줄바꿈 유무까지).
- 서버 형식(`server/letterfmt.py`)으로 다시 그렸을 때 원본 frontmatter 와 **같으면** 표식만 남긴다:
  `meta.vault_fmt = "1"` (원본에 `id:` 줄이 맨 끝에 있었으면 `"1i"`).
- 다르면(키 순서·목록 표기·CRLF·방송 섞임·빈 to 등) 원본 frontmatter 원문을
  `meta.vault_fmt = "1:<hex(zlib(json))>"` 에 담는다. hex 는 마스킹 패턴에 걸리지 않는다.
  파일 이름이 `<id>.md` 가 아니면(한글 파일 이름·하위 폴더) 그 이름도 같이 담는다.
- 내보내기는 `vault_fmt` 를 떼고 위 규칙의 반대로 그린다. `vault_fmt` 가 없는 편지
  (게시판에서 처음 쓴 편지)는 서버 `letterfmt.to_markdown` 그대로(`id:` 줄 포함).
"""
import hashlib
import json
import pathlib
import re
import sys
import zlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import letterfmt, masking  # noqa: E402
from server.store import ID_RE, IMPACTS, _as_list  # noqa: E402

HINT_KEY = "vault_fmt"
META_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_\-]*$")
ADDR_FULL_RE = re.compile(r"^[a-z][a-z0-9_\-]*:[A-Za-z0-9_.@\-]+$")
ADDR_ANY_RE = re.compile(r"^[A-Za-z0-9_.@\-]+$")
FM_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)(?:\r?\n)---[ \t]*(?:\r?\n|\Z)", re.S)


class NotALetter(ValueError):
    pass


# --- 해석 --------------------------------------------------------------------

def split_letter(text):
    """(head, fm_body, body) — head 는 여는 줄부터 닫는 줄(줄바꿈 포함)까지 원문."""
    m = FM_RE.match(text)
    if not m:
        raise NotALetter("frontmatter(--- … ---) 가 없다")
    return text[:m.end()], m.group(1), text[m.end():]


def parse_fm(fm_body):
    """frontmatter → 순서 있는 dict. 값 해석은 server/letterfmt 와 같다."""
    d = {}
    for line in fm_body.replace("\r\n", "\n").split("\n"):
        if ":" in line and not line.startswith((" ", "\t", "#")):
            k, v = line.split(":", 1)
            k = k.strip()
            if k:
                d[k] = letterfmt._parse_value(v)
    return d


def derive_id(rel_path):
    """frontmatter 에 id 가 없을 때 — 파일 이름(확장자 뺀 것)을 id 로. 못 쓰는 글자면 바꾸고 해시를 붙인다.

    폴더 경로는 넣지 않는다: 볼트에서 파일을 `archive/…` 로 옮겨도 id 가 그대로라, 내보내기가 「다른 이름으로
    있음」을 알아보고 다시 가져와도 중복이 된다. 하위 폴더에 이름이 같은 다른 편지가 있으면 가져오기가
    그 실행 안에서만 `unique_id` 로 푼다(vault_import.plan)."""
    stem = pathlib.PurePosixPath(rel_path).name
    if stem.endswith(".md"):
        stem = stem[:-3]
    if ID_RE.match(stem):
        return stem
    safe = re.sub(r"[^A-Za-z0-9_.\-]+", "-", stem).strip("-._")[:150]
    h = hashlib.sha1(stem.encode("utf-8")).hexdigest()[:10]
    return ("%s-%s" % (safe, h)) if safe else ("v-" + h)


def unique_id(rel_path):
    """같은 이름의 다른 편지와 겹칠 때 — 파일 이름 + 경로 해시 8자리."""
    base = derive_id(rel_path)[:180]
    return "%s-%s" % (base, hashlib.sha1(rel_path.encode("utf-8")).hexdigest()[:8])


def mask_head(head):
    """frontmatter 원문을 서버와 같은 범위로 가린다 — 줄마다 값(`:` 뒤)만. 서버는 meta 값만 가리므로
    `token_budget: 20000000` 같은 줄을 키까지 묶어 가리면(kv 패턴) 서버보다 더 가려 왕복이 깨진다."""
    out, n = [], 0
    for line in head.splitlines(True):
        body = line.rstrip("\r\n")
        end = line[len(body):]
        if ":" in body and not body.startswith((" ", "\t", "#", "---")):
            k, v = body.split(":", 1)
            mv, c = masking.mask_text(v)
            out.append(k + ":" + mv + end)
        else:
            mv, c = masking.mask_text(body)
            out.append(mv + end)
        n += c
    return "".join(out), n


def _as_str(v):
    if isinstance(v, list):
        return ", ".join(v)
    if v is True:
        return "true"
    if v is False:
        return "false"
    return "" if v is None else str(v)


def build_post(text, rel_path, from_prefix="role", orphan_to="user", force_id=None, known=()):
    """볼트 편지 원문 → (POST 본문, 보고 dict). 보고: notes(정규화한 것), masked."""
    head, fm_body, body = split_letter(text)
    fm = parse_fm(fm_body)
    notes = []

    # id
    raw_id = fm.get("id")
    had_id = "id" in fm
    if force_id:
        lid = force_id
    elif isinstance(raw_id, str) and ID_RE.match(raw_id):
        lid = raw_id
    else:
        if had_id:
            notes.append("id 형식 불가 → 파일 이름에서 만듦")
        lid = derive_id(rel_path)

    # from
    frm = _as_str(fm.get("from", "")).strip().strip("'\"")
    if frm != "user" and not ADDR_FULL_RE.match(frm):
        same = [k for k in known if k.split(":", 1)[-1] == frm and ":" in k]
        if frm and ADDR_ANY_RE.match(frm) and len(same) == 1:
            # 서버가 아는 게시판 중 이름이 같은 것이 하나뿐이면 그 주소(board-web → proj:board-web) —
            # 무조건 role: 를 붙이면 엉뚱한 게시판이 생기고 토큰 발급을 유도했다(통합 F 2라운드)
            notes.append("from 접두어 없음 → %s (서버 게시판)" % same[0])
            frm = same[0]
        elif frm and ADDR_ANY_RE.match(frm):
            notes.append("from 접두어 없음 → %s:%s" % (from_prefix, frm))
            frm = "%s:%s" % (from_prefix, frm)
        else:
            notes.append("from 없음/불가(%r) → user" % frm)
            frm = "user"

    # to / cc
    to = _as_list(fm.get("to") if not isinstance(fm.get("to"), bool) else None, "to")
    cc = _as_list(fm.get("cc") if not isinstance(fm.get("cc"), bool) else None, "cc")
    bad = [a for a in to + cc if a != "all" and not ADDR_ANY_RE.match(a) and not ADDR_FULL_RE.match(a)]
    if bad:
        notes.append("주소 형식 불가 제외: %s" % ", ".join(bad))
        to = [a for a in to if a not in bad]
        cc = [a for a in cc if a not in bad]
    if "all" in to and len(to) > 1:
        notes.append("방송 all 과 다른 수신자 섞임 → 나머지는 cc")
        cc = [a for a in to if a != "all"] + cc
        to = ["all"]
    cc = [a for a in cc if a != "all"]
    for_program = _as_str(fm.get("for_program", "")).strip()
    if not to:
        if for_program and ADDR_ANY_RE.match(for_program):
            to = [for_program]
            notes.append("to 비었음 → for_program(%s) 앞" % for_program)
        else:
            to = [orphan_to]
            notes.append("to 비었음 → %s 앞" % orphan_to)
    cc = [a for a in dict.fromkeys(cc) if a not in to]

    impact = _as_str(fm.get("impact", "")).strip()
    if impact and impact not in IMPACTS:
        notes.append("impact 값 %r → 빈 값(원문은 vault_fmt 에)" % impact)
        impact = ""

    meta = {}
    for k, v in fm.items():
        if k in ("from", "to", "cc", "for_program", "impact", "id", HINT_KEY):
            continue
        if not META_KEY_RE.match(k):
            notes.append("meta 키 불가 %r (원문은 vault_fmt 에)" % k)
            continue
        meta[k] = v

    subject = ""
    for ln in body.replace("\r\n", "\n").splitlines():
        if ln.strip():
            if ln.startswith("# "):
                subject = ln[2:].strip()
            break

    post = {"id": lid, "from": frm, "to": to, "cc": cc, "subject": subject,
            "body_md": body, "impact": impact, "for_program": for_program, "meta": meta}

    # 서버가 저장할 모습(마스킹 뒤)으로 다시 그려 보고 표식을 정한다
    masked = 0
    for key in ("subject", "body_md"):
        masked += masking.mask_text(post[key])[1]
    _, n = masking.mask_value(meta)
    masked += n
    head_masked, n = mask_head(head)
    masked_head = n

    stored = dict(post)
    hint = None
    for flag in ("", "i"):
        if flag == "i" and not had_id:
            continue
        if render_head(stored, flag) == head:
            hint = "1" + flag
            break
    want_file = lid + ".md"
    payload = {}
    if hint is None:
        payload["h"] = head_masked
        if masked_head:
            notes.append("frontmatter 비밀 마스킹 %d" % masked_head)
    if rel_path != want_file:
        payload["f"] = rel_path
    if payload:
        if hint:
            payload["c"] = hint          # 다시 그려도 같다 — 이름만 다르다
        meta = dict(meta)
        post["meta"] = meta
        meta[HINT_KEY] = encode_payload(payload)
    else:
        post["meta"] = dict(meta, **{HINT_KEY: hint})
    return post, {"notes": notes, "masked": masked + masked_head, "had_id": had_id,
                  "canonical": hint is not None}


# --- 그리기 ------------------------------------------------------------------

def encode_payload(p):
    raw = json.dumps(p, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return "1:" + zlib.compress(raw, 9).hex()


def decode_hint(h):
    """→ (flag, payload). flag: "" | "i"."""
    if h in ("1", "1i"):
        return h[1:], {}
    if isinstance(h, str) and h.startswith("1:"):
        p = json.loads(zlib.decompress(bytes.fromhex(h[2:])).decode("utf-8"))
        return p.get("c", "1")[1:], p
    raise ValueError("vault_fmt 표식을 모른다: %r" % (h,))


def render_head(letter, flag=""):
    """서버 형식 frontmatter(여는·닫는 줄 포함). flag 'i' 면 맨 끝 id 줄을 남긴다."""
    lt = {"id": letter["id"], "from": letter["from"], "to": list(letter["to"]),
          "cc": list(letter.get("cc") or []), "for_program": letter.get("for_program", ""),
          "impact": letter.get("impact", ""), "created_at": letter.get("created_at", ""),
          "meta": {k: v for k, v in (letter.get("meta") or {}).items() if k != HINT_KEY}}
    if "created" not in lt["meta"] or "updated" not in lt["meta"]:
        return None                      # 서버 created_at 에 기대는 꼴 — 원문으로 보존
    fields = letterfmt.frontmatter_fields(lt)
    if flag != "i":
        fields = fields[:-1]
    return "---\n" + "".join("%s: %s\n" % kv for kv in fields) + "---\n"


def render_letter(letter):
    """게시판 편지 객체(JSON) → (상대 파일 경로, 마크다운 문자열)."""
    meta = letter.get("meta") or {}
    hint = meta.get(HINT_KEY)
    if hint is None:
        # 게시판에서 처음 쓴 편지(폰 웹 등)는 meta 가 비기 쉽다. status 가 없으면 볼트 inbox.py 가
        # 열린 편지로 세지 않아(status == open 만 본다) 볼트로만 받는 직원에게 안 보인다 → 기본값을 채운다.
        m = dict(meta)
        m.setdefault("type", "handoff")
        m.setdefault("status", "open")
        clean = dict(letter, meta=m)
        return letterfmt.filename(clean), letterfmt.to_markdown(clean)
    flag, payload = decode_hint(hint)
    head = payload.get("h") or render_head(letter, flag)
    if head is None:
        raise ValueError("%s: frontmatter 를 다시 그릴 수 없다" % letter["id"])
    rel = payload.get("f") or (letter["id"] + ".md")
    return rel, head + (letter.get("body_md") or "")


def recipients(post, known_boards=()):
    """이 편지를 받을 게시판 → 갈래 (서버 store.why_mine 과 같은 규칙, 계획 표시용)."""
    out = {}
    if post["to"] == ["all"]:
        for b in known_boards:
            if b != post["from"]:
                out.setdefault(b, []).append("all")
        out.setdefault("(방송 all)", []).append("all")
        return out
    for kind in ("to", "cc"):
        for a in post[kind]:
            if ":" in a or a == "user":
                out.setdefault(a, []).append(kind)
            else:
                hits = [b for b in known_boards if b.split(":", 1)[-1] == a]
                for b in hits or ["*:" + a]:
                    out.setdefault(b, []).append(kind)
    return out
