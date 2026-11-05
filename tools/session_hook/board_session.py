#!/usr/bin/env python3
"""Claude Code 세션용 게시판 감시 래퍼 + 훅 (세션 H) — 감시를 「하나만, 늘」 걸어 두게 한다.

감시(`client/board_watch.py`)는 새 편지가 오면 **끝나면서** 세션을 깨운다. 그래서 처리 뒤
다시 걸어야(재장전) 다음 편지에 깬다. 이 래퍼는 그 고리를 기계가 지키게 한다.

  watch <주소> [board_watch 옵션…]   run_in_background 로 건다. 같은 주소 감시가 이미 돌면 아무것도
                                     안 하고 끝낸다(이중 감시·이중 깨움 방지). 끝날 때 재장전 명령을 찍는다.
  status <주소>                      감시 중이면 0, 아니면 1.
  hook-start                         Claude Code SessionStart 훅 — 감시를 걸라는 안내를 문맥에 넣는다.
  hook-stop                          Claude Code Stop 훅 — 감시가 꺼져 있으면 응답을 끝내지 못하게 막고
                                     (decision: block) 재장전 명령을 알려 준다 → 「자동 재장전」.

주소 찾기(훅·watch 생략 시): $BOARD_MAIL_ADDR > 작업 폴더의 `.board-mail-address` 첫 줄.
주소가 없으면 훅은 아무것도 하지 않는다(게시판을 안 쓰는 세션).

board_watch 위치: $BOARD_WATCH (파일 경로) > 이 저장소의 client/board_watch.py.
상태: <설정폴더>/session/<주소url>.json · .pid   (설정폴더 = $BOARD_MAIL_HOME 또는 ~/.config/board-mail)

종료 코드(watch): board_watch 의 코드 그대로(0 새 편지·폴백 깨움, 2 토큰·인증 문제),
                  이미 감시 중이면 0 + 「이미 감시 중」 한 줄.
"""
import json
import os
import pathlib
import signal
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parents[1]
ME = pathlib.Path(__file__).resolve()


def config_dir():
    return pathlib.Path(os.environ.get("BOARD_MAIL_HOME")
                        or (pathlib.Path.home() / ".config" / "board-mail"))


def addr_url(a):
    return a.replace(":", "__", 1)


def paths(addr):
    d = config_dir() / "session"
    return d / (addr_url(addr) + ".pid"), d / (addr_url(addr) + ".json")


