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


def frontmatter_fields(letter):
    """(키, 값문자열) 목록을 frontmatter 순서대로."""
    meta = dict(letter.get("meta") or {})
    created = letter.get("created_at", "")
    yymmdd = created[2:4] + created[5:7] + created[8:10] if len(created) >= 10 else ""
    cols = {
        "from": letter["from"],
        "to": letter["to"][0] if len(letter["to"]) == 1 else "[" + ", ".join(letter["to"]) + "]",
        "cc": "[" + ", ".join(letter["cc"]) + "]",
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
            if k == "cc" and not letter["cc"] and "cc" not in (letter.get("meta") or {}):
                return
            if k in ("for_program", "impact") and not v and k not in (letter.get("meta") or {}):
                return
            fields.append((k, v))
        elif k in meta:
            fields.append((k, _scalar(meta[k])))

    for k in ORDER:
        emit(k)
    for k in meta:
        if k != "id":
            emit(k)
    for k in COLUMN_KEYS:
        emit(k)
    fields.append(("id", letter["id"]))
    return fields


def to_markdown(letter):
    fm = "".join("%s: %s\n" % (k, v) for k, v in frontmatter_fields(letter))
    body = letter.get("body_md") or ""
    first = next((ln for ln in body.splitlines() if ln.strip()), "")
    if not first.startswith("# ") and letter.get("subject"):
        body = "# %s\n\n%s" % (letter["subject"], body)
    body = body.lstrip("\n")
    if body and not body.endswith("\n"):
        body += "\n"
    return "---\n%s---\n\n%s" % (fm, body)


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


def parse_markdown(text):
    """볼트 편지 → POST /v0/letters 본문(dict). frontmatter 없으면 ValueError."""
    m = re.match(r"---\n(.*?)\n---\n?", text, re.S)
    if not m:
        raise ValueError("frontmatter 가 없다")
    meta = {}
    for line in m.group(1).split("\n"):
        if ":" in line and not line.startswith((" ", "\t", "#")):
            k, v = line.split(":", 1)
            meta[k.strip()] = _parse_value(v)
    body = text[m.end():]
    body = body[1:] if body.startswith("\n") else body
    subject = ""
    for ln in body.splitlines():
        if ln.strip():
            if ln.startswith("# "):
                subject = ln[2:].strip()
            break
    to = meta.pop("to", [])
    cc = meta.pop("cc", [])
    data = {
        "from": meta.pop("from", ""),
        "to": to if isinstance(to, list) else [to],
        "cc": cc if isinstance(cc, list) else [cc],
        "subject": subject,
        "body_md": body,
        "impact": meta.pop("impact", ""),
        "for_program": meta.pop("for_program", ""),
    }
    if "id" in meta:
        data["id"] = meta.pop("id")
    data["meta"] = meta
    return data
