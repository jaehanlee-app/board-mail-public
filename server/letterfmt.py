"""볼트 편지(마크다운 + frontmatter) 재구성·해석.

형식 기준: reference/sample_letter.md

    ---
    type: handoff
    domain: meta
    from: role:coordinator
    to: role:lead
    cc: [proj:p29]
    for_program: teams
    created: 261104
    updated: 261104
    status: done
    needs_review: false
    impact: high
    program: teams
    role: reply
    id: 261104-101500_role__coordinator_123456
    ---

    # 제목
    본문…

규칙
- `from/to/cc/for_program/impact` 는 편지 열에서, 나머지는 `meta` 에서 온다.
- `to` 는 하나면 스칼라, 여럿이면 `[a, b]`. `cc` 는 늘 목록.
- `created`/`updated` 가 meta 에 없으면 서버 created_at 의 YYMMDD.
- `id` 는 맨 끝(meta 에 이미 있으면 그 자리). 볼트 사본과 서버 글을 잇는 공통 ID다.
- 본문 첫 줄이 `# ` 제목이 아니면 `# <subject>` 를 앞에 붙인다.
"""
import re

ORDER = ["type", "domain", "from", "to", "cc", "for_program", "created", "updated",
         "status", "needs_review", "impact"]
COLUMN_KEYS = {"from", "to", "cc", "for_program", "impact"}


def _scalar(v):
    if v is True:
        return "true"
    if v is False:
        return "false"
    if v is None:
        return ""
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(_scalar(x) for x in v) + "]"
    s = str(v).replace("\n", " ")
    return s


FM_HINT = "_fm"     # meta 안의 왕복 보조 정보 — frontmatter 로는 안 나간다
# 다른 도구의 보조 정보도 frontmatter 로 내보내지 않는다(tools/vaultfmt.py 의 vault_fmt — 세션 H)
INTERNAL_META = {FM_HINT, "vault_fmt"}


def _canonical_list(lst):
    return "[" + ", ".join(lst) + "]"


def frontmatter_fields(letter):
    """(키, 값문자열) 목록을 frontmatter 순서대로."""
    meta = {k: v for k, v in (letter.get("meta") or {}).items() if k not in INTERNAL_META}
    created = letter.get("created_at", "")
    yymmdd = created[2:4] + created[5:7] + created[8:10] if len(created) >= 10 else ""
    cols = {
        "from": letter["from"],
        "to": letter["to"][0] if len(letter["to"]) == 1 else _canonical_list(letter["to"]),
        "cc": _canonical_list(letter["cc"]),
        "for_program": letter.get("for_program", ""),
        "impact": letter.get("impact", ""),
    }
    meta.setdefault("created", yymmdd)
    meta.setdefault("updated", meta["created"])
    fields = []
    seen = set()

    def emit(k):
        if k in seen:
            return
        seen.add(k)
        if k in COLUMN_KEYS:
            v = cols[k]
            if k == "cc" and not letter["cc"]:
                return
            if k in ("for_program", "impact") and not v:
                return
            fields.append((k, v))
        elif k in meta:
            fields.append((k, _scalar(meta[k])))

    for k in ORDER:
        emit(k)
    for k in meta:
        if k != "id":
            emit(k)
    for k in sorted(COLUMN_KEYS):
        emit(k)
    fields.append(("id", letter["id"]))
    return fields


def _has_id_line(fm_text):
    return any(re.match(r"^id\s*:", ln) for ln in fm_text.splitlines())


def to_markdown(letter):
    hint = (letter.get("meta") or {}).get(FM_HINT) or {}
    if not isinstance(hint, dict):
        hint = {}
    if isinstance(hint.get("text"), str):
        fm = hint["text"]
        if fm and not fm.endswith("\n"):
            fm += "\n"
        if not _has_id_line(fm):
            fm += "id: %s\n" % letter["id"]
    else:
        fm = "".join("%s: %s\n" % (k, v) for k, v in frontmatter_fields(letter))
    body = letter.get("body_md") or ""
    if hint:
        sep = hint.get("sep", "\n") if isinstance(hint.get("sep", "\n"), str) else "\n"
    else:
        sep = "\n"
        first = next((ln for ln in body.splitlines() if ln.strip()), "")
        if not first.startswith("# ") and letter.get("subject"):
            body = "# %s\n\n%s" % (letter["subject"], body)
        body = body.lstrip("\n")
    if body and not body.endswith("\n") and hint.get("eof_nl", True):
        body += "\n"
    out = "---\n%s---\n%s%s" % (fm, sep, body)
    if hint.get("crlf"):
        out = out.replace("\n", "\r\n")
    elif isinstance(hint.get("crlf_lines"), list):
        lines = out.split("\n")
        for i in hint["crlf_lines"]:
            if isinstance(i, int) and 0 <= i < len(lines) - 1:
                lines[i] += "\r"
        out = "\n".join(lines)
    if hint.get("bom"):
        out = "\ufeff" + out
    return out


