#!/usr/bin/env python3
"""Resident board-mail staff bridge using Antigravity ACP."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
from queue import Empty, Queue
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import uuid

import board_common as bc
from codex_bridge import (
    ADDRESS_PATTERN, BOARD_ID, MAX_WORKERS, USAGE_LOCK, BridgeError,
    RosterSenders, absolute_directory, configured_time, is_allowed,
    letter_snapshot, record_usage, staff_delivery, staff_prompt,
)


def reply_command(path):
    import shlex

    tool = Path(__file__).with_name("board_send.py").resolve()
    return f"python3 {shlex.quote(str(tool))} {shlex.quote(str(path))} --no-ring"


def permission_policy(tool, cwd, roots, command):
    """Return whether the requested operation fits the route's policy."""
    kind = tool.get("kind")
    if kind in ("read", "search", "fetch", "think"):
        return True
    args = tool.get("args") or {}
    if kind == "execute":
        # 실측: agy 는 args 에 {"CommandLine": ..., "WaitMsBeforeAsync": ..., "toolSummary": ...} 를 보낸다.
        return (isinstance(args, dict) and bool(command)
                and str(args.get("CommandLine", "")).strip() == command
                and set(args) <= {"CommandLine", "WaitMsBeforeAsync", "toolSummary", "Cwd"})
    if kind != "edit":
        return False

    paths = []

    def collect(value, key=""):
        if isinstance(value, dict):
            for name, item in value.items():
                collect(item, name)
        elif isinstance(value, list):
            for item in value:
                collect(item, key)
        elif isinstance(value, str):
            if ("path" in key.lower() or "file" in key.lower()
                    or key.lower() in ("source", "destination", "target", "cwd")
                    or value.startswith(("/", "~", ".")) or "/" in value):
                paths.append(value)

    for location in tool.get("locations") or []:
        if not isinstance(location, dict) or not isinstance(location.get("path"), str):
            return False
        paths.append(location["path"])
    collect(args)
    boundaries = [os.path.realpath(root) for root in [cwd] + list(roots)]
    for path in paths:
        if not path or "\x00" in path or "://" in path:
            return False
        resolved = os.path.realpath(os.path.join(cwd, os.path.expanduser(path)))
        if not any(os.path.commonpath([root, resolved]) == root for root in boundaries):
            return False
    return bool(paths)


class RetryablePrompt(BridgeError):
    pass


