#!/usr/bin/env python3
"""백업·복원 — SQLite 온라인 백업 API 를 쓴다(서버가 돌고 있어도 일관된 사본).

    python3 -m server.backup backup  [--db PATH] [--dir DIR] [--keep N]
    python3 -m server.backup verify  FILE
    python3 -m server.backup restore FILE [--db PATH] [--force]
    python3 -m server.backup list    [--dir DIR]

- backup : DIR(기본 server/backups/)에 board-mail-YYMMDD-HHMMSS.sqlite3 를 만들고
           integrity_check 로 확인한다. --keep N 이면 오래된 것부터 N 개만 남긴다.
- verify : 파일이 온전한 board-mail DB 인지 확인하고 편지 수·마지막 커서를 보여준다.
- restore: **서버를 멈춘 뒤** 실행한다. 현재 DB 를 먼저 `<db>.before-restore-…` 로 떠 두고,
           임시 파일에 복원한 다음 원자적으로 바꿔 끼운다. 이전 WAL/SHM 은 지운다.
           --force 가 없으면 서버가 쓰는 중인지(잠금) 확인하고 멈춘다.

macOS launchd 로 매시간 돌리는 예시는 server/README.md 참고.
"""
import argparse
import datetime
import os
import pathlib
import sqlite3
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from server.store import DEFAULT_DB, KST  # noqa: E402

DEFAULT_DIR = pathlib.Path(__file__).resolve().parent / "backups"
PREFIX = "board-mail-"


def _db_path(db):
    return pathlib.Path(db or os.environ.get("BOARD_MAIL_DB") or DEFAULT_DB)


def _copy(src_path, dst_path):
    src = sqlite3.connect(str(src_path))
    dst = sqlite3.connect(str(dst_path))
    try:
        src.backup(dst)
        dst.commit()
        # 사본은 원본의 WAL 모드를 물려받는다 → 열 때마다 <사본>-wal/-shm 이 생겨 백업 폴더에 남는다.
        # 사본은 롤백 저널(DELETE)로 바꿔 한 파일로 닫는다. 서버는 열 때 다시 WAL 로 바꾼다(store._open).
        dst.execute("PRAGMA journal_mode = DELETE")
    finally:
        dst.close()
        src.close()
    for suffix in ("-wal", "-shm"):
        p = pathlib.Path(str(dst_path) + suffix)
        if p.exists():
            p.unlink()


def verify(path):
    """(정상인가, 정보 dict)."""
    path = pathlib.Path(path)
    if not path.is_file():
        return False, {"error": "파일이 없다"}
    try:
        c = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
        try:
            ok = c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            need = {"letters", "recipients", "acks", "tokens"}
            if not need <= tables:
                return False, {"error": "board-mail 표가 없다: %s" % sorted(need - tables)}
            info = {
                "letters": c.execute("SELECT COUNT(*) FROM letters").fetchone()[0],
                "acks": c.execute("SELECT COUNT(*) FROM acks").fetchone()[0],
                "tokens": c.execute("SELECT COUNT(*) FROM tokens").fetchone()[0],
                "cursor": c.execute("SELECT COALESCE(MAX(seq),0) FROM letters").fetchone()[0],
            }
        finally:
            c.close()
    except sqlite3.DatabaseError as e:
        return False, {"error": str(e)}
    return ok, info