def pid_alive(pid):
    if pid <= 0:
        return False
    if os.name == "nt":                      # os.kill(pid, 0) 는 Windows 에서 프로세스를 죽인다
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return code.value == 259             # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def watcher_pid(addr):
    """살아 있는 래퍼 감시의 pid, 없으면 None."""
    pidf, _ = paths(addr)
    try:
        pid = int(pidf.read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return None
    if not pid_alive(pid):
        return None
    if not is_our_process(pid):          # 래퍼가 SIGKILL 로 죽고 그 pid 를 다른 프로세스가 물려받은 경우
        return None
    return pid


def is_our_process(pid):
    """그 pid 가 정말 board_session.py watch 인가 (posix ps). 확인할 수 없으면 True(보수적으로 살아 있다고 본다)."""
    if os.name == "nt":
        return True
    try:
        r = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return True
    if r.returncode != 0:               # ps -p 가 그 pid 를 못 찾음 = 이미 없다
        return False
    cmd = r.stdout.strip()
    return "board_session.py" in cmd and " watch" in cmd


def raw_watcher(addr):
    """래퍼 없이 직접 건 board_watch.py <주소> 가 도는지 (posix ps). 못 보면 False."""
    if os.name == "nt":
        return False
    try:
        out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    for line in out.splitlines():
        parts = line.split()
        if len(parts) > 2 and any(p.endswith("board_watch.py") for p in parts) and addr in parts \
                and "--once" not in parts and int(parts[0]) != os.getpid():
            return True
    return False


def client_lock_held(addr):
    """client/board_watch.py 가 잡는 OS 파일 잠금(<설정>/state/<주소>.json.lock)이 잡혀 있나.
    프로세스가 죽으면 OS 가 풀므로 pid 재사용 문제가 없다 — 래퍼 없이 건 감시도, Windows 도 잡힌다."""
    lp = config_dir() / "state" / (addr_url(addr) + ".json.lock")
    if not lp.exists():
        return False
    try:
        fh = open(lp, "a+")
    except OSError:
        return False
    try:
        if os.name == "nt":
            import msvcrt
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                return True
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            return False
        import fcntl
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        return False
    finally:
        fh.close()


def is_watching(addr):
    return client_lock_held(addr) or watcher_pid(addr) is not None or raw_watcher(addr)


def save_state(addr, **kw):
    _, sf = paths(addr)
    sf.parent.mkdir(parents=True, exist_ok=True)
    try:
        st = json.loads(sf.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    st.update(kw, addr=addr, updated=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
    tmp = sf.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, sf)
    return st


def load_state(addr):
    try:
        return json.loads(paths(addr)[1].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def watch_cmd(addr, extra=()):
    return "%s %s watch %s%s" % (pathlib.Path(sys.executable).name if os.name == "nt" else "python3",
                                 _q(str(ME)), addr, "".join(" " + _q(x) for x in extra))


def _q(s):
    return s if s and all(c.isalnum() or c in "/._-:=@~" for c in s) else "'" + s.replace("'", "'\\''") + "'"


def find_board_watch():
    p = os.environ.get("BOARD_WATCH")
    if p:
        return pathlib.Path(p)
    return REPO / "client" / "board_watch.py"


def find_address(cwd=None):
    a = os.environ.get("BOARD_MAIL_ADDR", "").strip()
    if a:
        return a
    for d in [pathlib.Path(cwd or os.getcwd())] + list(pathlib.Path(cwd or os.getcwd()).parents):
        f = d / ".board-mail-address"
        if f.is_file():
            line = f.read_text(encoding="utf-8").strip().splitlines()
            return line[0].strip() if line else None
    return None


# --- watch ---------------------------------------------------------------------

def cmd_watch(addr, extra):
    pidf, _ = paths(addr)
    pidf.parent.mkdir(parents=True, exist_ok=True)
    other = watcher_pid(addr)
    if other and other != os.getpid():
        print("👀 %s 감시가 이미 돈다(pid %d) — 다시 걸 필요 없다. 이 출력은 새 편지가 아니다." % (addr, other))
        return 0
    bw = find_board_watch()
    if not bw.is_file():
        print("❌ board_watch.py 가 없다: %s ($BOARD_WATCH 로 지정)" % bw)
        return 2
    # pid 파일을 원자적으로 잡는다 — 동시에 두 개가 걸려도 하나만 산다
    tmp = pidf.with_name(pidf.name + ".%d" % os.getpid())
    tmp.write_text("%d\n" % os.getpid())
    try:
        os.link(str(tmp), str(pidf))
    except FileExistsError:
        other = watcher_pid(addr)
        if other:
            tmp.unlink()
            print("👀 %s 감시가 이미 돈다(pid %d) — 다시 걸 필요 없다. 이 출력은 새 편지가 아니다." % (addr, other))
            return 0
        os.replace(str(tmp), str(pidf))          # 죽은 감시가 남긴 파일 — 넘겨받는다
    except OSError:                              # 하드 링크를 못 쓰는 파일 시스템
        os.replace(str(tmp), str(pidf))
    else:
        tmp.unlink()

    save_state(addr, state="watching", pid=os.getpid(), since=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
    child = subprocess.Popen([sys.executable, str(bw), addr] + list(extra))

    def stop(signum, _frame):
        try:
            child.terminate()
        except OSError:
            pass
    for s in (signal.SIGTERM, signal.SIGINT) + ((signal.SIGHUP,) if hasattr(signal, "SIGHUP") else ()):
        try:
            signal.signal(s, stop)
        except (ValueError, OSError):
            pass
    try:
        rc = child.wait()
    finally:
        try:
            if pidf.read_text().split()[0] == str(os.getpid()):
                pidf.unlink()
        except (OSError, IndexError):
            pass
    if rc == 3:                                  # 클라이언트 잠금: 같은 주소 감시가 이미 있다(래퍼 밖에서 건 것)
        print("👀 %s 감시가 이미 돈다 — 다시 걸 필요 없다. 이 출력은 새 편지가 아니다." % addr)
        return 0
    state = {0: "woke", 2: "config_error"}.get(rc, "stopped")
    st = load_state(addr)
    save_state(addr, state=state, rc=rc, wakes=st.get("wakes", 0) + (rc == 0),
               last_exit=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
    if rc == 0:
        print("↻ 처리 뒤 재장전 (run_in_background):\n    %s" % watch_cmd(addr, extra))
    elif rc == 2:
        print("❌ 감시가 설정 문제로 끝났다(토큰·인증) — 재장전 전에 고쳐라.")
    return rc


# --- 훅 ------------------------------------------------------------------------

def read_hook_input():
    try:
        data = sys.stdin.read()
        return json.loads(data) if data.strip() else {}
    except (OSError, ValueError):
        return {}


def hook_start():
    inp = read_hook_input()
    addr = find_address(inp.get("cwd"))
    if not addr:
        return 0
    if is_watching(addr):
        msg = "게시판 감시(%s)가 이미 돈다. 새로 걸지 마라." % addr
    else:
        msg = ("이 세션의 게시판 주소는 %s 다. 지금 바로 run_in_background 로 감시를 걸어라:\n  %s\n"
               "감시가 끝나며 깨우면: board_inbox.py %s --read → 처리 → --ack <id> → 위 명령으로 재장전."
               " inbox_watch.py 는 같이 걸지 않는다." % (addr, watch_cmd(addr), addr))
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": msg}},
                     ensure_ascii=False))
    return 0


def hook_stop():
    inp = read_hook_input()
    if inp.get("stop_hook_active"):
        return 0                                   # 이미 한 번 막았다 — 무한 반복 방지
    addr = find_address(inp.get("cwd"))
    if not addr or is_watching(addr):
        return 0
    st = load_state(addr)
    if st.get("state") == "config_error":
        return 0                                   # 토큰 문제 — 재장전해도 바로 끝난다. 사람이 고칠 일
    reason = ("게시판 감시(%s)가 꺼져 있다. 끝내기 전에 run_in_background 로 다시 걸어라:\n  %s"
              % (addr, watch_cmd(addr)))
    if st.get("state") == "woke":
        reason = "새 편지로 깬 뒤 아직 재장전하지 않았다. 편지를 처리했으면 " + reason.split(". ", 1)[1]
    print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0 if argv else 2
    cmd, rest = argv[0], argv[1:]
    if cmd == "hook-start":
        return hook_start()
    if cmd == "hook-stop":
        return hook_stop()
    if cmd in ("watch", "status"):
        addr = rest[0] if rest and not rest[0].startswith("-") else find_address()
        extra = rest[1:] if rest and not rest[0].startswith("-") else rest
        if not addr:
            print("주소가 필요하다 (인자, $BOARD_MAIL_ADDR, 또는 .board-mail-address)")
            return 2
        if cmd == "status":
            pid = watcher_pid(addr)
            st = load_state(addr)
            if pid or client_lock_held(addr) or raw_watcher(addr):
                print("👀 %s 감시 중%s" % (addr, " (pid %d)" % pid if pid else " (래퍼 없이)"))
                return 0
            print("💤 %s 감시 없음 — 마지막: %s %s" % (addr, st.get("state", "-"), st.get("last_exit", "")))
            return 1
        return cmd_watch(addr, extra)
    print("모르는 명령: %s" % cmd)
    return 2


if __name__ == "__main__":
    sys.exit(main())
