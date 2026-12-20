"""지휘 계통 라벨 — 편지의 받는 주소마다 「적합 / 부적합 / 허가:<범위>」를 붙인다 (사용자 261220, team-infra 배정).

규칙(받는 주소마다 판정, 근거는 조직 정보 board_meta = 명부 ROSTER 의 팀·팀장):
  같은 팀 → 적합 · 누구든 → 다른 팀 팀장 → 적합 · 누구든 → 다른 팀 팀원 → 부적합
  허가 표(보내는 쪽·받는 쪽·범위)에 있는 쌍 → 허가:<범위>
  예외 적합: 사용자(user)·방송(all)·role:coordinator·조직 정보가 없는 주소(독립 팀원 등)·보낸 이가 user·
             회신(in_reply_to 로 받은 편지의 보낸 이에게)
막지 않는다 — 라벨만 붙는다(거절 회신이 가야 하므로). 라벨은 읽을 때 계산한다(명부가 바뀌면 따라 바뀐다).

허가 표: BOARD_MAIL_CHAIN_PERMITS(기본 ~/Brain/_meta/teams/chain-permits.tsv). 탭으로 나눈 세 칸
`보내는 쪽<TAB>받는 쪽<TAB>범위` — 칸은 주소 또는 `team:<팀>` 또는 `*`. `#` 줄·빈 줄·머리줄(보내는 쪽)은 건너뛴다.
"""
import os
import pathlib

OK, BAD = "적합", "부적합"
PERMITS_DEFAULT = "/Users/user/Brain/_meta/teams/chain-permits.tsv"
_cache = {"path": None, "mtime": None, "rows": []}


def permits():
    p = os.environ.get("BOARD_MAIL_CHAIN_PERMITS", PERMITS_DEFAULT)
    try:
        mt = os.stat(p).st_mtime_ns
    except OSError:
        return []
    if _cache["path"] == p and _cache["mtime"] == mt:
        return _cache["rows"]
    rows = []
    try:
        for ln in pathlib.Path(p).read_text(encoding="utf-8").splitlines():
            if not ln.strip() or ln.lstrip().startswith("#"):
                continue
            c = [x.strip() for x in ln.split("\t")]
            if len(c) < 3 or c[0] == "보내는 쪽":
                continue
            rows.append((c[0], c[1], c[2]))
    except (OSError, UnicodeDecodeError):
        return []
    _cache.update(path=p, mtime=mt, rows=rows)
    return rows


def _info(mp, a):
    """주소의 조직 정보. 꼬리 없는 이름이면 같은 이름의 꼬리 주소가 하나일 때 그것을 쓴다."""
    if a in mp:
        return a, mp[a]
    hits = [k for k in mp if k.split("@", 1)[0] == a]
    if len(hits) == 1:
        return hits[0], mp[hits[0]]
    return a, None


def _match(pat, addr, team):
    return pat == "*" or pat == addr or (pat.startswith("team:") and team and pat[5:] == team)


def label(sender, rcpt, mp, reply_to_sender=None):
    if rcpt in ("all", "user", "role:coordinator") or sender == "user":
        return OK
    if reply_to_sender and reply_to_sender == rcpt:
        return OK
    sa, si = _info(mp, sender)
    ra, ri = _info(mp, rcpt)
    if not si or not ri or not si.get("team") or not ri.get("team"):
        return OK                                   # 조직 정보 없음(독립 팀원·관리자 등) — 판정하지 않는다
    if si["team"] == ri["team"]:
        return OK
    if ri.get("lead") and ri["lead"] == ra:
        return OK
    for f, t, scope in permits():
        if _match(f, sa, si["team"]) and _match(t, ra, ri["team"]):
            return "허가:" + scope
    return BAD


def labels(sender, recipients, mp, reply_to_sender=None):
    return {r: label(sender, r, mp, reply_to_sender) for r in recipients}