def backup(db=None, out_dir=None, keep=None):
    src = _db_path(db)
    if not src.is_file():
        raise SystemExit("DB 가 없다: %s" % src)
    out_dir = pathlib.Path(out_dir or DEFAULT_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now(KST).strftime("%y%m%d-%H%M%S")
    dst = out_dir / ("%s%s.sqlite3" % (PREFIX, stamp))
    n = 1
    while dst.exists():
        dst = out_dir / ("%s%s-%d.sqlite3" % (PREFIX, stamp, n))
        n += 1
    tmp = dst.with_suffix(".tmp")
    _copy(src, tmp)
    ok, info = verify(tmp)
    if not ok:
        tmp.unlink()
        raise SystemExit("백업 검증 실패: %s" % info)
    os.replace(tmp, dst)
    if keep:
        olds = sorted(out_dir.glob(PREFIX + "*.sqlite3"))
        for p in olds[:-keep] if len(olds) > keep else []:
            p.unlink()
    return dst, info


SEQ_JUMP = 1000000      # 옛 DB 없이 복원할 때 seq 를 띄우는 폭


def server_lock_path(db):
    """서버(`python3 -m server.app`)가 떠 있는 동안 쥐는 잠금 파일."""
    return pathlib.Path(str(db) + ".server.lock")


def server_running(db):
    """그 DB 로 서버가 떠 있나 — 서버가 쥔 flock 으로 본다(쉬는 순간에도 정확하다)."""
    p = server_lock_path(db)
    if not p.exists():
        return False
    try:
        import fcntl
    except ImportError:            # Windows — 서버는 macOS 에서 돈다. 잠금 확인 없이 SQLite 검사만
        return False
    with open(p, "a+") as fh:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    return False


def _shm_held(shm):
    """다른 프로세스의 SQLite 연결이 `-shm` 을 쥐고 있나. 연결은 열려 있는 동안 shm 128번째 바이트(DMS)에
    읽기 잠금을 둔다 — 배타 잠금이 안 잡히면 누가 연 것이다. True/False, 알 수 없으면(Windows) None.
    SIGKILL 로 죽은 서버가 남긴 `-shm` 은 아무도 안 쥐므로 False → 복원을 막지 않는다."""
    try:
        import fcntl
    except ImportError:
        return None
    try:
        fd = os.open(str(shm), os.O_RDWR)
    except OSError:
        return None
    try:
        try:
            fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 128)
        except OSError:
            return True
        fcntl.lockf(fd, fcntl.LOCK_UN, 1, 128)
        return False
    finally:
        os.close(fd)


def _in_use(db):
    """서버가 떠 있으면 True.

    1) 서버가 쥔 `<db>.server.lock` flock 이 있으면 그것을 믿는다(쉬는 순간에도 정확 — 통합 F).
    2) 아니면 `-shm` 을 누가 쥐고 있나(세션 A): WAL 에서는 BEGIN EXCLUSIVE 가 읽는 쪽을 못 막는다. SIGKILL 로 죽은
       서버가 남긴 `-shm` 은 아무도 안 쥐므로 막지 않는다."""
    if server_lock_path(db).exists() and server_running(db):
        return True
    shm = pathlib.Path(str(db) + "-shm")
    if shm.exists():
        held = _shm_held(shm)
        if held is None or held:
            return True
    try:
        c = sqlite3.connect(str(db), timeout=0.2)
        try:
            c.execute("BEGIN EXCLUSIVE")
            c.execute("ROLLBACK")
        finally:
            c.close()
        return False
    except sqlite3.OperationalError:
        return True


def _seq_high(path):
    """그 DB 가 이제껏 내준 가장 큰 편지 seq(sqlite_sequence). 읽을 수 없으면 0."""
    try:
        c = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
        try:
            r = c.execute("SELECT seq FROM sqlite_sequence WHERE name = 'letters'").fetchone()
            m = c.execute("SELECT COALESCE(MAX(seq), 0) FROM letters").fetchone()[0]
            return max(r[0] if r else 0, m)
        finally:
            c.close()
    except sqlite3.DatabaseError:
        return 0


def _raise_seq_floor(db, floor):
    """복원한 DB 의 다음 seq 를 floor 뒤로 민다. 커서가 뒤로 가지 않게."""
    c = sqlite3.connect(str(db))
    try:
        cur = _seq_high(db)
        if floor > cur:
            c.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = 'letters'", (floor,))
            if c.total_changes == 0:
                c.execute("INSERT INTO sqlite_sequence(name, seq) VALUES ('letters', ?)", (floor,))
            c.commit()
    finally:
        c.close()


