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

from server import chain, masking

KST = datetime.timezone(datetime.timedelta(hours=9), "Asia/Seoul")  # 한국은 서머타임 없음

DEFAULT_DB = pathlib.Path(__file__).resolve().parent / "data" / "board-mail.sqlite3"

ADDR_RE = re.compile(r"^[a-z][a-z0-9_\-]*:[A-Za-z0-9_.@\-]+$")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@\-]{0,199}$")
BROADCAST = "all"
USER = "user"          # 폰으로 참여하는 사용자 — 관리자 토큰만 이 이름을 쓴다
IMPACTS = ("low", "medium", "high")

SCHEMA_V1 = """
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
-- 조직 정보(폰 정렬·조직도용) — 게시판 행과 따로: 게시판이 없는 주소(user·팀장)도 소속을 가진다.
-- 스키마 버전과 무관하게 매번 만든다(IF NOT EXISTS): 이미 v2 인 DB 에도 생긴다.
-- 병존 시범용 「그림자 주소」 복사 배달표(261221): source 앞 새 편지를 shadow 에도 복사 배달한다. 기한이 지나면 자동 해제.
CREATE TABLE IF NOT EXISTS shadow_map (
    source     TEXT PRIMARY KEY,
    shadow     TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
-- 복사본 표식: (편지, 그림자 주소) — 이 줄은 recipients 에 cc 로도 들어 있지만 남에게 보이는 to·cc 에서는 뺀다
CREATE TABLE IF NOT EXISTS shadow_rows (
    letter_seq INTEGER NOT NULL REFERENCES letters(seq) ON DELETE CASCADE,
    address    TEXT NOT NULL,
    PRIMARY KEY (letter_seq, address)
);
CREATE TABLE IF NOT EXISTS board_meta (
    address      TEXT PRIMARY KEY,
    team         TEXT NOT NULL DEFAULT '',
    lead         TEXT NOT NULL DEFAULT '',
    display_name TEXT NOT NULL DEFAULT ''
);
"""


SCHEMA_VERSION = 2          # 이 코드가 아는 가장 새 스키마
STATS_TTL = 2.0             # 게시판 통계 캐시 최대 나이(초)


def _migrate_v2(c):
    """v1 → v2: 게시판 표(생성·삭제·방송 시작점), 편지 상태(open→done)·이력, 통계용 색인."""
    c.execute("""CREATE TABLE IF NOT EXISTS boards (
        address    TEXT PRIMARY KEY,
        label      TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        deleted_at TEXT,
        first_seq  INTEGER NOT NULL DEFAULT 0   -- 이보다 앞선 방송(all)은 이 게시판에 안 보인다
    )""")
    cols = {r[1] for r in c.execute("PRAGMA table_info(letters)")}
    if "status" not in cols:
        c.execute("ALTER TABLE letters ADD COLUMN status TEXT NOT NULL DEFAULT 'open'")
        c.execute("ALTER TABLE letters ADD COLUMN status_at TEXT")
        c.execute("ALTER TABLE letters ADD COLUMN status_by TEXT")
    c.execute("""CREATE TABLE IF NOT EXISTS status_log (
        letter_seq INTEGER NOT NULL REFERENCES letters(seq) ON DELETE CASCADE,
        status     TEXT NOT NULL,
        by_addr    TEXT NOT NULL,
        at         TEXT NOT NULL
    )""")
    c.execute("CREATE INDEX IF NOT EXISTS status_log_seq ON status_log(letter_seq)")
    c.execute("CREATE INDEX IF NOT EXISTS letters_from ON letters(from_addr, seq)")
    c.execute("CREATE INDEX IF NOT EXISTS letters_status ON letters(status, seq)")
    c.execute("CREATE INDEX IF NOT EXISTS acks_addr ON acks(address, letter_seq)")
    # 볼트에서 들어온 편지의 frontmatter status 를 상태 열로
    rows = c.execute("SELECT seq, meta_json FROM letters").fetchall()
    for seq, mj in rows:
        try:
            st = json.loads(mj or "{}").get("status")
        except ValueError:
            st = None
        if isinstance(st, str) and STATUS_RE.match(st) and st != "open":
            c.execute("UPDATE letters SET status = ? WHERE seq = ?", (st, seq))
    # 토큰이 있던 주소는 게시판으로 등록(옛 방송도 다 보이게 first_seq = 0)
    t = iso(now())
    c.execute("INSERT OR IGNORE INTO boards(address, created_at, first_seq)"
              " SELECT DISTINCT address, ?, 0 FROM tokens WHERE address IS NOT NULL"
              " AND revoked_at IS NULL", (t,))           # 다 폐기된 주소는 등록하지 않는다(검토 2)


MIGRATIONS = [(2, _migrate_v2)]
STATUS_RE = re.compile(r"^[a-z][a-z0-9_\-]{0,31}$")


class FairGate:
    """동시 읽기 수를 묶는 관문 — 먼저 온 차례대로(FIFO), 자리를 **다음 사람에게 바로 넘긴다**.

    - threading.Semaphore 는 공정하지 않아, 관문을 짧게 여러 번 잡는 쪽이 풀자마자 다시 잡아 기다리던
      조회가 9초 넘게 굶었다(검토 2).
    - Condition.notify_all 로 만든 첫 판은 풀 때마다 기다리는 80 스레드를 다 깨워 부하 시험 전달 지연이
      p50 0.06→0.66초로 나빠졌다. 그래서 기다리는 쪽마다 Event 를 두고 다음 하나만 깨운다."""

    def __init__(self, n=1):
        import collections
        self.n = max(1, n)
        self.busy = 0
        self.lock = threading.Lock()
        self.queue = collections.deque()

    def __enter__(self):
        with self.lock:
            if self.busy < self.n and not self.queue:
                self.busy += 1
                return self
            ev = threading.Event()
            self.queue.append(ev)
        ev.wait()                        # 자리는 넘겨받았다(busy 는 그대로)
        return self

    def __exit__(self, *a):
        with self.lock:
            if self.queue:
                self.queue.popleft().set()
            else:
                self.busy -= 1
        return False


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


def _depth(v, limit=9):
    """JSON 값의 깊이(limit 에서 멈춘다 — 깊은 값으로 재귀가 터지지 않게)."""
    stack, best = [(v, 1)], 0
    while stack:
        x, d = stack.pop()
        best = max(best, d)
        if best >= limit:
            return best
        if isinstance(x, dict):
            stack.extend((y, d + 1) for y in x.values())
        elif isinstance(x, list):
            stack.extend((y, d + 1) for y in x)
    return best


def _dedup(xs):
    out = []
    for x in xs:
        if x not in out:
            out.append(x)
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


SHADOW_REPLY_TO = "role:lead"


