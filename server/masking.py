"""비밀 마스킹 — 올리기 시점에 키·토큰 패턴을 가리고 가린 개수를 센다.

정책(SPEC WP5): 비밀 값이 글에 남지 않게 한다. 오탐(가리지 않아도 될 것을 가림)은
허용하고 미탐을 줄이는 쪽으로 패턴을 잡는다. 가린 자리는 `[MASKED]` 로 바뀐다.
"""
import re

MASK = "[MASKED]"

# (이름, 정규식, 바꿀 그룹) — 그룹이 None 이면 일치 전체를 가린다.
# 그룹 번호가 있으면 그 그룹만 가리고 앞뒤(키 이름 등)는 남긴다.
_PATTERNS = [
    # PEM 개인 키 블록 전체
    ("pem", re.compile(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
        re.S), None),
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
    ("url-cred", re.compile(r"(\b[a-z][a-z0-9+\-.]*://[^\s:/@]+:)([^\s@/]+)(@)"), 2),
    # key = value 꼴 (api_key, token, secret, password, passwd, pwd)
    ("kv", re.compile(
        r"""(?ix)
        (\b[\w.\-]*(?:api[_\-]?key|access[_\-]?key|secret|token|passw(?:or)?d|pwd)[\w.\-]*
         ["']?\s*[:=]\s*["']?)
        ([^\s"'`,;]{8,})"""), 2),
]


def mask_text(text):
    """문자열에서 비밀을 가린다. (가린 문자열, 가린 개수)를 돌려준다."""
    if not text:
        return text, 0
    total = 0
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
