#!/usr/bin/env python3
"""Deliver three agreed board-mail probes to one existing local Codex thread."""

import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
from pathlib import Path
from queue import Empty, Queue
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager

import board_common as bc
import board_reply
import board_send


ADDRESS = "proj:p41@dev1"
SENDER = "role:lead"
PROBE_ID = re.compile(r"[A-Za-z0-9_-]{1,96}", re.ASCII)
RESPONSE = "게시판 시험 편지를 수신했습니다."


class BridgeError(Exception):
    pass


class AppServer:
    def __init__(self, proc, thread_id):
        self.proc = proc
        self.thread_id = thread_id
        self.messages = Queue()
        self.sequence = 0
        self.usage = {}
        self.completed = {}
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        try:
            for line in self.proc.stdout:
                self.messages.put(json.loads(line))
        except (OSError, ValueError) as error:
            self.messages.put(error)
        finally:
            self.messages.put(None)

    def send(self, message):
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def receive(self, deadline):
        try:
            message = self.messages.get(timeout=max(0, deadline - time.monotonic()))
        except Empty as error:
            raise BridgeError("app-server 응답 시간 초과") from error
        if message is None or isinstance(message, Exception):
            raise BridgeError(f"app-server 연결 종료: {message}")
        method = message.get("method")
        if method and "id" in message:
            self.send({"id": message["id"], "error": {"code": -32601, "message": "Bridge does not accept server requests"}})
        params = message.get("params") or {}
        if params.get("threadId") == self.thread_id:
            if method == "thread/tokenUsage/updated":
                self.usage[params["turnId"]] = params["tokenUsage"]
            elif method == "turn/completed":
                turn = params["turn"]
                self.completed[turn["id"]] = turn
        return message

    def request(self, method, params):
        self.sequence += 1
        request_id = self.sequence
        self.send({"id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + 20
        while True:
            message = self.receive(deadline)
            if message.get("id") == request_id and "method" not in message:
                if "error" in message:
                    raise BridgeError(f"{method}: {message['error']}")
                return message["result"]

    def initialize(self):
        self.request("initialize", {"clientInfo": {"name": "board-mail-codex-bridge", "version": "0.1.0"}})
        self.send({"method": "initialized"})
        self.request("thread/resume", {
            "threadId": self.thread_id, "excludeTurns": True,
            "sandbox": "read-only", "approvalPolicy": "never",
        })

    def turns(self):
        return self.request("thread/read", {
            "threadId": self.thread_id, "includeTurns": True,
        })["thread"]["turns"]

    def start(self, prompt, delivery_id):
        return self.request("turn/start", {
            "threadId": self.thread_id,
            "clientUserMessageId": delivery_id,
            "input": [{"type": "text", "text": prompt}],
            "sandboxPolicy": {"type": "readOnly", "networkAccess": False},
            "approvalPolicy": "never",
        })["turn"]

    def wait(self, turn, timeout):
        deadline = time.monotonic() + timeout
        if turn["status"] == "inProgress":
            while turn["id"] not in self.completed:
                self.receive(deadline)
            return self.completed[turn["id"]]
        return turn


@contextmanager
def connect(args):
    command = [args.codex, "app-server", "proxy"]
    if args.socket:
        command.extend(["--sock", str(args.socket)])
    with subprocess.Popen(
        command,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
    ) as proc:
        try:
            server = AppServer(proc, args.thread_id)
            server.initialize()
            yield server
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()


def probe_prompt(lid):
    return (
        f"게시판 브리지 연결 시험. 편지 ID: {lid}\n"
        "이 ID의 수신 확인 문구를 이번 턴의 최종 답변으로 반환하세요. "
        "도구를 사용하거나 편지를 직접 보내지 마세요. "
        f"최종 답변은 다음 한 줄만 출력하세요.\n{RESPONSE}"
    )


def find_turn(turns, delivery_id, prompt):
    matches = [
        turn for turn in turns
        if any(
            item.get("type") == "userMessage"
            and (item.get("clientId") == delivery_id or any(
                part.get("type") == "text" and part.get("text") == prompt
                for part in item.get("content", [])
            ))
            for item in turn.get("items", [])
        )
    ]
    if len(matches) > 1:
        raise BridgeError("같은 편지에 해당하는 Codex 턴이 여러 개 있습니다")
    return matches[0] if matches else None


def record_usage(path, thread_id, lid, turn_id, usage):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        with path.open(encoding="utf-8") as previous:
            if any(json.loads(line)["turn_id"] == turn_id for line in previous):
                return
    row = {
        "at": datetime.now(timezone.utc).isoformat(), "thread_id": thread_id,
        "letter_id": lid, "turn_id": turn_id, "usage": usage,
    }
    with path.open("a", encoding="utf-8") as output:
        output.write(json.dumps(row, ensure_ascii=False) + "\n")


def deliver(args, client, journal, original, app):
    lid = original["id"]
    reply_id = "codex-bridge-reply-" + hashlib.sha256(lid.encode()).hexdigest()[:32]
    delivery_id = str(uuid.uuid5(uuid.UUID(args.thread_id), lid))
    prompt = probe_prompt(lid)
    turns = app.turns()
    turn = find_turn(turns, delivery_id, prompt)
    if turn is None:
        if journal.execute("SELECT 1 FROM dispatch WHERE id = ?", (delivery_id,)).fetchone():
            raise BridgeError(f"{lid}: 이전 발송 결과 불명, 스레드 확인 필요")
        if any(entry["status"] == "inProgress" for entry in turns):
            return
        with journal:
            journal.execute("INSERT INTO dispatch VALUES (?)", (delivery_id,))
        turn = app.start(prompt, delivery_id)
        print(f"{lid}: 턴 시작 {turn['id']}", flush=True)
    completed = app.wait(turn, args.turn_timeout)
    if completed["status"] != "completed":
        raise BridgeError(f"{lid}: 턴 종료 상태 {completed['status']}")
    turn_id = completed["id"]
    # Completion events may omit items. Verify the persisted turn before sending.
    saved = next((item for item in app.turns() if item["id"] == turn_id), {})
    answers = [item["text"] for item in saved.get("items", []) if item["type"] == "agentMessage"]
    if not answers or answers[-1].strip() != RESPONSE:
        raise BridgeError(f"{lid}: 합의된 확인 응답이 없습니다")
    record_usage(args.usage_log, args.thread_id, lid, turn_id, app.usage.get(turn_id))
    md, _, _, _ = board_reply.compose(
        ADDRESS, {"id": lid, "from": SENDER}, RESPONSE,
        subject="Codex 브리지 시험 회신", lid=reply_id,
    )
    reply, _, _ = board_send.build(md)
    client.post(reply)
    client.ack(lid)
    print(f"{lid}: 회신·ack 완료", flush=True)


def sweep(args, client, journal):
    letters, _ = client.all_letters(ADDRESS)
    for entry in letters:
        lid = entry.get("id")
        if lid not in args.probe_id:
            continue
        result = client.letter(lid)
        original = result.get("letter", result)
        if original.get("id") != lid or original.get("from") != SENDER or ADDRESS not in bc.as_list(original.get("to")):
            continue
        print(f"{lid}: 수신", flush=True)
        try:
            with connect(args) as app:
                deliver(args, client, journal, original, app)
        except (BridgeError, OSError, bc.ApiError, bc.Unreachable) as error:
            print(f"{lid}: {error}", file=sys.stderr, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--thread-id", required=True, type=lambda value: str(uuid.UUID(value)))
    parser.add_argument("--probe-id", required=True, action="append")
    parser.add_argument("--codex", default=shutil.which("codex"))
    parser.add_argument("--socket", type=Path, help="시험용 app-server Unix 소켓")
    parser.add_argument("--server")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--turn-timeout", type=int, default=120)
    parser.add_argument("--usage-log", type=Path, default=Path.home() / "Library/Logs/board-mail/codex-bridge-usage.jsonl")
    args = parser.parse_args()
    if not args.codex or args.turn_timeout < 1:
        parser.error("Codex 실행 파일과 양수 시간 제한이 필요합니다")
    if len(args.probe_id) != 3 or len(set(args.probe_id)) != 3 or not all(PROBE_ID.fullmatch(lid) for lid in args.probe_id):
        parser.error("서로 다른 시험 편지 ID 3개가 필요합니다")
    token = bc.token_for(ADDRESS, None)
    if not token:
        parser.error("게시판 토큰 없음")
    client = bc.Client(args.server, token)
    args.usage_log = args.usage_log.expanduser()
    state = Path(bc.config_dir()) / "state"
    state.mkdir(parents=True, exist_ok=True)
    with (state / "codex-bridge.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("Codex 브리지 시험이 이미 실행 중입니다")
        with sqlite3.connect(state / "codex-bridge.sqlite3") as journal:
            journal.execute("CREATE TABLE IF NOT EXISTS dispatch (id TEXT PRIMARY KEY)")
            while True:
                try:
                    sweep(args, client, journal)
                except (bc.ApiError, bc.Unreachable) as error:
                    print(f"게시판 조회 실패: {error}", file=sys.stderr, flush=True)
                if args.once:
                    return
                time.sleep(5)


if __name__ == "__main__":
    main()