def restore(src, db=None, force=False, seq_floor=None):
    src = pathlib.Path(src)
    ok, info = verify(src)
    if not ok:
        raise SystemExit("복원할 파일이 온전하지 않다: %s" % info)
    target = _db_path(db)
    target.parent.mkdir(parents=True, exist_ok=True)
    saved = None
    if target.exists():
        if not force and _in_use(target):
            raise SystemExit("DB 를 다른 프로세스가 쓰고 있다 — 서버를 멈추고 다시 하라(--force 로 무시)")
        stamp = datetime.datetime.now(KST).strftime("%y%m%d-%H%M%S")
        saved = target.with_name(target.name + ".before-restore-" + stamp)
        _copy(target, saved)
    # 장애 훈련(tests/drills backup_restore): 복원하면 seq 가 백업 시점으로 돌아가, 그 뒤 새 편지가
    # **감시들이 이미 지나간 seq** 를 다시 받는다 → since=<커서> 로는 영영 안 보인다(누락).
    # 지금 DB 가 내준 가장 큰 seq(또는 --seq-floor) 뒤에서 이어 매긴다.
    floor = max(_seq_high(saved) if saved else 0, seq_floor or 0)
    if not saved and seq_floor is None:
        # 옛 DB 를 잃었다 — 감시들이 어디까지 갔는지 모른다. 백업의 seq 에서 이어 매기면 그 사이 번호가
        # 감시 커서 이하라 새 편지를 조용히 놓친다(통합 F 2라운드 장애 훈련). 크게 띄운다(커서 건너뜀은 무해).
        floor = _seq_high(src) + SEQ_JUMP
        print("ℹ️ 이전 DB 가 없어 다음 편지 번호를 %d 뒤로 띄운다(--seq-floor 로 정할 수 있다)" % floor)
    tmp = target.with_name(target.name + ".restore-tmp")
    if tmp.exists():
        tmp.unlink()
    _copy(src, tmp)
    for suffix in ("-wal", "-shm"):
        p = pathlib.Path(str(target) + suffix)
        if p.exists():
            p.unlink()
    os.replace(tmp, target)
    if floor:
        _raise_seq_floor(target, floor)
    ok2, info2 = verify(target)
    if not ok2:
        raise SystemExit("복원 후 검증 실패: %s (이전 DB: %s)" % (info2, saved))
    return target, saved, info2


def main(argv=None):
    ap = argparse.ArgumentParser(description="board-mail 백업·복원")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("backup")
    p.add_argument("--db")
    p.add_argument("--dir")
    p.add_argument("--keep", type=int, default=None, help="최근 N 개만 남긴다")
    p = sub.add_parser("verify")
    p.add_argument("file")
    p = sub.add_parser("restore")
    p.add_argument("file")
    p.add_argument("--db")
    p.add_argument("--force", action="store_true")
    p.add_argument("--seq-floor", type=int, default=None,
                   help="다음 편지 seq 를 이 값 뒤로(옛 DB 를 잃었을 때 감시들이 본 가장 큰 커서)")
    p = sub.add_parser("list")
    p.add_argument("--dir")
    a = ap.parse_args(argv)

    if a.cmd == "backup":
        dst, info = backup(a.db, a.dir, a.keep)
        print("백업: %s  편지 %d · 확인 %d · 커서 %d"
              % (dst, info["letters"], info["acks"], info["cursor"]))
    elif a.cmd == "verify":
        ok, info = verify(a.file)
        print(("정상 " if ok else "이상 ") + str(info))
        return 0 if ok else 1
    elif a.cmd == "restore":
        target, saved, info = restore(a.file, a.db, a.force, a.seq_floor)
        print("복원: %s ← %s  편지 %d · 커서 %d" % (target, a.file, info["letters"], info["cursor"]))
        if saved:
            print("이전 DB 보관: %s" % saved)
    elif a.cmd == "list":
        d = pathlib.Path(a.dir or DEFAULT_DIR)
        for p in sorted(d.glob(PREFIX + "*.sqlite3")):
            ok, info = verify(p)
            print("%s  %s  %s" % (p.name, "정상" if ok else "이상", info))
    return 0


if __name__ == "__main__":
    sys.exit(main())
