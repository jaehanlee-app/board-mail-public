#!/usr/bin/env python3
"""Resident board-mail staff bridge using the Grok headless CLI."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import uuid
from datetime import datetime, timezone

import board_common as bc
from codex_bridge import (
    ADDRESS_PATTERN, BOARD_ID, MAX_WORKERS, USAGE_LOCK, BridgeError,
    RosterSenders, absolute_directory, configured_time, is_allowed,
    letter_snapshot, staff_delivery, staff_prompt,
)


def reply_command(path):
    import shlex

    tool = Path(__file__).with_name("board_send.py").resolve()
    return f"python3 {shlex.quote(str(tool))} {shlex.quote(str(path))} --no-ring"


def save_session(journal, address, session):
    with journal:
        journal.execute("INSERT INTO sessions(address, session_id) VALUES (?, ?) "
                        "ON CONFLICT(address) DO UPDATE SET session_id=excluded.session_id",
                        (address, session))


def record_usage(path, session, lid, reply_id, usage):
    with USAGE_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as output:
            output.write(json.dumps({
                "at": datetime.now(timezone.utc).isoformat(), "session_id": session,
                "letter_id": lid, "reply_id": reply_id, "usage": usage,
            }, ensure_ascii=False) + "\n")


def deliver(args, client, journal, original):
    lid = original["id"]
    reply_id = "grok-bridge-reply-" + hashlib.sha256(lid.encode()).hexdigest()[:32]
    if staff_delivery(args, client, original, reply_id):
        client.ack(lid)
        return
    if journal.execute("SELECT 1 FROM dispatch WHERE id = ?", (lid,)).fetchone():
        raise BridgeError(f"{lid}: 이전 발송 결과 불명")
    saved = journal.execute("SELECT session_id FROM sessions WHERE address = ?", (args.address,)).fetchone()
    session = args.session_id or (saved[0] if saved else None)
    if session:
        save_session(journal, args.address, session)
    prompt = staff_prompt(args, original, reply_id).replace(
        f"python3 {Path(__file__).with_name('board_send.py').resolve()} <회신 파일> --no-ring",
        reply_command(args.reply_file))
    prompt_file = args.snapshot.parent / "prompt.md"
    prompt_file.write_text(prompt, encoding="utf-8")
    command = [args.grok]
    if session:
        command.extend(["-r", session])
    # 실측(261220): --prompt-file 단독(-p 없이)으로 헤드리스 단발 실행이 된다.
    command.extend(["--cwd", args.workspace.cwd, "--permission-mode", args.permission_mode,
                    "--output-format", "json", "--prompt-file", str(prompt_file)])
    for rule in args.allow:
        command.extend(["--allow", rule])
    with journal:
        journal.execute("INSERT INTO dispatch VALUES (?)", (lid,))
    try:
        result = subprocess.run(command, cwd=args.workspace.cwd,
                                env=dict(os.environ, BOARD_URL=bc.server_url(args.server)),
                                stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                                timeout=args.turn_timeout, check=True)
    except subprocess.TimeoutExpired:
        raise BridgeError("Grok 응답 시간 초과") from None
    except (subprocess.CalledProcessError, UnicodeError):
        raise BridgeError("Grok 실행 또는 출력 오류") from None
    try:
        response = json.loads(result.stdout)
        if not isinstance(response, dict):
            raise ValueError
        returned_session = response["sessionId"]
        if not isinstance(returned_session, str) or not returned_session:
            raise ValueError
    except (ValueError, KeyError):
        raise BridgeError("Grok JSON 응답 또는 sessionId 오류") from None
    if session and returned_session != session:
        raise BridgeError("Grok sessionId 불일치")
    save_session(journal, args.address, returned_session)
    record_usage(args.usage_log, returned_session, lid, reply_id, response.get("usage"))
    if response.get("stopReason") != "end_turn":
        raise BridgeError("Grok 턴 종료 상태 오류")
    if not staff_delivery(args, client, original, reply_id):
        raise BridgeError(f"{lid}: 직원의 게시판 회신이 확인되지 않았습니다")
    client.ack(lid)
    print(f"{lid}: 직원 회신 검증·ack 완료", flush=True)


def sweep(args, client, journal):
    letters, _ = client.all_letters(args.address)
    for entry in letters:
        lid = entry.get("id")
        if not isinstance(lid, str) or not BOARD_ID.fullmatch(lid):
            continue
        try:
            result = client.letter(lid)
            original = result.get("letter", result)
            if original.get("id") != lid or not is_allowed(args, original):
                continue
            with tempfile.TemporaryDirectory(prefix=".grok-bridge-", dir=args.workspace.cwd) as folder:
                route = SimpleNamespace(**vars(args), snapshot=Path(folder) / "letter.md",
                                        reply_file=Path(folder) / "reply.md")
                with letter_snapshot(route.snapshot, original):
                    deliver(route, client, journal, original)
        except (BridgeError, OSError, sqlite3.Error, bc.ApiError, bc.Unreachable) as error:
            print(f"{lid}: {error}", file=sys.stderr, flush=True)


def read_config(path, state, roster=None):
    data = json.loads(path.read_text(encoding="utf-8"))
    maximum = data.get("max_workers", 2)
    timeout = data.get("turn_timeout", 600)
    if type(maximum) is not int or not 1 <= maximum <= MAX_WORKERS:
        raise ValueError("max_workers 범위 오류")
    if type(timeout) is not int or timeout < 1:
        raise ValueError("turn_timeout은 양의 정수여야 합니다")
    grok = Path(data.get("grok", "/Users/user/.grok/bin/grok")).expanduser()
    if not grok.is_absolute() or not grok.is_file() or not os.access(grok, os.X_OK):
        raise ValueError("실행 가능한 grok 절대 경로가 필요합니다")
    rows = data["routes"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("routes에는 한 개 이상의 주소가 필요합니다")
    routes, sessions = {}, set()
    for row in rows:
        address = row["address"]
        session = row.get("session_id")
        if session is None:
            session = row.get("conversation_id")
        if session is not None:
            session = str(uuid.UUID(session))
        if not ADDRESS_PATTERN.fullmatch(address) or address in routes or session in sessions:
            raise ValueError("주소와 대화 UUID는 유효하고 각각 유일해야 합니다")
        if session:
            sessions.add(session)
        senders = row["allowed_senders"]
        use_roster = senders == "roster"
        if use_roster:
            if roster is None:
                roster = RosterSenders()
            senders = roster.refresh()
        elif not isinstance(senders, list) or not senders or not all(ADDRESS_PATTERN.fullmatch(s) for s in senders):
            raise ValueError("allowed_senders에는 명시적인 직원 주소 목록이 필요합니다")
        cwd = absolute_directory(row["cwd"])
        mode = row.get("permission_mode", "acceptEdits")
        if mode not in ("default", "acceptEdits", "auto", "dontAsk", "bypassPermissions", "plan"):
            raise ValueError("permission_mode 오류")
        allow = row.get("allow", [])
        if not isinstance(allow, list) or not all(isinstance(rule, str) and rule and not rule.startswith("-") for rule in allow):
            raise ValueError("allow는 권한 규칙 목록이어야 합니다")
        routes[address] = SimpleNamespace(
            address=address, session_id=session, senders=frozenset(senders), use_roster=use_roster,
            active_since=configured_time(row["active_since"]),
            workspace=SimpleNamespace(cwd=cwd),
            permission_mode=mode, allow=allow,
            grok=str(grok), server=data.get("server"), turn_timeout=timeout,
            usage_log=Path(data.get("usage_log", Path.home() / "Library/Logs/board-mail/grok-bridge-usage.jsonl")).expanduser(),
        )
    return maximum, routes


def run_route(args, state):
    token = bc.token_for(args.address, None)
    if not token:
        raise BridgeError("게시판 주소 토큰 없음")
    with closing(sqlite3.connect(state / "grok-bridge.sqlite3", timeout=20)) as journal:
        journal.execute("CREATE TABLE IF NOT EXISTS dispatch (id TEXT PRIMARY KEY)")
        journal.execute("CREATE TABLE IF NOT EXISTS sessions (address TEXT PRIMARY KEY, session_id TEXT NOT NULL UNIQUE)")
        sweep(args, bc.Client(args.server, token), journal)


def run_config(path, state, once, interval=10):
    active = {}
    version = None
    roster = RosterSenders()
    ready_at = {}
    roster_at = 0
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as workers:
        while True:
            for address, future in list(active.items()):
                if future.done():
                    del active[address]
                    ready_at[address] = time.monotonic() + interval
                    try:
                        future.result()
                    except Exception as error:
                        print(f"{address}: {error}", file=sys.stderr, flush=True)
            try:
                new_version = path.stat().st_mtime_ns
                if new_version != version:
                    if active:
                        time.sleep(0.2)
                        continue
                    maximum, routes = read_config(path, state, roster)
                    queue = list(routes)
                    ready_at = {}
                    version = new_version
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
                if once:
                    raise
                print(f"설정 오류: {error}", file=sys.stderr, flush=True)
                time.sleep(interval)
                continue
            if time.monotonic() >= roster_at and any(route.use_roster for route in routes.values()):
                roster.refresh()
                roster_at = time.monotonic() + interval
            for _ in range(len(queue)):
                if len(active) >= maximum:
                    break
                address = queue.pop(0)
                if address in active or time.monotonic() < ready_at.get(address, 0):
                    queue.append(address)
                    continue
                route = routes[address]
                if route.use_roster:
                    route.senders = roster.senders
                active[address] = workers.submit(run_route, route, state)
                if not once:
                    queue.append(address)
            if once and not queue and not active:
                return
            time.sleep(0.2)


def main():
    import fcntl

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, default=10)
    args = parser.parse_args()
    if args.interval < 1:
        parser.error("--interval은 양의 정수여야 합니다")
    path = args.config.expanduser().resolve()
    state = path.parent / "state"
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (state / "grok-bridge.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("Grok 브리지가 이미 실행 중입니다")
        run_config(path, state, args.once, args.interval)


if __name__ == "__main__":
    main()
