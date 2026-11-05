"""SQLite 저장소 — 스키마·토큰·편지·수신확인.

토큰은 sha256 해시만 저장한다(원문은 발급 때 한 번만 보인다).
커서는 편지의 단조 증가 정수 `seq` 를 문자열로 쓴 것이다.
"""
import datetime
import hashlib
import json
import os
import pathlib
import random
import re
import secrets
import sqlite3
import threading

from server import masking

KST = datetime.timezone(datetime.timedelta(hours=9), "Asia/Seoul")  # 한국은 서머타임 없음

DEFAULT_DB = pathlib.Path(__file__).resolve().parent / "data" / "board-mail.sqlite3"

ADDR_RE = re.compile(r"^[a-z][a-z0-9_\-]*:[A-Za-z0-9_.@\-]+$")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@\-]{0,199}$")
BROADCAST = "all"
USER = "user"          # 폰으로 참여하는 사용자 — 관리자 토큰만 이 이름을 쓴다
IMPACTS = ("low", "medium", "high")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tokens (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash TEXT NOT NULL UNIQUE,
    address    TEXT,                -- NULL 이면 관리자 토큰
    is_admin   INTEGER NOT NULL DEFAULT 0,
    label      TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    revoked_at TEXT
);
CREATE TABLE IF NOT EXISTS letters (
    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
    id           TEXT NOT NULL UNIQUE,
    from_addr    TEXT NOT NULL,
    subject      TEXT NOT NULL DEFAULT '',
    body_md      TEXT NOT NULL DEFAULT '',
    impact       TEXT NOT NULL DEFAULT '',
    for_program  TEXT NOT NULL DEFAULT '',
    meta_json    TEXT NOT NULL DEFAULT '{}',  -- 그 밖의 frontmatter (순서 보존)
    masked_count INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL,
    created_ms   INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS recipients (
    letter_seq INTEGER NOT NULL REFERENCES letters(seq) ON DELETE CASCADE,
    address    TEXT NOT NULL,
    kind       TEXT NOT NULL CHECK (kind IN ('to', 'cc')),
    pos        INTEGER NOT NULL,
    PRIMARY KEY (letter_seq, kind, address)
);
CREATE INDEX IF NOT EXISTS recipients_addr ON recipients(address, letter_seq);
CREATE TABLE IF NOT EXISTS acks (
    letter_seq INTEGER NOT NULL REFERENCES letters(seq) ON DELETE CASCADE,
    address    TEXT NOT NULL,
    acked_at   TEXT NOT NULL,
    acked_ms   INTEGER NOT NULL,
    PRIMARY KEY (letter_seq, address)
);
"""


class StoreError(Exception):
    """API 오류로 그대로 내보낼 수 있는 예외."""

    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def now():
    return datetime.datetime.now(KST)


def iso(dt):
    return dt.isoformat(timespec="milliseconds")


def epoch_ms(dt):
    return int(dt.timestamp() * 1000)


def hash_token(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def addr_stem(addr):
    return addr.split(":", 1)[-1]


def match_stem(board):
    """접두어 없는 이름 매칭용 stem. 특수 주소 `user`(폰)는 stem 매칭에서 뺀다 —
    안 그러면 `to: ["user"]` 편지가 `role:user`·`proj:user` 게시판에도 뜬다(통합 F 검토)."""
    stem = addr_stem(board)
    return board if stem == USER else stem


def addr_to_url(addr):
    return addr.replace(":", "__")


def addr_from_url(s):
    return s.replace("__", ":", 1) if ":" not in s else s


def id_part(addr):
    """편지 id 안에 쓸 발신자 표기 — `role:coordinator` → `role__coordinator`."""
    return re.sub(r"[^A-Za-z0-9_.\-]", "-", addr.replace(":", "__"))


def make_letter_id(from_addr, dt=None):
    dt = dt or now()
    return "%s_%s_%06d" % (dt.strftime("%y%m%d-%H%M%S"), id_part(from_addr),
                           random.SystemRandom().randrange(1000000))


def _as_list(v, field):
    if v is None:
        return []
    if isinstance(v, str):
        v = [s for s in re.split(r"[,\s]+", v.strip().strip("[]")) if s]
    if not isinstance(v, list) or not all(isinstance(s, str) for s in v):
        raise StoreError(400, "bad_request", "%s 는 문자열 목록이어야 한다" % field)
    out = []
    for s in v:
        s = s.strip().strip("'\"")
        if s and s not in out:
            out.append(s)
    return out


def _check_addr(a, field, allow_all=False, allow_stem=True):
    if allow_all and a == BROADCAST:
        return
    if ADDR_RE.match(a):
        return
    # 현행 볼트 편지는 `to: team-infra` 처럼 접두어 없이 쓰기도 한다(inbox.py 와 같은 규칙)
    if allow_stem and re.match(r"^[A-Za-z0-9_.@\-]+$", a):
        return
    raise StoreError(400, "bad_address", "%s 주소 형식이 잘못됐다: %r" % (field, a))


class Store:
    def __init__(self, path=None):
        self.path = str(path or os.environ.get("BOARD_MAIL_DB") or DEFAULT_DB)
        if self.path != ":memory:":
            pathlib.Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._write_lock = threading.Lock()
        # 부하 시험 cold: Python sqlite3 는 행마다 GIL 을 놓고 다시 잡는다. 읽기 스레드 16개 이상이
        # 한꺼번에 돌면 GIL 쟁탈로 쪽 하나에 서버 CPU 5ms → 93ms. 동시 읽기를 몇 개로 묶으면 나머지는 잠들어 기다린다.
        self._read_gate = threading.BoundedSemaphore(int(os.environ.get("BOARD_MAIL_READERS", "1")))
        self.notifier = Notifier()                # 긴 폴링(wait) 깨우기 — 메모리만
        self.listeners = []                       # 새 편지 훅 fn(letter_summary) — 푸시 등
        self._memory_conn = None
        if self.path == ":memory:":
            self._memory_conn = self._open()
        self.init()

    # --- 연결 ---------------------------------------------------------------
    def _open(self):
        conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False,
                               isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 30000")
        if self.path != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = FULL")   # 정전에도 확정(2xx)분 보존
        return conn

    @property
    def conn(self):
        if self._memory_conn is not None:
            return self._memory_conn
        c = getattr(self._local, "conn", None)
        if c is None:
            c = self._local.conn = self._open()
        return c

    def release(self):
        """이 스레드의 연결을 닫는다(요청 스레드가 끝날 때 부른다)."""
        if self._memory_conn is not None:
            return
        c = getattr(self._local, "conn", None)
        if c is not None:
            c.close()
            self._local.conn = None

    def close(self):
        c = getattr(self._local, "conn", None)
        if c is not None:
            c.close()
            self._local.conn = None
        if self._memory_conn is not None:
            self._memory_conn.close()
            self._memory_conn = None

    def init(self):
        with self._write_lock:
            self.conn.executescript(SCHEMA)
            self.conn.execute(
                "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', '1')")
        self.notifier.start_seq = self.max_seq()

    def _tx(self):
        return _Tx(self)

    # --- 토큰 ---------------------------------------------------------------
    def issue_token(self, address=None, admin=False, label=""):
        """새 토큰을 만든다. 원문 토큰은 이 반환값에서만 볼 수 있다."""
        if admin:
            address = None
        else:
            if not address:
                raise StoreError(400, "bad_request", "게시판 주소가 필요하다")
            _check_addr(address, "address", allow_stem=False)
        token = "bmt_" + secrets.token_urlsafe(32)
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO tokens(token_hash, address, is_admin, label, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (hash_token(token), address, 1 if admin else 0, label, iso(now())))
            tid = cur.lastrowid
        return {"id": tid, "token": token, "address": address, "admin": bool(admin),
                "label": label}

    def import_token(self, token, address=None, admin=False, label="imported"):
        """밖에서 정한 토큰(시험 하네스의 tokens.json 등)을 등록한다. 이미 있으면 그대로."""
        if not admin:
            _check_addr(address or "", "address", allow_stem=False)
        if not isinstance(token, str) or len(token) < 8:
            raise StoreError(400, "bad_request", "토큰이 너무 짧다")
        with self._tx() as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO tokens(token_hash, address, is_admin, label, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (hash_token(token), None if admin else address, 1 if admin else 0, label,
                 iso(now())))
            return cur.rowcount > 0

    def import_tokens_file(self, path):
        """{"admin": "<토큰>" | [..], "boards": {"<주소>": "<토큰>" | [..]}} 형식."""
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        n = 0
        admins = data.get("admin") or []
        for t in [admins] if isinstance(admins, str) else admins:
            n += self.import_token(t, admin=True)
        for addr, toks in (data.get("boards") or {}).items():
            for t in [toks] if isinstance(toks, str) else toks:
                n += self.import_token(t, address=addr)
        return n

    def list_tokens(self):
        rows = self.conn.execute(
            "SELECT id, address, is_admin, label, created_at, revoked_at FROM tokens"
            " ORDER BY id").fetchall()
        return [{"id": r["id"], "address": r["address"], "admin": bool(r["is_admin"]),
                 "label": r["label"], "created_at": r["created_at"],
                 "revoked_at": r["revoked_at"]} for r in rows]

    def revoke_token(self, token_id):
        with self._tx() as c:
            cur = c.execute("UPDATE tokens SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                            (iso(now()), token_id))
            return cur.rowcount > 0

    def auth(self, token):
        """토큰 → {'admin': bool, 'address': str|None} 또는 None."""
        if not token:
            return None
        r = self.conn.execute(
            "SELECT address, is_admin FROM tokens WHERE token_hash = ? AND revoked_at IS NULL",
            (hash_token(token),)).fetchone()
        if r is None:
            return None
        return {"admin": bool(r["is_admin"]), "address": r["address"]}

    # --- 편지 올리기 ---------------------------------------------------------
    def post_letter(self, data, principal):
        """편지를 저장한다. (편지 요약 dict, 새로 만들었는가) 를 돌려준다."""
        if not isinstance(data, dict):
            raise StoreError(400, "bad_request", "본문은 JSON 객체여야 한다")
        from_addr = data.get("from") or (principal.get("address") if principal else None)
        if not isinstance(from_addr, str) or not from_addr:
            raise StoreError(400, "bad_request", "from 이 필요하다")
        if not (principal["admin"] and from_addr == USER):
            _check_addr(from_addr, "from", allow_stem=False)
        if not principal["admin"] and principal["address"] != from_addr:
            raise StoreError(403, "forbidden", "이 토큰은 %s 이름으로만 보낼 수 있다"
                             % principal["address"])
        to = _as_list(data.get("to"), "to")
        cc = _as_list(data.get("cc"), "cc")
        if not to:
            raise StoreError(400, "bad_request", "to 가 비었다")
        for a in to:
            _check_addr(a, "to", allow_all=True)
        for a in cc:
            _check_addr(a, "cc", allow_all=False)
        if BROADCAST in to and len(to) > 1:
            raise StoreError(400, "bad_request", "to: all(방송)은 다른 수신자와 섞지 않는다")
        cc = [a for a in cc if a not in to]

        subject = data.get("subject") or ""
        body = data.get("body_md") or ""
        impact = data.get("impact") or ""
        for_program = data.get("for_program") or ""
        meta = data.get("meta") or {}
        for name, v in (("subject", subject), ("body_md", body), ("impact", impact),
                        ("for_program", for_program)):
            if not isinstance(v, str):
                raise StoreError(400, "bad_request", "%s 는 문자열이어야 한다" % name)
        if impact and impact not in IMPACTS:
            raise StoreError(400, "bad_request", "impact 는 %s 중 하나" % "/".join(IMPACTS))
        if not isinstance(meta, dict):
            raise StoreError(400, "bad_request", "meta 는 객체여야 한다")
        for k in meta:
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_\-]*$", k):
                raise StoreError(400, "bad_request", "meta 키 형식이 잘못됐다: %r" % k)

        lid = data.get("id")
        if lid is not None:
            if not isinstance(lid, str) or not ID_RE.match(lid):
                raise StoreError(400, "bad_id", "id 형식이 잘못됐다(영숫자·_.:@- , 200자 이하)")
            existing = self._summary_by_id(lid)
            if existing is not None:
                if existing["from"] != from_addr:
                    raise StoreError(409, "id_conflict", "같은 id 가 다른 발신자로 이미 있다")
                return existing, False

        subject, n1 = masking.mask_text(subject)
        body, n2 = masking.mask_text(body)
        meta, n3 = masking.mask_value(meta)
        masked = n1 + n2 + n3

        dt = now()
        with self._tx() as c:
            for _ in range(5):
                use_id = lid or make_letter_id(from_addr, dt)
                cur = c.execute(
                    "INSERT OR IGNORE INTO letters(id, from_addr, subject, body_md, impact,"
                    " for_program, meta_json, masked_count, created_at, created_ms)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (use_id, from_addr, subject, body, impact, for_program,
                     json.dumps(meta, ensure_ascii=False), masked, iso(dt), epoch_ms(dt)))
                if cur.rowcount:
                    break
                if lid:      # 동시에 같은 id 가 들어왔다 — 먼저 들어온 쪽이 정본
                    break
            else:
                raise StoreError(500, "id_exhausted", "id 생성 실패")
            if not cur.rowcount:
                seq = None
            else:
                seq = cur.lastrowid
                for kind, lst in (("to", to), ("cc", cc)):
                    for pos, a in enumerate(lst):
                        c.execute("INSERT INTO recipients(letter_seq, address, kind, pos)"
                                  " VALUES (?,?,?,?)", (seq, a, kind, pos))
        if seq is not None:
            self.notifier.publish(seq, from_addr, to, cc)   # 커밋 뒤 — 깬 쪽이 바로 읽는다
        if seq is None:
            existing = self._summary_by_id(lid)
            if existing["from"] != from_addr:
                raise StoreError(409, "id_conflict", "같은 id 가 다른 발신자로 이미 있다")
            return existing, False
        summary = {"id": use_id, "created_at": iso(dt), "masked_count": masked,
                   "from": from_addr, "seq": seq}
        if self.listeners:
            info = dict(summary, to=to, cc=cc, subject=subject, impact=impact,
                        for_program=for_program)
            for fn in list(self.listeners):
                try:
                    fn(info)
                except Exception:      # 훅 실패가 편지 저장을 막지 않는다
                    pass
        return summary, True

    def _summary_by_id(self, lid):
        r = self.conn.execute(
            "SELECT seq, id, from_addr, created_at, masked_count FROM letters WHERE id = ?",
            (lid,)).fetchone()
        if r is None:
            return None
        return {"id": r["id"], "created_at": r["created_at"],
                "masked_count": r["masked_count"], "from": r["from_addr"], "seq": r["seq"]}

    # --- 읽기 ---------------------------------------------------------------
    def _recipients(self, seqs):
        out = {s: {"to": [], "cc": []} for s in seqs}
        if not seqs:
            return out
        q = ",".join("?" * len(seqs))
        for r in self.conn.execute(
                "SELECT letter_seq, address, kind FROM recipients WHERE letter_seq IN (%s)"
                " ORDER BY letter_seq, kind, pos" % q, list(seqs)):
            out[r["letter_seq"]][r["kind"]].append(r["address"])
        return out

    def _acks(self, seqs):
        out = {s: [] for s in seqs}
        if not seqs:
            return out
        q = ",".join("?" * len(seqs))
        for r in self.conn.execute(
                "SELECT letter_seq, address, acked_at FROM acks WHERE letter_seq IN (%s)"
                " ORDER BY acked_ms, address" % q, list(seqs)):
            out[r["letter_seq"]].append({"board": r["address"], "acked_at": r["acked_at"]})
        return out

    def _rows_to_letters(self, rows, board=None, reader=None):
        seqs = [r["seq"] for r in rows]
        rc = self._recipients(seqs)
        ak = self._acks(seqs)
        out = []
        for r in rows:
            d = {
                "id": r["id"],
                "seq": r["seq"],
                "cursor": str(r["seq"]),
                "from": r["from_addr"],
                "to": rc[r["seq"]]["to"],
                "cc": rc[r["seq"]]["cc"],
                "subject": r["subject"],
                "body_md": r["body_md"],
                "impact": r["impact"],
                "for_program": r["for_program"],
                "meta": json.loads(r["meta_json"] or "{}"),
                "masked_count": r["masked_count"],
                "created_at": r["created_at"],
                "acks": ak[r["seq"]],
            }
            if board is not None:
                d["why"] = why_mine(d, board)
                mine_ack = [a for a in d["acks"] if a["board"] == (reader or board)]
                d["acked_at"] = mine_ack[0]["acked_at"] if mine_ack else None
            out.append(d)
        return out

    def get_letter(self, *a, **kw):
        with self._read_gate:
            return self._get_letter(*a, **kw)

    def _get_letter(self, lid):
        r = self.conn.execute("SELECT * FROM letters WHERE id = ?", (lid,)).fetchone()
        if r is None:
            return None
        return self._rows_to_letters([r])[0]

    def board_letters(self, *a, **kw):
        with self._read_gate:
            return self._board_letters(*a, **kw)

    def _board_letters(self, board, since=0, unread=False, limit=100, reader=None):
        """board 앞 편지(to·cc·방송 all). 자기가 보낸 방송·cc 는 뺀다(inbox.py 규칙).

        reader: 읽음 판정을 누구 ack 로 할지(기본 board 자신). 폰(관리자)은 `user`."""
        reader = reader or board
        sql, args = self._board_sql(board, since, unread, reader)
        sql += " ORDER BY c.seq LIMIT ?"
        args.append(limit)
        seqs = [r[0] for r in self.conn.execute(sql, args)]
        if not seqs:
            return []
        rows = self.conn.execute("SELECT * FROM letters WHERE seq IN (%s) ORDER BY seq"
                                 % ",".join("?" * len(seqs)), seqs).fetchall()
        return self._rows_to_letters(rows, board=board, reader=reader)

    def board_unread_count(self, board, reader=None):
        """게시판 앞 안 읽은 편지 수(reader 의 ack 기준) — 폰 게시판 목록을 요청 하나로(통합 F 검토)."""
        with self._read_gate:
            sql, args = self._board_sql(board, 0, True, reader or board)
            return self.conn.execute("SELECT COUNT(*) FROM (%s)" % sql, args).fetchone()[0]

    def _board_sql(self, board, since, unread, reader):
        stem = match_stem(board)
        # 부하 시험(tests/load cold): 옛 판은 letters 를 seq 순으로 **전부** 훑으며 편지마다 recipients 를
        # 찾아봤다 — 편지 10만 통이면 since=0 한 쪽에 수백 ms. 이제 recipients(address, letter_seq)
        # 색인에서 내 앞 seq 만 뽑아 쪽 크기만큼 자른 뒤 그 편지만 읽는다.
        sql = """
        SELECT c.seq FROM (
            SELECT r.letter_seq AS seq FROM recipients r
             WHERE r.address IN (?, ?) AND r.letter_seq > ?
            UNION
            SELECT r.letter_seq FROM recipients r JOIN letters x ON x.seq = r.letter_seq
             WHERE r.address = 'all' AND r.kind = 'to' AND r.letter_seq > ? AND x.from_addr != ?
        ) c
        """
        args = [board, stem, since, since, board]
        if unread:
            sql += " WHERE NOT EXISTS (SELECT 1 FROM acks a WHERE a.letter_seq = c.seq" \
                   " AND a.address = ?)"
            args.append(reader)
        return sql, args

    def all_letters(self, *a, **kw):
        with self._read_gate:
            return self._all_letters(*a, **kw)

    def _all_letters(self, since=0, limit=100):
        rows = self.conn.execute("SELECT * FROM letters WHERE seq > ? ORDER BY seq LIMIT ?",
                                 (since, limit)).fetchall()
        return self._rows_to_letters(rows)

    def max_seq(self):
        r = self.conn.execute("SELECT COALESCE(MAX(seq), 0) AS m FROM letters").fetchone()
        return r["m"]

    def boards(self):
        """알려진 게시판 주소: 토큰이 있거나 편지를 받았거나 보낸 주소."""
        rows = self.conn.execute("""
            SELECT address FROM tokens WHERE address IS NOT NULL AND revoked_at IS NULL
            UNION SELECT address FROM recipients WHERE address != 'all'
            UNION SELECT from_addr FROM letters
            ORDER BY 1""").fetchall()
        return [r[0] for r in rows]

    def counts(self):
        c = self.conn
        return {
            "letters": c.execute("SELECT COUNT(*) FROM letters").fetchone()[0],
            "acks": c.execute("SELECT COUNT(*) FROM acks").fetchone()[0],
            "tokens": c.execute("SELECT COUNT(*) FROM tokens WHERE revoked_at IS NULL")
                       .fetchone()[0],
        }

    # --- 수신 확인 -----------------------------------------------------------
    def ack(self, lid, board):
        """(acked_at, 새로 기록했는가). 이미 확인했으면 처음 시각을 그대로 준다."""
        r = self.conn.execute("SELECT seq FROM letters WHERE id = ?", (lid,)).fetchone()
        if r is None:
            raise StoreError(404, "not_found", "편지가 없다")
        seq = r["seq"]
        dt = now()
        with self._tx() as c:
            cur = c.execute("INSERT OR IGNORE INTO acks(letter_seq, address, acked_at, acked_ms)"
                            " VALUES (?,?,?,?)", (seq, board, iso(dt), epoch_ms(dt)))
            created = cur.rowcount > 0
            row = c.execute("SELECT acked_at FROM acks WHERE letter_seq = ? AND address = ?",
                            (seq, board)).fetchone()
        return row["acked_at"], created

    def wait_for_board(self, board, after_seq, timeout):
        """board 앞 새 편지(after_seq 이후)가 생기거나 timeout 이 지날 때까지 기다린다.

        DB 를 두드리지 않는다 — 올리기가 메모리 알림판에 남긴 수신자 목록만 본다."""
        return self.notifier.wait_for(board, after_seq, timeout)


class Notifier:
    """새 편지 알림판. 이 프로세스에서 올라온 최근 KEEP 통의 (seq, from, 수신자) 를 둔다.

    - 기다리는 쪽은 **자기 앞 편지가 올 때만** 깬다(남의 편지로는 DB 를 안 읽는다).
    - 알림판이 모르는 구간(시작 전·밀려난 옛 구간)을 물으면 「있음」으로 답해 DB 를 보게 한다.
    - 커밋 뒤에 알리므로 동시 올리기끼리 순서가 조금 뒤바뀔 수 있다 — 그래서 끝까지 훑는다."""

    KEEP = 4096

    def __init__(self, start_seq=0):
        import collections
        self.cond = threading.Condition()
        self.recent = collections.deque(maxlen=self.KEEP)
        self.start_seq = start_seq     # 이보다 큰 seq 는 모두 publish 로 알게 된다
        self.waiting = 0

    def publish(self, seq, from_addr, to, cc):
        with self.cond:
            self.recent.append((seq, from_addr, frozenset(to) | frozenset(cc),
                                BROADCAST in to))
            self.cond.notify_all()

    def _has(self, board, after_seq):
        if after_seq < self.start_seq:
            return True
        if len(self.recent) == self.KEEP and after_seq < self.recent[0][0]:
            return True
        stem = match_stem(board)
        for seq, frm, rcpt, bc in reversed(self.recent):
            if seq <= after_seq - 256:     # 뒤바뀜은 동시 올리기 몇 통 폭 — 넉넉히 끊는다
                break
            if seq > after_seq and (board in rcpt or stem in rcpt or (bc and frm != board)):
                return True
        return False

    def wait_for(self, board, after_seq, timeout):
        import time
        deadline = time.monotonic() + timeout
        with self.cond:
            self.waiting += 1
            try:
                while not self._has(board, after_seq):
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return False
                    self.cond.wait(left)
                return True
            finally:
                self.waiting -= 1


def why_mine(letter, board):
    """이 편지가 board 앞인 갈래: to / cc / 방송(all)."""
    stem = match_stem(board)
    why = []
    if board in letter["to"] or stem in letter["to"]:
        why.append("to")
    if BROADCAST in letter["to"] and letter["from"] != board:
        why.append("all")
    if board in letter["cc"] or stem in letter["cc"]:
        why.append("cc")
    return why


def is_recipient(letter, board):
    return bool(why_mine(letter, board))


class _Tx:
    def __init__(self, store):
        self.store = store

    def __enter__(self):
        self.store._write_lock.acquire()
        c = self.store.conn
        c.execute("BEGIN IMMEDIATE")
        return c

    def __exit__(self, et, ev, tb):
        c = self.store.conn
        try:
            if et is None:
                c.execute("COMMIT")
            else:
                c.execute("ROLLBACK")
        finally:
            self.store._write_lock.release()
        return False