class Store:
    def __init__(self, path=None):
        self.path = str(path or os.environ.get("BOARD_MAIL_DB") or DEFAULT_DB)
        if self.path != ":memory:":
            pathlib.Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._write_lock = threading.Lock()
        # 부하 시험 cold: Python sqlite3 는 행마다 GIL 을 놓고 다시 잡는다. 읽기 스레드 16개 이상이
        # 한꺼번에 돌면 GIL 쟁탈로 쪽 하나에 서버 CPU 5ms → 93ms. 동시 읽기를 몇 개로 묶으면 나머지는 잠들어 기다린다.
        self._read_gate = FairGate(int(os.environ.get("BOARD_MAIL_READERS", "1")))
        self.notifier = Notifier()                # 긴 폴링(wait) 깨우기 — 메모리만
        self.listeners = []                       # 새 편지 훅 fn(letter_summary) — 푸시 등
        self._memory_conn = None
        self.migration_backup = None
        self._gen = 0                              # 쓰기마다 +1 — 통계 캐시 무효화
        self._stats_cache = {}
        self._stats_lock = threading.Lock()
        self._stats_compute = threading.Lock()
        if self.path == ":memory:":
            self._memory_conn = self._open()
        self.init()

    # --- 연결 ---------------------------------------------------------------
    def _open(self):
        if getattr(self, "_inited", False) and self.path != ":memory:":
            # 시작 뒤에는 파일이 없으면 새로 만들지 않는다 — 누가 DB 를 지웠을 때 빈 DB 가 조용히 생겨
            # 다음 재시작에 「편지 0통」으로 뜨지 않게(검토 2). healthz 가 503 을 낸다.
            import urllib.parse
            conn = sqlite3.connect("file:%s?mode=rw" % urllib.parse.quote(os.path.abspath(self.path)),
                                   uri=True, timeout=30, check_same_thread=False, isolation_level=None)
        else:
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
        """스키마를 만들고 필요한 마이그레이션을 차례로 한다.

        - 새 DB 도 v1 을 만든 뒤 같은 마이그레이션 길로 올린다(늘 시험되는 길 하나).
        - 편지가 있는 옛 DB 를 올릴 때는 먼저 `<db>.pre-v<N>-<시각>` 사본을 뜬다.
        - DB 가 이 코드보다 새 판이면 시작하지 않는다(내려가지 않게)."""
        with self._write_lock:
            c = self.conn
            c.executescript(SCHEMA_V1)
            c.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', '1')")
            ver = self.schema_version()
            if ver > SCHEMA_VERSION:
                raise StoreError(500, "schema_too_new",
                                 "DB 스키마 v%d 가 이 서버(v%d)보다 새롭다 — 서버 코드를 올려라"
                                 % (ver, SCHEMA_VERSION))
            pending = [(v, fn) for v, fn in MIGRATIONS if v > ver]
            if pending and self.path != ":memory:":
                n = c.execute("SELECT COUNT(*) FROM letters").fetchone()[0]
                if n:
                    self.migration_backup = self._pre_migration_copy(ver)
            for v, fn in pending:
                c.execute("BEGIN IMMEDIATE")
                try:
                    fn(c)
                    c.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(v),))
                    c.execute("COMMIT")
                except Exception:
                    c.execute("ROLLBACK")
                    raise
        self.notifier.start_seq = self.max_seq()
        self._inited = True

    def schema_version(self):
        r = self.conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        return int(r[0]) if r else 0

    def _pre_migration_copy(self, ver):
        stamp = now().strftime("%y%m%d-%H%M%S")
        dst = "%s.pre-v%d-%s" % (self.path, ver + 1, stamp)
        d = sqlite3.connect(dst)
        try:
            self.conn.backup(d)
            d.execute("PRAGMA journal_mode = DELETE")
        finally:
            d.close()
        return dst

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
            if address:
                self._ensure_board(c, address)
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
            if not admin:
                self._ensure_board(c, address, allow_pair=True)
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

    # --- 게시판 ---------------------------------------------------------------
    def _ensure_board(self, c, address, label="", from_now=False, allow_pair=False):
        """없으면 등록한다. 지워진 게시판이면 되살린다. (새로 만들었나) 반환.

        방송 시작점(first_seq): 기본 0 — 옛 방송도 다 보인다(볼트 이전 뒤에 게시판을 만드는 흐름, 세션 H).
        from_now=True 면 지금 이후 방송만(새 자리가 옛 방송 수백 통으로 깨지 않게)."""
        r = c.execute("SELECT deleted_at FROM boards WHERE address = ?", (address,)).fetchone()
        if (r is None or r[0] is not None) and not allow_pair:
            self._check_pair(c, address)
        if r is None:
            ms = c.execute("SELECT COALESCE(MAX(seq), 0) FROM letters").fetchone()[0] \
                if from_now else 0
            c.execute("INSERT INTO boards(address, label, created_at, first_seq) VALUES (?,?,?,?)",
                      (address, label, iso(now()), ms))
            return True
        if r[0] is not None:                    # 지운 게시판을 되살린다 — 메모·from_now 도 적용(검토 2)
            c.execute("UPDATE boards SET deleted_at = NULL WHERE address = ?", (address,))
            if label:
                c.execute("UPDATE boards SET label = ? WHERE address = ?", (label, address))
            if from_now:
                ms = c.execute("SELECT COALESCE(MAX(seq), 0) FROM letters").fetchone()[0]
                c.execute("UPDATE boards SET first_seq = ? WHERE address = ?", (ms, address))
            return True
        if label:
            c.execute("UPDATE boards SET label = ? WHERE address = ?", (label, address))
        return False

    def create_board(self, address, label="", backfill=False, from_now=False):
        """게시판을 만든다. from_now=True 면 지금 이후 방송만 보인다. backfill=True 면 (이미 있는
        게시판도) 옛 방송이 다시 다 보이게 한다."""
        _check_addr(address, "address", allow_stem=False)
        if not isinstance(label, str):
            raise StoreError(400, "bad_request", "label 은 문자열")
        with self._tx() as c:
            created = self._ensure_board(c, address, label, from_now=from_now)
            if from_now and not created:
                ms = c.execute("SELECT COALESCE(MAX(seq), 0) FROM letters").fetchone()[0]
                c.execute("UPDATE boards SET first_seq = ? WHERE address = ?", (ms, address))
            if backfill:
                c.execute("UPDATE boards SET first_seq = 0 WHERE address = ?", (address,))
        return self.board_info(address), created

    def delete_board(self, address, revoke_tokens=True):
        """게시판을 지운다(편지는 남긴다). 그 게시판 토큰은 폐기한다. 지운 게 있으면 True."""
        with self._tx() as c:
            cur = c.execute("UPDATE boards SET deleted_at = ? WHERE address = ? AND deleted_at IS NULL",
                            (iso(now()), address))
            n_tok = 0
            if revoke_tokens:
                n_tok = c.execute("UPDATE tokens SET revoked_at = ? WHERE address = ?"
                                  " AND revoked_at IS NULL", (iso(now()), address)).rowcount
        return cur.rowcount > 0, n_tok

    def board_meta_map(self):
        """{주소: {team, lead, is_lead, display_name}} — 조직 정보. 없는 주소는 빈 값(meta_of)."""
        return {r["address"]: {"team": r["team"], "lead": r["lead"], "is_lead": bool(r["lead"]) and r["lead"] == r["address"],
                               "display_name": r["display_name"]}
                for r in self.conn.execute("SELECT * FROM board_meta")}

    @staticmethod
    def meta_of(mp, address):
        return mp.get(address) or {"team": "", "lead": "", "is_lead": False, "display_name": ""}

    def set_board_meta(self, entries):
        """조직 정보를 통째로 바꾼다(entries 에 없는 주소는 지운다 — 볼트가 정본). 넣은 개수를 돌려준다."""
        if not isinstance(entries, list):
            raise StoreError(400, "bad_request", "entries 는 목록")
        rows = []
        for e in entries:
            if not isinstance(e, dict):
                raise StoreError(400, "bad_request", "entries 항목은 객체")
            a = e.get("address")
            _check_addr(a, "address", allow_stem=False)
            vals = [e.get(k) or "" for k in ("team", "lead", "display_name")]
            if not all(isinstance(v, str) and len(v) <= 100 for v in vals):
                raise StoreError(400, "bad_request", "team·lead·display_name 은 100자 이하 문자열")
            rows.append((a, *vals))
        with self._tx() as c:
            c.execute("DELETE FROM board_meta")
            c.executemany("INSERT OR REPLACE INTO board_meta(address, team, lead, display_name) VALUES (?,?,?,?)", rows)
        return len(rows)

    def board_info(self, address):
        r = self.conn.execute("SELECT * FROM boards WHERE address = ?", (address,)).fetchone()
        if r is None:
            return None
        return {"address": r["address"], "url": addr_to_url(r["address"]), "label": r["label"],
                "created_at": r["created_at"], "deleted_at": r["deleted_at"],
                "first_seq": r["first_seq"]}

    def _first_seq(self, board):
        r = self.conn.execute("SELECT first_seq FROM boards WHERE address = ?", (board,)).fetchone()
        return r[0] if r else 0

    def list_boards(self, include_deleted=False, discovered=True, with_user=False):
        """등록된 게시판 + (discovered) 편지를 주고받았지만 등록 안 된 주소 (+ with_user 면 폰 `user`)."""
        rows = self.conn.execute("SELECT * FROM boards ORDER BY address").fetchall()
        mp = self.board_meta_map()
        out, seen = [], set()
        for r in rows:
            seen.add(r["address"])
            if r["deleted_at"] and not include_deleted:
                continue
            out.append({"address": r["address"], "url": addr_to_url(r["address"]),
                        "label": r["label"], "registered": True,
                        "created_at": r["created_at"], "deleted_at": r["deleted_at"],
                        **self.meta_of(mp, r["address"])})
        if discovered:
            extra = (set(self.boards()) | set(mp)) - seen   # 조직 정보만 있는 주소(게시판 없는 팀장)도 조직도에 나온다
            if with_user:
                extra.add(USER)
            for a in sorted(extra - seen):
                out.append({"address": a, "url": addr_to_url(a), "label": "",
                            "registered": False, "created_at": None, "deleted_at": None,
                            **self.meta_of(mp, a)})
        out.sort(key=lambda b: (b["address"] != USER, b["address"]))
        return out

    def board_stats(self, board, reader=None):
        """게시판 하나: 받은 편지 수·안 읽은 수(reader 기준)·열린 편지·최근 활동.

        모든 게시판을 한 번에 세는 all_board_stats 의 캐시에서 꺼낸다. 목록에 없는 주소만 따로 센다."""
        allst = self.all_board_stats(reader)
        hit = allst.get(board)
        if hit is not None:
            return dict(hit)
        return self._board_stats(board, reader)

    def all_board_stats(self, reader=None):
        """{주소: 통계} — 알려진 모든 게시판을 묶음 질의 몇 개로 센다(게시판마다 따로 세면 80게시판·
        160만 통에서 10초, 검토 2). 캐시:
          - 이 프로세스의 쓰기(세대)가 없고 STATS_TTL 안이면 그대로 준다.
          - 세는 데 오래 걸린 큰 DB 면 걸린 시간의 3배(최소 STATS_TTL)까지는 쓰기가 있어도 지난 값을 준다
            — 폰이 자주 새로 봐도 DB 를 계속 훑지 않게. 작은 DB 는 쓰기마다 바로 새로 센다."""
        import time
        key = ("*", reader)
        gen = self._gen
        with self._stats_lock:
            hit = self._stats_cache.get(key)
        t = time.monotonic()
        if hit:
            hgen, val, done_at, cost = hit
            age = t - done_at
            if (hgen == gen and age < STATS_TTL) or (cost > 0.2 and age < max(STATS_TTL, cost * 3)):
                return val
        # 한 번에 하나만 센다. 누가 세는 중이면 지난 값이 있으면 그것을 준다(다 같이 4초씩 세지 않게).
        if not self._stats_compute.acquire(blocking=hit is None):
            return hit[1]
        try:
            t0 = time.monotonic()
            val = self._all_board_stats(reader)
            t1 = time.monotonic()
            with self._stats_lock:
                self._stats_cache[key] = (gen, val, t1, t1 - t0)
        finally:
            self._stats_compute.release()
        return val

    def _all_board_stats(self, reader=None):
        # 읽기 관문을 잡지 않는다 — 큰 DB 에서 몇 초 걸리는 통계가 긴 폴링 조회를 그동안 막지 않게(검토 2).
        # 관문은 행을 많이 넘기는 목록 조회 여러 개의 GIL 쟁탈을 묶으려는 것이라, 한 스레드 통계는 상관없다.
        import bisect
        c = self.conn
        addrs = set(self.boards()) | {r[0] for r in c.execute("SELECT address FROM boards")}
        addrs.add(USER)
        first = {r[0]: r[1] for r in c.execute("SELECT address, first_seq FROM boards")}
        # 직접(to·cc) — 주소별 묶음. reader 를 주면 그 이름의 ack 로 안 읽음을 센다
        direct = {}
        for a, n, mx, unread, open_n in c.execute(
                "SELECT r.address, COUNT(*), MAX(r.letter_seq),"
                " SUM(CASE WHEN a.letter_seq IS NULL"
                "  AND (? IS NULL OR r.address = ? OR l.from_addr != ?) THEN 1 ELSE 0 END),"   # 읽는 이가 보낸 편지 빼기(통합 F)
                " SUM(CASE WHEN l.status = 'open' THEN 1 ELSE 0 END)"
                " FROM recipients r JOIN letters l ON l.seq = r.letter_seq"
                " LEFT JOIN acks a ON a.letter_seq = r.letter_seq"
                "  AND a.address = COALESCE(?, r.address)"
                " WHERE r.address != 'all' GROUP BY r.address", (reader, reader, reader, reader)):
            direct[a] = (n, mx, unread or 0, open_n or 0)
        # 방송 — 몇 안 되니 파이썬에서 게시판마다 bisect 로 센다
        bseqs, bopen, own, own_open = [], [], {}, {}
        for seq, frm, st in c.execute(
                "SELECT l.seq, l.from_addr, l.status FROM recipients r JOIN letters l"
                " ON l.seq = r.letter_seq WHERE r.address = 'all' AND r.kind = 'to' ORDER BY l.seq"):
            bseqs.append(seq)
            own.setdefault(frm, []).append(seq)
            if st == "open":
                bopen.append(seq)
                own_open.setdefault(frm, []).append(seq)
        if reader is None:
            back = {a: n for a, n in c.execute(
                "SELECT a.address, COUNT(*) FROM acks a JOIN recipients r ON r.letter_seq = a.letter_seq"
                " AND r.address = 'all' AND r.kind = 'to' JOIN letters l ON l.seq = a.letter_seq"
                " WHERE l.from_addr != a.address GROUP BY a.address")}
            racked = None
        else:
            racked = sorted(r[0] for r in c.execute(
                "SELECT a.letter_seq FROM acks a JOIN recipients r ON r.letter_seq = a.letter_seq"
                " AND r.address = 'all' AND r.kind = 'to' WHERE a.address = ?", (reader,)))
            racked_set = set(racked)
        sent = {a: (n, mx) for a, n, mx in c.execute(
            "SELECT from_addr, COUNT(*), MAX(seq) FROM letters GROUP BY from_addr")}
        acked_ms = {a: m for a, m in c.execute(
            "SELECT address, MAX(acked_ms) FROM acks GROUP BY address")}
        tokens = {a: n for a, n in c.execute(
            "SELECT address, COUNT(*) FROM tokens WHERE revoked_at IS NULL AND address IS NOT NULL"
            " GROUP BY address")}
        stem_rows = {a for a in direct if ":" not in a and a != USER}

        def after(lst, x):
            return len(lst) - bisect.bisect_right(lst, x)

        out, need_seq = {}, {}
        for b in addrs:
            if b == BROADCAST:
                continue
            if addr_stem(b) in stem_rows and addr_stem(b) != b:
                continue                    # 접두어 없는 수신자가 섞인 게시판 — 아래서 따로 정확히
            f = first.get(b, 0)
            mine_own = own.get(b, [])
            vis = after(bseqs, f) - after(mine_own, f)
            vopen = after(bopen, f) - after(own_open.get(b, []), f)
            if reader is None:
                bun = vis - back.get(b, 0)
            else:
                acked_vis = after(racked, f) - sum(1 for x in mine_own if x > f and x in racked_set)
                bun = vis - acked_vis
                if b != reader:              # 읽는 이(폰)가 보낸 방송은 그에게 안 읽음이 아니다(통합 F 2라운드)
                    bun -= sum(1 for x in own.get(reader, []) if x > f and x not in racked_set)
            bmax = None
            if vis:
                i = len(bseqs) - 1
                ownset = set(mine_own)
                while i >= 0 and bseqs[i] in ownset:
                    i -= 1
                if i >= 0 and bseqs[i] > f:
                    bmax = bseqs[i]
            dn, dmx, dun, dopen = direct.get(b, (0, None, 0, 0))
            last_in = max([x for x in (dmx, bmax) if x] or [0]) or None
            sn, smx = sent.get(b, (0, None))
            am = acked_ms.get(reader or b)
            out[b] = {"letters": dn + vis, "unread": max(0, dun + bun), "open": dopen + vopen,
                      "sent": sn, "_in": last_in, "_out": smx,
                      "last_ack_at": iso(datetime.datetime.fromtimestamp(am / 1000, KST))
                      if am else None, "tokens": tokens.get(b, 0)}
            for k in ("_in", "_out"):
                if out[b][k]:
                    need_seq[out[b][k]] = None
        seqs = list(need_seq)
        for i in range(0, len(seqs), 500):
            chunk = seqs[i:i + 500]
            for sq, ca in c.execute("SELECT seq, created_at FROM letters WHERE seq IN (%s)"
                                    % ",".join("?" * len(chunk)), chunk):
                need_seq[sq] = ca
        for b, v in out.items():
            v["last_received_at"] = need_seq.get(v.pop("_in"))
            v["last_sent_at"] = need_seq.get(v.pop("_out"))
            acts = [x for x in (v["last_received_at"], v["last_sent_at"], v["last_ack_at"]) if x]
            v["last_activity"] = max(acts) if acts else None
        for b in addrs:
            if b not in out and b != BROADCAST:
                out[b] = self._board_stats(b, reader)
        return out

    def _board_stats(self, board, reader=None):
        with self._read_gate:
            reader = reader or board
            stem = match_stem(board)
            first = self._first_seq(board)
            mine = """
                SELECT letter_seq AS seq FROM recipients WHERE address IN (?, ?)
                UNION
                SELECT r.letter_seq FROM recipients r JOIN letters x ON x.seq = r.letter_seq
                 WHERE r.address = 'all' AND r.kind = 'to' AND r.letter_seq > ? AND x.from_addr != ?
            """
            args = [board, stem, first, board]
            c = self.conn
            row = c.execute(
                "SELECT COUNT(*), MAX(m.seq),"
                " SUM(CASE WHEN a.letter_seq IS NULL AND l.from_addr != ? THEN 1 ELSE 0 END),"
                " SUM(CASE WHEN l.status = 'open' THEN 1 ELSE 0 END)"
                " FROM (%s) m JOIN letters l ON l.seq = m.seq"
                " LEFT JOIN acks a ON a.letter_seq = m.seq AND a.address = ?" % mine,
                [reader if reader != board else ""] + args + [reader]).fetchone()   # 읽는 이가 보낸 편지는 「안 읽음」이 아니다(폰 답장, 통합 F 2라운드)
            n, last_seq, unread, open_n = row[0], row[1], row[2] or 0, row[3] or 0
            last_in = c.execute("SELECT created_at FROM letters WHERE seq = ?",
                                (last_seq,)).fetchone() if last_seq else None
            last_out = c.execute("SELECT created_at FROM letters WHERE from_addr = ?"
                                 " ORDER BY seq DESC LIMIT 1", (board,)).fetchone()
            sent = c.execute("SELECT COUNT(*) FROM letters WHERE from_addr = ?",
                             (board,)).fetchone()[0]
            last_ack = c.execute("SELECT MAX(acked_at) FROM acks WHERE address = ?",
                                 (reader,)).fetchone()[0]
            tokens = c.execute("SELECT COUNT(*) FROM tokens WHERE address = ? AND revoked_at IS NULL",
                               (board,)).fetchone()[0]
        acts = [x for x in (last_in and last_in[0], last_out and last_out[0], last_ack) if x]
        return {"letters": n, "unread": unread, "open": open_n, "sent": sent,
                "last_received_at": last_in[0] if last_in else None,
                "last_sent_at": last_out[0] if last_out else None,
                "last_ack_at": last_ack, "last_activity": max(acts) if acts else None,
                "tokens": tokens}

    def global_stats(self):
        c = self.conn
        day_ago = epoch_ms(now()) - 86400 * 1000
        q = lambda sql, *a: c.execute(sql, a).fetchone()[0]
        lat_sql = ("SELECT a.acked_ms - l.created_ms FROM acks a JOIN letters l ON l.seq = a.letter_seq"
                   " WHERE a.acked_ms >= ? AND a.address != 'user' ORDER BY 1 LIMIT 1 OFFSET ?")
        n_lat = q("SELECT COUNT(*) FROM acks WHERE acked_ms >= ? AND address != 'user'", day_ago)
        pick = lambda k: q(lat_sql, day_ago, k) if n_lat else None    # 24시간 지연을 파이썬에 다 싣지 않는다
        lat = [pick(n_lat // 2), pick(int(n_lat * 0.9)), pick(n_lat - 1)] if n_lat else []
        return {
            "letters": q("SELECT COUNT(*) FROM letters"),
            "letters_24h": q("SELECT COUNT(*) FROM letters WHERE created_ms >= ?", day_ago),
            "acks": q("SELECT COUNT(*) FROM acks"),
            "acks_24h": q("SELECT COUNT(*) FROM acks WHERE acked_ms >= ?", day_ago),
            "open": q("SELECT COUNT(*) FROM letters WHERE status = 'open'"),
            "boards": q("SELECT COUNT(*) FROM boards WHERE deleted_at IS NULL"),
            "tokens": q("SELECT COUNT(*) FROM tokens WHERE revoked_at IS NULL"),
            "masked_letters": q("SELECT COUNT(*) FROM letters WHERE masked_count > 0"),
            "ack_latency_ms_24h": {
                "n": n_lat,
                "p50": lat[0] if lat else None,
                "p90": lat[1] if lat else None,
                "max": lat[2] if lat else None},
            "cursor": str(self.max_seq()),
            "schema_version": self.schema_version(),
        }

    def recent_activity(self, limit=20):
        c = self.conn
        rows = c.execute("SELECT seq, id, from_addr, subject, impact, status, created_at"
                         " FROM letters ORDER BY seq DESC LIMIT ?", (limit,)).fetchall()
        rc = self._recipients([r["seq"] for r in rows])
        return [{"id": r["id"], "from": r["from_addr"], "to": rc[r["seq"]]["to"],
                 "cc": rc[r["seq"]]["cc"], "subject": r["subject"], "impact": r["impact"],
                 "status": r["status"], "created_at": r["created_at"]} for r in rows]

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

    # --- 주소 유실 방지(261114) -----------------------------------------------
    def _active_boards_with_tail(self, c, base):
        """base@기기 꼴의 살아 있는 게시판들."""
        return [r[0] for r in c.execute(
            "SELECT address FROM boards WHERE deleted_at IS NULL AND address >= ? AND address < ?"
            " ORDER BY address", (base + "@", base + "A"))]

    def _resolve_address(self, c, a, redirected, strict=True):
        """꼬리 없는 주소 a 로 보냈는데 a@기기 게시판이 있으면 그쪽으로 돌린다.
        하나면 자동 배달(redirected[a]=실제 주소), 여럿이면 거부(후보 목록). 꼬리 없는 a 가 토큰이 살아 있는
        진짜 게시판이면(감시가 걸린 자리) 건드리지 않는다."""
        if a == BROADCAST or a == USER or "@" in a:
            return a
        tails = self._active_boards_with_tail(c, a)
        if not tails:
            return a
        live = c.execute("SELECT 1 FROM boards b JOIN tokens t ON t.address = b.address"
                         " WHERE b.address = ? AND b.deleted_at IS NULL AND t.revoked_at IS NULL",
                         (a,)).fetchone()
        if live:
            return a
        if len(tails) == 1:
            redirected[a] = tails[0]
            return tails[0]
        if not strict:                  # ack_for(관리자 가져오기의 읽음 처리)는 모호해도 편지를 거부하지 않는다(그대로 둔다)
            return a
        raise StoreError(409, "ambiguous_address",
                         "%s 는 기기 꼬리가 필요하다 — 후보: %s" % (a, ", ".join(tails)))

    def _check_recipients(self, c, to, cc, principal, init_status):
        """받는 주소(to·cc)가 살아 있는 게시판이 아니면 거부 — 없는 주소로 간 high 편지가 한 시간 묻힌 사고(261219).
        통과: 방송(all)·폰(user)·살아 있는 게시판·접두어 없는 이름(role:X·proj:X 가 있으면).
        관리자 가져오기의 이미 닫힌 옛 편지는 건너뛴다(역사 기록 — 죽은 주소가 있어도 들인다)."""
        if os.environ.get("BOARD_MAIL_STRICT_RECIPIENTS", "1") == "0":   # 시험·긴급 해제용
            return
        if principal and principal.get("admin") and init_status != "open":
            return
        live = {r[0] for r in c.execute("SELECT address FROM boards WHERE deleted_at IS NULL")}
        bare = {a.split(":", 1)[1].split("@", 1)[0] for a in live if ":" in a}
        bad = []
        for a in list(to) + list(cc):
            if a == BROADCAST or a == USER or a in live:
                continue
            if ":" not in a and a.split("@", 1)[0] in bare:
                continue
            bad.append(a)
        if not bad:
            return
        import difflib
        pool = sorted(live)
        names = {x: x.split(":", 1)[-1].split("@", 1)[0] for x in pool}
        msgs = []
        for a in bad:
            key = a.split(":", 1)[-1].split("@", 1)[0]
            near = difflib.get_close_matches(key, sorted(set(names.values())), n=3, cutoff=0.6)
            cand = [x for x in pool if names[x] in near and x in live][:3]
            msgs.append("%s → 후보: %s" % (a, ", ".join(cand) if cand else "(비슷한 주소 없음)"))
        raise StoreError(400, "unknown_recipient",
                         "없는 주소로는 보낼 수 없다(게시판이 없거나 지워졌다) — " + " / ".join(msgs))

    # --- 병존 시범 「그림자 주소」 복사 배달표(261221) ------------------------------
    def active_shadows(self):
        """{source: shadow} — 기한이 안 지난 것만(지나면 저절로 해제)."""
        t = iso(now())
        return {r[0]: r[1] for r in self.conn.execute(
            "SELECT source, shadow FROM shadow_map WHERE expires_at > ?", (t,))}

    def is_shadow(self, seq, address):
        return self.conn.execute("SELECT 1 FROM shadow_rows WHERE letter_seq = ? AND address = ?",
                                 (seq, address)).fetchone() is not None

    def list_shadows(self):
        t = iso(now())
        return [{"source": r[0], "shadow": r[1], "expires_at": r[2], "created_at": r[3], "active": r[2] > t}
                for r in self.conn.execute("SELECT source, shadow, expires_at, created_at FROM shadow_map ORDER BY source")]

    def set_shadows(self, entries, hours=48):
        """복사 배달표에 올린다(있으면 갱신): [{source, shadow?, hours?}]. shadow 기본 `<source>-codex`, 기한 기본 48시간.
        shadow 는 살아 있는 게시판이어야 하고, source 와 달라야 한다."""
        if not isinstance(entries, list) or not entries:
            raise StoreError(400, "bad_request", "entries 는 비어 있지 않은 목록")
        rows = []
        live = {r[0] for r in self.conn.execute("SELECT address FROM boards WHERE deleted_at IS NULL")}
        for e in entries:
            if not isinstance(e, dict) or not isinstance(e.get("source"), str):
                raise StoreError(400, "bad_request", "entries 항목은 {source, shadow?, hours?}")
            src = e["source"]
            _check_addr(src, "source", allow_stem=False)
            sh = e.get("shadow") or src + "-codex"
            _check_addr(sh, "shadow", allow_stem=False)
            h = e.get("hours", hours)
            if not isinstance(h, (int, float)) or isinstance(h, bool) or not 0 < h <= 24 * 14:
                raise StoreError(400, "bad_request", "hours 는 0 초과 336(14일) 이하")
            if sh == src or sh not in live:
                raise StoreError(400, "bad_request", "shadow %s 는 source 와 달라야 하고 살아 있는 게시판이어야 한다" % sh)
            rows.append((src, sh, iso(now() + datetime.timedelta(hours=h)), iso(now())))
        with self._tx() as c:
            c.executemany("INSERT OR REPLACE INTO shadow_map(source, shadow, expires_at, created_at) VALUES (?,?,?,?)", rows)
        return len(rows)

    def delete_shadows(self, sources=None):
        with self._tx() as c:
            if sources:
                q = ",".join("?" * len(sources))
                return c.execute("DELETE FROM shadow_map WHERE source IN (%s)" % q, list(sources)).rowcount
            return c.execute("DELETE FROM shadow_map").rowcount

    def _check_pair(self, c, address):
        """새 게시판 주소가 꼬리 있음/없음 쌍을 만들면 거부."""
        if "@" in address:
            base = address.split("@", 1)[0]
            r = c.execute("SELECT 1 FROM boards WHERE address = ? AND deleted_at IS NULL",
                          (base,)).fetchone()
            if r:
                raise StoreError(409, "address_pair", "꼬리 없는 %s 게시판이 이미 있다 — 같은 이름의 %s 를 "
                                 "새로 만들면 주소가 둘로 갈린다" % (base, address))
        else:
            tails = self._active_boards_with_tail(c, address)
            if tails:
                raise StoreError(409, "address_pair", "%s 게시판이 이미 있다 — 꼬리 없는 %s 를 "
                                 "새로 만들면 주소가 둘로 갈린다" % (", ".join(tails), address))

    def _check_reply_target(self, data, from_addr, to, cc):
        """회신(in_reply_to)인데 받는 쪽에 원 편지 발신자가 없으면 거부 — role:X ↔ proj:X 혼동 등.
        내 편지에 이어 쓰는 건 허용. 의도면 force: true."""
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        irt = data.get("in_reply_to") or meta.get("in_reply_to")
        force = data.get("force") if data.get("force") is not None else meta.get("force")
        if not isinstance(irt, str) or not irt or force is True or str(force).lower() == "true":
            return
        orig = self._summary_by_id(irt)
        if orig is None or orig["from"] == from_addr:
            return
        ofrom = orig["from"]
        if ofrom in to or ofrom in cc:
            return
        raise StoreError(409, "reply_target_mismatch",
                         "회신(in_reply_to %s)인데 받는 쪽에 원 편지 발신자 %s 가 없다 — 주소를 확인하라"
                         "(의도한 거라면 force: true)" % (irt, ofrom))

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
        # ⊕ ack_for (관리자만): 저장과 같은 트랜잭션에서 이 게시판들의 읽음을 기록한다.
        #   볼트에서 이미 닫힌 편지를 가져올 때, 긴 폴링 감시가 ack 보다 먼저 깨는 것을 막는다.
        ack_for = _as_list(data.get("ack_for"), "ack_for")
        if ack_for and not principal["admin"]:
            raise StoreError(403, "forbidden", "ack_for 는 관리자 토큰만 쓴다")
        for a in ack_for:
            if a != USER:
                _check_addr(a, "ack_for", allow_stem=False)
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
        if isinstance(data.get("in_reply_to"), str) and data["in_reply_to"] and "in_reply_to" not in meta:
            meta = dict(meta, in_reply_to=data["in_reply_to"])      # 지휘 계통 라벨이 회신을 알아보게 남긴다(261220)
        if _depth(meta) > 8:
            raise StoreError(400, "bad_request", "meta 가 너무 깊다(8단까지)")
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
                return existing, False        # 이미 든 편지는 새 규칙으로 다시 심사하지 않는다(가드 전에 든 편지 포함)

        # 새 편지만: 꼬리 없는 주소 돌리기·모호 주소 거부·회신 대상 검사(261114)
        redirected = {}
        to = _dedup([self._resolve_address(self.conn, a, redirected) for a in to])
        cc = _dedup([self._resolve_address(self.conn, a, redirected) for a in cc])
        cc = [a for a in cc if a not in to]
        ack_for = _dedup([a if a == USER else self._resolve_address(self.conn, a, redirected, strict=False)
                          for a in ack_for])
        st0 = meta.get("status")
        init_status = st0 if isinstance(st0, str) and STATUS_RE.match(st0) else "open"
        shadow_reply = from_addr in self.active_shadows().values()
        if shadow_reply:
            # 그림자 쪽 회신은 비교용으로 role:lead 에게만 간다 — 원 발신자·다른 직원에게 가지 않는다(261221)
            to, cc = [SHADOW_REPLY_TO], []
            meta = dict(meta, shadow_reply=True)
        self._check_recipients(self.conn, to, cc, principal, init_status)
        if not shadow_reply:
            self._check_reply_target(data, from_addr, to, cc)
        shadow_of = {}
        if not shadow_reply:
            act = self.active_shadows()
            for a in to + cc:
                sh = act.get(a)
                if sh and sh not in to and sh not in cc and sh != from_addr:
                    shadow_of[sh] = a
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
                    " for_program, meta_json, masked_count, created_at, created_ms, status)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (use_id, from_addr, subject, body, impact, for_program,
                     json.dumps(meta, ensure_ascii=False), masked, iso(dt), epoch_ms(dt),
                     init_status))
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
                for pos, sh in enumerate(shadow_of, start=len(cc)):   # 복사 배달 — cc 줄 + 표식(남에게는 안 보인다)
                    c.execute("INSERT INTO recipients(letter_seq, address, kind, pos) VALUES (?,?,?,?)", (seq, sh, "cc", pos))
                    c.execute("INSERT INTO shadow_rows(letter_seq, address) VALUES (?,?)", (seq, sh))
                for a in ack_for:
                    c.execute("INSERT OR IGNORE INTO acks(letter_seq, address, acked_at, acked_ms)"
                              " VALUES (?,?,?,?)", (seq, a, iso(dt), epoch_ms(dt)))
        if seq is not None:
            self.notifier.publish(seq, from_addr, to, cc + list(shadow_of))   # 커밋 뒤 — 깬 쪽이 바로 읽는다
        if seq is None:
            existing = self._summary_by_id(lid)
            if existing["from"] != from_addr:
                raise StoreError(409, "id_conflict", "같은 id 가 다른 발신자로 이미 있다")
            return existing, False
        summary = {"id": use_id, "created_at": iso(dt), "masked_count": masked,
                   "from": from_addr, "seq": seq}
        if redirected:
            summary["redirected"] = redirected
        if ack_for:
            summary["acked_for"] = ack_for
        # 받는 쪽이 모두 이미 읽음으로 들어온 가져오기 편지(방송 포함)는 푸시하지 않는다. 일부만 덮으면 푸시한다.
        silent = bool(ack_for) and (to == [BROADCAST] or set(to + cc) <= set(ack_for))
        if self.listeners and not silent:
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
                " AND NOT EXISTS (SELECT 1 FROM shadow_rows s WHERE s.letter_seq = recipients.letter_seq"
                " AND s.address = recipients.address)"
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
        mp = self.board_meta_map()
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
                "status": r["status"],
                "status_at": r["status_at"],
                "status_by": r["status_by"],
                "acks": ak[r["seq"]],
            }
            try:                        # 지휘 계통 라벨(261220) — 읽을 때 계산, 실패해도 편지는 준다
                irt = d["meta"].get("in_reply_to")
                orig = self._summary_by_id(irt) if isinstance(irt, str) and irt else None
                d["chain"] = chain.labels(d["from"], d["to"] + d["cc"], mp, orig["from"] if orig else None)
            except Exception:  # noqa: BLE001
                d["chain"] = {}
            if board is not None:
                if self.is_shadow(r["seq"], board):
                    d["why"] = ["shadow"]             # 복사본 — 머리말 shadow: true
                    d["shadow"] = True
                    d["meta"] = dict(d["meta"], shadow=True)
                else:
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

    def _board_letters(self, board, since=0, unread=False, limit=100, reader=None, status=None,
                       max_bytes=None, seqs_only=False):
        """board 앞 편지(to·cc·방송 all). 자기가 보낸 방송·cc 는 뺀다(inbox.py 규칙).

        reader: 읽음 판정을 누구 ack 로 할지(기본 board 자신). 폰(관리자)은 `user`."""
        reader = reader or board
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
        # 방송은 게시판이 생기기 전 것은 안 보인다(새 직원이 옛 방송 수백 통으로 깨지 않게)
        args = [board, stem, max(since, self._first_seq(board)), board]
        args.insert(2, since)
        where = []
        if unread:
            where.append("NOT EXISTS (SELECT 1 FROM acks a WHERE a.letter_seq = c.seq"
                         " AND a.address = ?)")
            args.append(reader)
            if reader != board:
                # 남의 게시판을 대신 읽는 이(폰 user)가 보낸 편지는 그에게 「안 읽음」이 아니다(통합 F 2라운드)
                where.append("NOT EXISTS (SELECT 1 FROM letters o WHERE o.seq = c.seq AND o.from_addr = ?)")
                args.append(reader)
        if status:
            where.append("EXISTS (SELECT 1 FROM letters s WHERE s.seq = c.seq AND s.status = ?)")
            args.append(status)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY c.seq LIMIT ?"
        args.append(limit)
        seqs = [r[0] for r in self.conn.execute(sql, args)]
        if seqs_only:
            return seqs
        seqs = self._cap_bytes(seqs, max_bytes)
        if not seqs:
            return []
        rows = self.conn.execute("SELECT * FROM letters WHERE seq IN (%s) ORDER BY seq"
                                 % ",".join("?" * len(seqs)), seqs).fetchall()
        return self._rows_to_letters(rows, board=board, reader=reader)

    def _cap_bytes(self, seqs, max_bytes):
        """쪽 하나가 max_bytes 를 넘지 않게 앞에서부터 자른다(적어도 1통). 큰 본문 1MB × 500통 = 500MB 방지."""
        self._local.truncated = False
        if not max_bytes or not seqs:
            return seqs
        # 빠른 길(부하 시험 cold, G): 보통 쪽(100통 × ~1KB)은 상한 8MB 의 1/80 이다. 아래 정밀 어림은
        # 본문마다 REPLACE 를 15번 돌려 쪽 하나에 서버 CPU 를 ~40% 더 썼다(80개 동시 다 받기 11.8 → 16.9s).
        # 이스케이프는 글자 하나를 많아야 2바이트로 늘리므로(", \, \n, \r, \t) 날 바이트의 2배 + 통당 512 가
        # 상한 안이면 자를 일이 없다.
        raw = self.conn.execute(
            "SELECT COALESCE(SUM(LENGTH(CAST(body_md AS BLOB)) + 2 * LENGTH(CAST(meta_json AS BLOB))"
            " + LENGTH(CAST(subject AS BLOB))), 0) FROM letters WHERE seq IN (%s)"
            % ",".join("?" * len(seqs)), seqs).fetchone()[0]
        if 2 * raw + 512 * len(seqs) <= max_bytes:
            return seqs
        # JSON 으로 나갈 크기를 어림한다: UTF-8 바이트 + `"`·`\`·줄바꿈 등 이스케이프 몫(검토 1:
        # 따옴표·줄바꿈 1MB 본문 8통이 8MB 상한에서 14MB 로 나갔다). meta_json 은 다시 한 번 이스케이프된다.
        esc = lambda col: ("(LENGTH(CAST({c} AS BLOB)) + 1 * (LENGTH({c}) - LENGTH(REPLACE({c}, '\"', '')))"
                           " + (LENGTH({c}) - LENGTH(REPLACE({c}, '\\', '')))"
                           " + (LENGTH({c}) - LENGTH(REPLACE({c}, char(10), '')))"
                           " + (LENGTH({c}) - LENGTH(REPLACE({c}, char(13), '')))"
                           " + (LENGTH({c}) - LENGTH(REPLACE({c}, char(9), ''))))").format(c=col)
        sizes = dict(self.conn.execute(
            "SELECT seq, %s + %s + %s FROM letters WHERE seq IN (%s)"
            % (esc("body_md"), esc("meta_json"), esc("subject"), ",".join("?" * len(seqs))),
            seqs).fetchall())
        out, total = [], 0
        for sq in seqs:
            total += sizes.get(sq, 0) + 512
            if out and total > max_bytes:
                self._local.truncated = True
                break
            out.append(sq)
        return out

    def truncated(self):
        """이 스레드의 마지막 쪽이 바이트 상한으로 잘렸나."""
        return getattr(self._local, "truncated", False)

    def all_letters(self, *a, **kw):
        with self._read_gate:
            return self._all_letters(*a, **kw)

    def _all_letters(self, since=0, limit=100, status=None, max_bytes=None):
        if status:
            seqs = [r[0] for r in self.conn.execute(
                "SELECT seq FROM letters WHERE seq > ? AND status = ? ORDER BY seq LIMIT ?",
                (since, status, limit))]
        else:
            seqs = [r[0] for r in self.conn.execute(
                "SELECT seq FROM letters WHERE seq > ? ORDER BY seq LIMIT ?", (since, limit))]
        seqs = self._cap_bytes(seqs, max_bytes)
        if not seqs:
            return []
        rows = self.conn.execute("SELECT * FROM letters WHERE seq IN (%s) ORDER BY seq"
                                 % ",".join("?" * len(seqs)), seqs).fetchall()
        return self._rows_to_letters(rows)

    def max_seq(self):
        r = self.conn.execute("SELECT COALESCE(MAX(seq), 0) AS m FROM letters").fetchone()
        return r["m"]

    def boards(self):
        """알려진 게시판 주소: 토큰이 있거나 편지를 받았거나 보낸 주소.
        접두어 없는 받는 이(`staff-29`)는 게시판이 아니다 — `role:staff-29` 등이 받는다(80명 이전 때 목록이 2배가 되던 것)."""
        rows = self.conn.execute("""
            SELECT address FROM tokens WHERE address IS NOT NULL AND revoked_at IS NULL
            UNION SELECT address FROM recipients WHERE address != 'all'
                                               AND (address LIKE '%:%' OR address = 'user')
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
    def letter_brief(self, lid):
        """수신 판정(why_mine)에 드는 것만: seq·from·to·cc·created_at. 없으면 None.

        부하 시험 soak: ack 가 편지 전체(get_letter — 본문·acks·meta)를 읽기 관문 안에서 만들어
        무거운 목록 읽기 뒤에 줄을 섰다(ack p50 134ms). 한두 줄짜리 질의라 관문 밖에서 읽는다."""
        r = self.conn.execute("SELECT seq, from_addr, created_at FROM letters WHERE id = ?",
                              (lid,)).fetchone()
        if r is None:
            return None
        d = {"seq": r["seq"], "from": r["from_addr"], "created_at": r["created_at"],
             "to": [], "cc": []}
        for a in self.conn.execute("SELECT address, kind FROM recipients WHERE letter_seq = ?"
                                   " AND address NOT IN (SELECT address FROM shadow_rows WHERE letter_seq = ?)"
                                   " ORDER BY kind, pos", (r["seq"], r["seq"])):
            d[a["kind"]].append(a["address"])
        return d

    def ack(self, lid, board, seq=None):
        """(acked_at, 새로 기록했는가). 이미 확인했으면 처음 시각을 그대로 준다."""
        if seq is None:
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

    def ack_many(self, board, reader, ids=None, until=None):
        """board 앞 편지를 한꺼번에 reader 이름으로 확인한다.

        ids 를 주면 그 편지들(board 앞이 아니면 skipped), until(커서)을 주면 그때까지의 안 읽은 편지 전부.
        한 트랜잭션. {acked, already, skipped, not_found, acked_at} 를 돌려준다."""
        mine = {}
        if ids is not None:
            if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
                raise StoreError(400, "bad_request", "ids 는 문자열 목록")
            if len(ids) > 5000:
                raise StoreError(400, "bad_request", "ids 는 5000개까지")
            found = {}                     # id -> (seq, from) — 본문은 읽지 않는다(큰 편지 수천 통 대비)
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                found.update({r[0]: (r[1], r[2]) for r in self.conn.execute(
                    "SELECT id, seq, from_addr FROM letters WHERE id IN (%s)"
                    % ",".join("?" * len(chunk)), chunk)})
            not_found = [i for i in ids if i not in found]
            skipped = []
            first = self._first_seq(board)
            seqs = [v[0] for v in found.values()]
            rc = {}
            for i in range(0, len(seqs), 500):
                rc.update(self._recipients(seqs[i:i + 500]))
            for lid, (sq, frm) in found.items():
                w = why_mine({"to": rc[sq]["to"], "cc": rc[sq]["cc"], "from": frm}, board)
                if not w and self.is_shadow(sq, board):
                    w = ["shadow"]
                if w == ["all"] and sq <= first:
                    w = []
                if w:
                    mine[sq] = lid
                else:
                    skipped.append(lid)
        else:
            if until is None:
                raise StoreError(400, "bad_request", "ids 또는 until 이 필요하다")
            not_found, skipped = [], []
            since = 0
            while True:
                page = self._board_letters(board, since, unread=True, limit=2000, reader=reader,
                                           seqs_only=True)
                for sq in page:
                    if sq <= until:
                        mine[sq] = None
                if len(page) < 2000 or page[-1] > until:
                    break
                since = page[-1]
        dt = now()
        new = 0
        with self._tx() as c:
            for sq in mine:
                new += c.execute("INSERT OR IGNORE INTO acks(letter_seq, address, acked_at, acked_ms)"
                                 " VALUES (?,?,?,?)", (sq, reader, iso(dt), epoch_ms(dt))).rowcount
        return {"acked": new, "already": len(mine) - new, "skipped": skipped,
                "not_found": not_found, "acked_at": iso(dt), "board": board, "reader": reader}

    def set_status(self, lid, status, by):
        """편지 상태 바꾸기(open→done 등). meta.status·볼트 원문 줄도 같이 고쳐 export 에 반영한다."""
        if not isinstance(status, str) or not STATUS_RE.match(status):
            raise StoreError(400, "bad_request", "status 는 소문자로 시작하는 32자 이하 (예: open, done)")
        dt = now()
        with self._tx() as c:
            r = c.execute("SELECT * FROM letters WHERE id = ?", (lid,)).fetchone()
            if r is None:
                raise StoreError(404, "not_found", "편지가 없다")
            old = r["status"]
            if old == status:
                return {"id": lid, "status": status, "previous": old, "changed": False}
            meta = json.loads(r["meta_json"] or "{}")
            before = self._rows_to_letters([r])[0] if isinstance(meta.get("_fm"), dict) \
                and meta["_fm"].get("crlf_lines") else None
            meta["status"] = status
            hint = meta.get("_fm")
            if isinstance(hint, dict) and isinstance(hint.get("text"), str):
                t = hint["text"]
                if re.search(r"(?m)^status\s*:.*$", t):
                    t = re.sub(r"(?m)^status\s*:.*$", "status: " + status, t, count=1)
                else:
                    t = (t if t.endswith("\n") or not t else t + "\n") + "status: %s\n" % status
                hint["text"] = t
            if before is not None:
                # 줄 끝이 섞인 편지: 상태 줄이 끼면 그 뒤 줄 번호가 밀린다 → CRLF 줄 번호를 옮긴다(검토 2)
                from server import letterfmt
                after = dict(before, meta=meta)
                hint["crlf_lines"] = letterfmt.remap_lines(
                    letterfmt.to_markdown_lf(before), letterfmt.to_markdown_lf(after),
                    before["meta"]["_fm"]["crlf_lines"])
            c.execute("UPDATE letters SET status = ?, status_at = ?, status_by = ?, meta_json = ?"
                      " WHERE seq = ?", (status, iso(dt), by, json.dumps(meta, ensure_ascii=False),
                                         r["seq"]))
            c.execute("INSERT INTO status_log(letter_seq, status, by_addr, at) VALUES (?,?,?,?)",
                      (r["seq"], status, by, iso(dt)))
        return {"id": lid, "status": status, "previous": old, "changed": True,
                "status_at": iso(dt), "status_by": by}

    def status_history(self, lid):
        return [{"status": r[0], "by": r[1], "at": r[2]} for r in self.conn.execute(
            "SELECT s.status, s.by_addr, s.at FROM status_log s JOIN letters l ON l.seq = s.letter_seq"
            " WHERE l.id = ? ORDER BY s.rowid", (lid,))]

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
        self.per_board = {}            # 주소 → [지금 붙은 수, 마지막 시작·끝 벽시계 시각] (끊김 탐지용, 재시작하면 빈다)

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
            ent = self.per_board.setdefault(board, [0, None])
            ent[0] += 1
            ent[1] = now()
            try:
                while not self._has(board, after_seq):
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return False
                    self.cond.wait(left)
                return True
            finally:
                self.waiting -= 1
                ent[0] -= 1
                ent[1] = now()

    def waiting_by_board(self):
        """주소별 「지금 붙은 긴 폴링 수·마지막 시작/끝 시각」. 한 번도 안 붙은 주소는 없다."""
        with self.cond:
            return {b: {"waiting": e[0], "last_wait_at": iso(e[1])} for b, e in self.per_board.items()}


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
        try:
            c = self.store.conn
            c.execute("BEGIN IMMEDIATE")
        except BaseException:
            # BEGIN 이 실패하면(다른 프로세스가 오래 잠금 → busy timeout 등) __exit__ 가 안 불린다.
            # 잠금을 여기서 풀지 않으면 그 뒤 모든 쓰기가 영영 멈춘다(검토 1).
            self.store._write_lock.release()
            raise
        return c

    def __exit__(self, et, ev, tb):
        c = self.store.conn
        try:
            if et is None:
                c.execute("COMMIT")
            else:
                c.execute("ROLLBACK")
        finally:
            self.store._gen += 1           # 잠금 안 — 통계 캐시를 지금 무효로
            self.store._write_lock.release()
        return False