class ACP:
    def __init__(self, args):
        self.args = args
        self.proc = None
        self.session_id = None
        self.command = None
        self.failed = False

    def close(self):
        proc, self.proc = self.proc, None
        self.session_id = None
        self.command = None
        if proc is not None:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            proc.stdin.close()
            proc.stdout.close()

    @staticmethod
    def read(proc, messages):
        try:
            for line in proc.stdout:
                messages.put(json.loads(line))
        except (OSError, ValueError) as error:
            messages.put(error)
        finally:
            messages.put(None)

    def send(self, message):
        self.proc.stdin.write(json.dumps(dict(message, jsonrpc="2.0")) + "\n")
        self.proc.stdin.flush()

    def server_request(self, message):
        params = message.get("params") or {}
        response = {"id": message["id"]}
        if message["method"] == "session/request_permission":
            allowed = (self.command is not None and params.get("sessionId") == self.session_id
                       and permission_policy(params.get("toolCall") or {}, self.args.workspace.cwd,
                                             self.args.workspace.roots, self.command))
            prefix = "allow" if allowed else "reject"
            options = [o for o in params.get("options", []) if o.get("kind", "").startswith(prefix)]
            option = next((o for o in options if o["kind"] == prefix + "_once"), options[0] if options else None)
            if not allowed or option is None:
                print("ACP 권한 요청 거절", file=sys.stderr, flush=True)
            outcome = {"outcome": "selected", "optionId": option["optionId"]} if option else {"outcome": "cancelled"}
            response["result"] = {"outcome": outcome}
        else:
            response["error"] = {"code": -32601, "message": "Method not found"}
        self.send(response)

    def request(self, method, params, timeout=20):
        self.sequence += 1
        request_id = self.sequence
        self.send({"id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        started = False
        while True:
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise Empty
                message = self.messages.get(timeout=remaining)
            except Empty:
                if method == "session/prompt":
                    self.send({"method": "session/cancel", "params": {"sessionId": self.session_id}})
                raise BridgeError(f"{method}: 응답 시간 초과")
            if message is None or isinstance(message, Exception):
                raise BridgeError("ACP 연결 종료")
            if "method" in message:
                if method == "session/prompt":
                    started = True
                if "id" in message:
                    self.server_request(message)
                continue
            if message.get("id") != request_id:
                continue
            if "error" in message:
                error = message["error"]
                if method == "session/prompt" and not started:
                    detail = str(error.get("message", "")).lower()
                    if any(s in detail for s in ("busy", "already in progress", "already active",
                                                      "already running", "another prompt", "concurrent",
                                                      "session is in use", "session locked")):
                        raise RetryablePrompt("대화 사용 중")
                raise BridgeError(f"{method}: ACP 오류 {error.get('code')}")
            return message["result"]

    def connect(self, journal):
        if self.proc is not None and self.proc.poll() is None:
            return
        self.close()
        self.proc = subprocess.Popen(
            [self.args.agy, "acp"], cwd=self.args.workspace.cwd,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
            env=dict(os.environ, BOARD_URL=bc.server_url(self.args.server)),
        )
        self.messages = Queue()
        self.sequence = 0
        threading.Thread(target=self.read, args=(self.proc, self.messages), daemon=True).start()
        try:
            self.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}})
            saved = journal.execute("SELECT session_id FROM sessions WHERE address = ?", (self.args.address,)).fetchone()
            session = self.args.conversation_id or (saved[0] if saved else None)
            params = {"cwd": self.args.workspace.cwd, "mcpServers": []}
            if session:
                self.request("session/load", dict(params, sessionId=session))
            else:
                session = self.request("session/new", params)["sessionId"]
            if not isinstance(session, str) or not session:
                raise BridgeError("ACP sessionId 누락")
            with journal:
                journal.execute("INSERT INTO sessions(address, session_id) VALUES (?, ?) "
                                "ON CONFLICT(address) DO UPDATE SET session_id=excluded.session_id",
                                (self.args.address, session))
            self.session_id = session
        except BaseException:
            self.failed = True
            self.close()
            raise

    def prompt(self, prompt, command):
        self.command = command
        try:
            return self.request("session/prompt", {
                "sessionId": self.session_id, "prompt": [{"type": "text", "text": prompt}],
            }, self.args.turn_timeout)
        except (BridgeError, OSError, ValueError, KeyError, TypeError):
            self.failed = True
            self.close()
            raise
        finally:
            self.command = None


def deliver(args, client, journal, original, app):
    lid = original["id"]
    reply_id = "gemini-bridge-reply-" + hashlib.sha256(lid.encode()).hexdigest()[:32]
    if staff_delivery(args, client, original, reply_id):
        client.ack(lid)
        return
    if journal.execute("SELECT 1 FROM dispatch WHERE id = ?", (lid,)).fetchone():
        raise BridgeError(f"{lid}: 이전 발송 결과 불명")
    app.connect(journal)
    prompt = staff_prompt(args, original, reply_id).replace(
        f"python3 {Path(__file__).with_name('board_send.py').resolve()} <회신 파일> --no-ring",
        reply_command(args.reply_file))
    with journal:
        journal.execute("INSERT INTO dispatch VALUES (?)", (lid,))
    try:
        result = app.prompt(prompt, reply_command(args.reply_file))
    except RetryablePrompt:
        with journal:
            journal.execute("DELETE FROM dispatch WHERE id = ?", (lid,))
        raise
    with USAGE_LOCK:
        record_usage(args.usage_log, app.session_id, lid, reply_id, result.get("usage"))
    if result.get("stopReason") != "end_turn":
        raise BridgeError(f"{lid}: 턴 종료 상태 {result.get('stopReason')}")
    if not staff_delivery(args, client, original, reply_id):
        raise BridgeError(f"{lid}: 직원의 게시판 회신이 확인되지 않았습니다")
    client.ack(lid)
    print(f"{lid}: 직원 회신 검증·ack 완료", flush=True)