def to_markdown_lf(letter):
    """줄 끝 보조 정보(crlf·crlf_lines·bom)를 빼고 그린 LF 판 — 줄 번호 옮기기용."""
    meta = dict(letter.get("meta") or {})
    hint = dict(meta.get(FM_HINT) or {})
    for k in ("crlf", "crlf_lines", "bom"):
        hint.pop(k, None)
    meta[FM_HINT] = hint
    if not hint:
        meta.pop(FM_HINT)
    return to_markdown(dict(letter, meta=meta))


def remap_lines(old_text, new_text, idx):
    """old_text 의 줄 번호 목록을 new_text 의 같은 줄 번호로 옮긴다(바뀐 줄은 자리 그대로)."""
    import difflib
    a, b = old_text.split("\n"), new_text.split("\n")
    mapping = {}
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal" or (tag == "replace" and i2 - i1 == j2 - j1):
            for k in range(i2 - i1):
                mapping[i1 + k] = j1 + k
    return sorted(mapping[i] for i in idx if i in mapping)


def filename(letter):
    """볼트 사본 파일 이름 제안 — `:` 는 Windows 파일 이름에 못 쓰므로 `__` 로."""
    return letter["id"].replace(":", "__") + ".md"


# --- 반대 방향: 볼트 편지 → POST 본문 (클라이언트·사본 대조용) ---------------

def _parse_value(v):
    v = v.strip()
    if v.startswith("[") and v.endswith("]"):
        return [s.strip().strip("'\"") for s in v[1:-1].split(",") if s.strip()]
    if v == "true":
        return True
    if v == "false":
        return False
    return v


def _addr_list(v):
    if isinstance(v, list):
        items = v
    else:
        items = [s for s in re.split(r"[,\s]+", str(v).strip()) if s]
    out = []
    for s in items:
        s = s.strip().strip("'\"")
        if s and s not in out:
            out.append(s)
    return out


def parse_markdown(text):
    """볼트 편지 → POST /v0/letters 본문(dict). frontmatter 없으면 ValueError.

    표준형으로 되살릴 수 없는 모양(키 순서·`cc: []`·`to: [x]`·주석 줄·빈 줄 수·CRLF·끝 줄바꿈
    없음 등)이면 `meta._fm` 에 원래 모양을 적어 둔다 → export 가 원문과 바이트 단위로 같다."""
    bom = text.startswith("\ufeff")            # 메모장 등이 붙이는 BOM(검토 1)
    if bom:
        text = text[1:]
    crlf = "\r\n" in text
    mixed = crlf and text.count("\r\n") != text.count("\n")
    t = text.replace("\r\n", "\n")
    m = re.match(r"---\n(.*?\n)?---(\n|$)", t, re.S)
    if not m:
        raise ValueError("frontmatter 가 없다")
    fm_text = m.group(1) or ""
    meta = {}
    for line in fm_text.split("\n"):
        if ":" in line and not line.startswith((" ", "\t", "#")):
            k, v = line.split(":", 1)
            k = k.strip()
            if re.match(r"^[A-Za-z_][A-Za-z0-9_\-]*$", k) and k != FM_HINT:
                meta[k] = _parse_value(v)
    rest = t[m.end():]
    body = rest.lstrip("\n")
    sep = rest[: len(rest) - len(body)]
    subject = ""
    for ln in body.splitlines():
        if ln.strip():
            if ln.startswith("# "):
                subject = ln[2:].strip()
            break
    to = _addr_list(meta.pop("to", []))
    cc = [a for a in _addr_list(meta.pop("cc", [])) if a not in to]
    data = {
        "from": _scalar(meta.pop("from", "")),
        "to": to,
        "cc": cc,
        "subject": subject,
        "body_md": body,
        "impact": _scalar(meta.pop("impact", "")),
        "for_program": _scalar(meta.pop("for_program", "")),
    }
    if "id" in meta:
        data["id"] = _scalar(meta.pop("id"))
    data["meta"] = meta

    # 표준형으로 다시 쓴 frontmatter 가 원문과 같은지 본다
    probe = {"id": data.get("id", "\0"), "from": data["from"], "to": to, "cc": cc,
             "impact": data["impact"], "for_program": data["for_program"],
             "created_at": "", "meta": meta}
    canon = "".join("%s: %s\n" % (k, v) for k, v in frontmatter_fields(probe))
    want = fm_text if "id" in data else fm_text + "id: \0\n"
    hint = {}
    if canon != want:
        hint["text"] = fm_text
    if sep != "\n":
        hint["sep"] = sep
    if body and not body.endswith("\n"):
        hint["eof_nl"] = False
    if mixed:
        # 줄 끝이 섞인 파일: CRLF 였던 줄 번호를 내보낼 꼴(id 줄이 끼면 그 뒤로 한 칸 밀림) 기준으로 적는다
        lines = text.split("\n")
        idx = [i for i, ln in enumerate(lines[:-1]) if ln.endswith("\r")]
        if "id" not in data:
            close = 1 + fm_text.count("\n")        # 닫는 `---` 줄 번호 — id 줄이 그 자리에 들어간다
            new_id_crlf = close in idx
            idx = [i + 1 if i >= close else i for i in idx]
            if new_id_crlf:
                idx.append(close)
                idx.sort()
        hint["crlf_lines"] = idx
    elif crlf:
        hint["crlf"] = True
    if bom:
        hint["bom"] = True
    if hint:
        meta[FM_HINT] = hint
    return data
