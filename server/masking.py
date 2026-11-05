"""비밀 마스킹 — 올리기 시점에 키·토큰 패턴을 가리고 가린 개수를 센다.

정책(SPEC WP5): 비밀 값이 글에 남지 않게 한다. 오탐(가리지 않아도 될 것을 가림)은
허용하고 미탐을 줄이는 쪽으로 패턴을 잡는다. 가린 자리는 `[MASKED]` 로 바뀐다.
"""
import re

MASK = "[MASKED]"

# (이름, 정규식, 바꿀 그룹) — 그룹이 None 이면 일치 전체를 가린다.
# 그룹 번호가 있으면 그 그룹만 가리고 앞뒤(키 이름 등)는 남긴다.
_PATTERNS = [
    # 이 서버가 발급하는 게시판 토큰
    ("board-token", re.compile(r"\bbmt_[A-Za-z0-9_\-]{16,}"), None),
    # Anthropic / OpenAI 류
    ("sk", re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_\-]{16,}"), None),
    # GitHub
    ("github", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"), None),
    # AWS 액세스 키
    ("aws", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), None),
    # Slack
    ("slack", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"), None),
    # Google API 키
    ("google", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}"), None),
    # 텔레그램 봇 토큰 (숫자:문자열)
    ("telegram", re.compile(r"\b\d{8,10}:[A-Za-z0-9_\-]{35}\b"), None),
    # JWT
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"), None),
    # Authorization: Bearer xxx
    ("bearer", re.compile(r"(\bBearer\s+)([A-Za-z0-9_\-\.=+/]{12,})"), 2),
    # URL 안의 사용자:비밀번호@
    # 앞부분 길이를 묶어 둔다 — 안 묶으면 긴 `a.a.a…` 에서 시작점마다 끝까지 다시 훑어 제곱 시간(검토 1)
    ("url-cred", re.compile(r"(\b[a-z][a-z0-9+\-.]{0,20}://[^\s:/@]{1,256}:)([^\s@/]{1,256})(@)"), 2),
    # key = value 꼴 (api_key, token, secret, password, passwd, pwd)
    # 키 이름 앞쪽(`my_`)은 가릴 필요가 없어 보지 않는다 — 낱말 경계마다 앞으로 훑던 옛 꼴은
    # 1MB 본문에서 몇 시간 걸렸다(검토 1: 32KB 에 27초). 열쇠말에서 시작해 뒤만 묶어서 본다.
    ("kv", re.compile(
        r"""(?ix)
        ((?:api[_\-]?key|access[_\-]?key|secret|token|passw(?:or)?d|pwd)[\w.\-]{0,40}
         ["']?[ \t]{0,8}[:=][ \t]{0,8}["']?)
        ([^\s"'`,;]{8,})"""), 2),
]


_PEM_BEGIN = re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----")
_PEM_END = re.compile(r"-----END [A-Z0-9 ]{0,40}PRIVATE KEY-----")


def _mask_pem(text):
    """PEM 개인 키 블록 전체를 가린다. BEGIN·END 위치를 한 번씩만 훑어 짝짓는다(선형 시간 —
    정규식 `.*?` 는 END 없는 BEGIN 이 많으면 제곱 시간이었다)."""
    if "PRIVATE KEY-----" not in text:
        return text, 0
    import bisect
    ends = [(m.start(), m.end()) for m in _PEM_END.finditer(text)]
    if not ends:
        return text, 0
    starts = [e[0] for e in ends]
    out, pos, n = [], 0, 0
    for m in _PEM_BEGIN.finditer(text):
        if m.start() < pos:
            continue
        i = bisect.bisect_left(starts, m.end())
        if i == len(ends):
            break
        out.append(text[pos:m.start()])
        out.append(MASK)
        pos = ends[i][1]
        n += 1
    out.append(text[pos:])
    return "".join(out), n


def mask_text(text):
    """문자열에서 비밀을 가린다. (가린 문자열, 가린 개수)를 돌려준다."""
    if not text:
        return text, 0
    text, total = _mask_pem(text)
    for _name, rx, grp in _PATTERNS:
        def repl(m, grp=grp):
            nonlocal total
            if grp is None:
                if m.group(0) == MASK:
                    return m.group(0)
                total += 1
                return MASK
            val = m.group(grp)
            if val == MASK or MASK in val:
                return m.group(0)
            total += 1
            s, e = m.span(grp)
            base = m.start(0)
            whole = m.group(0)
            return whole[: s - base] + MASK + whole[e - base:]
        text = rx.sub(repl, text)
    return text, total


def mask_value(value):
    """JSON 값(문자열·목록·사전)을 재귀로 가린다. (값, 개수)."""
    if isinstance(value, str):
        return mask_text(value)
    if isinstance(value, list):
        out, n = [], 0
        for v in value:
            mv, c = mask_value(v)
            out.append(mv)
            n += c
        return out, n
    if isinstance(value, dict):
        out, n = {}, 0
        for k, v in value.items():
            mv, c = mask_value(v)
            out[k] = mv
            n += c
        return out, n
    return value, 0