def sweep(args, client, journal, app):
    app.failed = False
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
            with tempfile.TemporaryDirectory(prefix=".gemini-bridge-", dir=args.workspace.cwd) as folder:
                args.reply_file = Path(folder) / "reply.md"
                with letter_snapshot(args.snapshot, original):
                    deliver(args, client, journal, original, app)
        except (BridgeError, OSError, bc.ApiError, bc.Unreachable) as error:
            print(f"{lid}: {error}", file=sys.stderr, flush=True)
            if app.failed:
                break


def read_config(path, state, roster=None):
    data = json.loads(path.read_text(encoding="utf-8"))
    maximum = data.get("max_workers", 2)
    timeout = data.get("turn_timeout", 900)
    if type(maximum) is not int or not 1 <= maximum <= MAX_WORKERS:
        raise ValueError("max_workers 범위 오류")
    if type(timeout) is not int or timeout < 1:
        raise ValueError("turn_timeout은 양의 정수여야 합니다")
    agy = Path(data.get("agy", "/opt/homebrew/bin/agy")).expanduser()
    if not agy.is_absolute() or not agy.is_file() or not os.access(agy, os.X_OK):
        raise ValueError("실행 가능한 agy 절대 경로가 필요합니다")
    rows = data["routes"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("routes에는 한 개 이상의 주소가 필요합니다")
    routes, sessions = {}, set()
    for row in rows:
        address = row["address"]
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
        roots = row.get("writable_roots", [])
        if not isinstance(roots, list):
            raise ValueError("writable_roots는 경로 목록이어야 합니다")
        identity = hashlib.sha256(address.encode()).hexdigest()[:32]
        routes[address] = SimpleNamespace(
            address=address, conversation_id=session, senders=frozenset(senders), use_roster=use_roster,
            active_since=configured_time(row["active_since"]),
            workspace=SimpleNamespace(cwd=cwd, roots=[absolute_directory(p) for p in roots]),
            snapshot=state / f"gemini-bridge-letter-{identity}.md",
            agy=str(agy), server=data.get("server"), turn_timeout=timeout,
            usage_log=Path(data.get("usage_log", Path.home() / "Library/Logs/board-mail/gemini-bridge-usage.jsonl")).expanduser(),
        )
    return maximum, routes


def run_route(args, state, app):
    token = bc.token_for(args.address, None)
    if not token:
        raise BridgeError("게시판 주소 토큰 없음")
    args.snapshot.unlink(missing_ok=True)
    with closing(sqlite3.connect(state / "gemini-bridge.sqlite3", timeout=20)) as journal:
        journal.execute("CREATE TABLE IF NOT EXISTS dispatch (id TEXT PRIMARY KEY)")
        journal.execute("CREATE TABLE IF NOT EXISTS sessions (address TEXT PRIMARY KEY, session_id TEXT NOT NULL UNIQUE)")
        sweep(args, bc.Client(args.server, token), journal, app)


def run_config(path, state, once, interval=10):
    apps, active = {}, {}
    version = None
    roster = RosterSenders()
    queue = []
    ready_at = {}
    roster_at = 0
    try:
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
                            apps[address].close()
                try:
                    new_version = path.stat().st_mtime_ns
                    if new_version != version:
                        if active:
                            time.sleep(0.2)
                            continue
                        maximum, routes = read_config(path, state, roster)
                        for app in apps.values():
                            app.close()
                        apps = {address: ACP(route) for address, route in routes.items()}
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
                    active[address] = workers.submit(run_route, route, state, apps[address])
                    if not once:
                        queue.append(address)
                if once and not queue and not active:
                    return
                time.sleep(0.2)
    finally:
        for app in apps.values():
            app.close()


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
    with (state / "gemini-bridge.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("Gemini 브리지가 이미 실행 중입니다")
        run_config(path, state, args.once, args.interval)


if __name__ == "__main__":
    main()
