#!/usr/bin/env python3
"""Resident board-mail staff bridge using Cursor Cloud Agents HTTP API."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
from http.client import HTTPException
import json
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import board_common as bc
import board_reply
import board_send
from codex_bridge import (
    ADDRESS_PATTERN, BOARD_ID, MAX_WORKERS, USAGE_LOCK, BridgeError,
    RosterSenders, absolute_directory, configured_time, is_allowed,
    letter_snapshot, staff_delivery,
)
# Gemini loads pty only inside PtyAgy.connect.
from gemini_bridge import reply_prompt, read_reply, STALE_AFTER


# 공개 베타의 실제 종료 상태 문자열은 실측 필요.
DONE_STATES = {"FINISHED", "COMPLETED", "SUCCEEDED", "DONE"}
FAIL_STATES = {"ERROR", "FAILED", "CANCELLED", "CANCELED", "EXPIRED", "STOPPED"}
BUSY_INTERVAL = 5
POLL_INTERVAL = 2


class AgentBusy(BridgeError):
    pass


class RequestFailed(BridgeError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_key(path):
    try:
        if path.stat().st_mode & 0o777 != 0o600:
            print("경고: API 키 파일 권한이 0600이 아닙니다", file=sys.stderr)
        key = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        raise BridgeError("API 키 파일 읽기 실패") from None
    if not key:
        raise BridgeError("API 키 파일이 비어 있습니다")
    return key


def agent_path(args):
    return "/v1/agents/" + args.agent_id


def request(args, method, path, body=None):
    key = read_key(args.api_key_file)
    # Python 3.9의 레거시 표준 라이브러리 검사 목록에 base64가 없어 지연 로딩한다.
    base64 = __import__("base64")
    auth = base64.b64encode((key + ":").encode()).decode("ascii")
    try:
        req = Request(args.api_base + path, method=method,
                      data=json.dumps(body).encode() if body is not None else None,
                      headers={"Authorization": "Basic " + auth, "Content-Type": "application/json"})
        with build_opener(NoRedirect()).open(req, timeout=30) as response:
            data = json.load(response)
    except HTTPError as error:
        with error:
            if error.code == 409:
                try:
                    payload = json.load(error)
                    code = payload.get("code", payload.get("error"))
                    if isinstance(code, dict):
                        code = code.get("code")
                    if code == "agent_busy":
                        raise AgentBusy("대화 사용 중") from None
                except (ValueError, OSError, HTTPException, AttributeError):
                    pass
            if error.code in (401, 403):
                raise RequestFailed("API 키 거부") from None
            raise RequestFailed(f"Cursor API HTTP {error.code}") from None
    except (URLError, OSError, HTTPException):
        raise RequestFailed("Cursor API 연결 오류") from None
    except (ValueError, TypeError):
        raise BridgeError("Cursor API 응답 형식 오류") from None
    if not isinstance(data, dict):
        raise BridgeError("Cursor API 응답 형식 오류")
    # Validate fields that can reach logs against the key used for this request,
    # even if the key file is rotated before the response is processed.
    for item in (data, data.get("run"), data.get("agent")):
        if isinstance(item, dict):
            for field in ("id", "status"):
                value = item.get(field)
                if isinstance(value, str) and (key in value or auth in value):
                    raise BridgeError("Cursor API 응답에 인증 정보 포함")
    return data


def status_of(args, data):
    status = data.get("status") if isinstance(data, dict) else None
    if not isinstance(status, str) or not status or read_key(args.api_key_file) in status:
        raise BridgeError("Cursor API 상태 오류")
    return status


def run_data(response):
    run = response.get("run", response)
    if not isinstance(run, dict):
        raise BridgeError("Cursor API run 응답 오류")
    return run


def start_run(args, journal, lid, prompt):
    deadline = time.monotonic() + args.busy_wait
    while True:
        started = time.monotonic()
        with journal:
            journal.execute("INSERT INTO dispatch2 VALUES (?, ?)", (lid, time.time()))
        try:
            response = request(args, "POST", agent_path(args) + "/runs", {"prompt": {"text": prompt}})
            return run_data(response), started
        except (AgentBusy, RequestFailed) as error:
            with journal:
                journal.execute("DELETE FROM dispatch2 WHERE id = ?", (lid,))
            if not isinstance(error, AgentBusy):
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            time.sleep(min(BUSY_INTERVAL, remaining))
            if time.monotonic() >= deadline:
                return None


def wait_run(args, run, started):
    run_id = run.get("id")
    if not isinstance(run_id, str) or not run_id or read_key(args.api_key_file) in run_id:
        raise BridgeError("Cursor API run ID 오류")
    path = agent_path(args) + "/runs/" + quote(run_id, safe="")
    while True:
        elapsed = time.monotonic() - started
        if elapsed >= args.turn_timeout:
            raise BridgeError("Cursor 턴 시간 초과")
        status = status_of(args, run).upper()
        if status in DONE_STATES:
            return run_id, elapsed
        if status in FAIL_STATES:
            raise BridgeError("Cursor run 실패")
        time.sleep(min(POLL_INTERVAL, args.turn_timeout - elapsed))
        if time.monotonic() - started >= args.turn_timeout:
            raise BridgeError("Cursor 턴 시간 초과")
        run = run_data(request(args, "GET", path))


def deliver(args, client, journal, original):
    lid = original["id"]
    reply_id = "cursor-bridge-reply-" + hashlib.sha256(lid.encode()).hexdigest()[:32]
    if staff_delivery(args, client, original, reply_id):
        client.ack(lid)
        return
    row = journal.execute("SELECT at FROM dispatch2 WHERE id = ?", (lid,)).fetchone()
    if row:
        if time.time() - row[0] < args.turn_timeout + STALE_AFTER:
            raise BridgeError(f"{lid}: 이전 발송 결과 불명(진행 중일 수 있어 대기)")
        # 회신 id가 고정이라 다시 보내도 같은 회신 한 통뿐이다(위 staff_delivery 가 중복을 걸러낸다).
        print(f"{lid}: 낡은 발송 흔적 — 다시 시도", flush=True)
        with journal:
            journal.execute("DELETE FROM dispatch2 WHERE id = ?", (lid,))
    prompt = reply_prompt(args, original, args.reply_file)
    started = start_run(args, journal, lid, prompt)
    if started is None:
        print(f"{lid}: 대화 사용 중, 다음 조회에서 재시도", flush=True)
        return
    run_id, seconds = wait_run(args, *started)
    reply = read_reply(args.reply_file)
    if reply is None:
        raise BridgeError(f"{lid}: 직원의 회신 파일이 없습니다")
    subject, body = reply
    key = read_key(args.api_key_file)
    if key in body or (subject and key in subject):
        raise BridgeError("회신에 API 키 포함")
    md, _, _, _ = board_reply.compose(args.address, {"id": lid, "from": original["from"]}, body,
                                      subject=subject, lid=reply_id)
    letter, _, _ = board_send.build(md)
    client.post(letter)
    if not staff_delivery(args, client, original, reply_id):
        raise BridgeError(f"{lid}: 게시된 회신이 확인되지 않았습니다")
    with USAGE_LOCK:
        args.usage_log.parent.mkdir(parents=True, exist_ok=True)
        with args.usage_log.open("a", encoding="utf-8") as output:
            output.write(json.dumps({"letter_id": lid, "reply_id": reply_id, "run_id": run_id, "seconds": seconds}) + "\n")
    client.ack(lid)
    print(f"{lid}: 직원 회신 게시·ack 완료", flush=True)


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
            with tempfile.TemporaryDirectory(prefix=".cursor-bridge-", dir=args.workspace.cwd) as folder:
                args.reply_file = Path(folder) / "reply.md"
                with letter_snapshot(args.snapshot, original):
                    deliver(args, client, journal, original)
        except BridgeError as error:
            print(f"{lid}: {error}", file=sys.stderr, flush=True)
        except (OSError, UnicodeError, bc.ApiError, bc.Unreachable):
            print(f"{lid}: 편지 처리 오류", file=sys.stderr, flush=True)


def read_config(path, state, roster=None):
    data = json.loads(path.read_text(encoding="utf-8"))
    maximum = data.get("max_workers", 1)
    timeout = data.get("turn_timeout", 900)
    if type(maximum) is not int or not 1 <= maximum <= MAX_WORKERS:
        raise ValueError("max_workers 범위 오류")
    if type(timeout) is not int or timeout < 1:
        raise ValueError("turn_timeout은 양의 정수여야 합니다")
    busy_wait = data.get("busy_wait", 600)
    if type(busy_wait) is not int or busy_wait < 1:
        raise ValueError("busy_wait은 양의 정수여야 합니다")
    api_base = data.get("api_base", "https://api.cursor.com").rstrip("/")
    parsed = urlsplit(api_base)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("api_base 주소 오류")
    key_file = Path(data["api_key_file"]).expanduser()
    if not key_file.is_absolute() or not key_file.is_file():
        raise ValueError("api_key_file에는 기존 절대 경로가 필요합니다")
    try:
        read_key(key_file)
    except BridgeError as error:
        raise ValueError(str(error)) from None
    rows = data["routes"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("routes에는 한 개 이상의 주소가 필요합니다")
    routes, sessions = {}, set()
    for row in rows:
        address = row["address"]
        session = row.get("agent_id")
        if not isinstance(session, str) or not re.fullmatch(r"bc-[A-Za-z0-9-]+", session):
            raise ValueError("agent_id 형식 오류")
        if not ADDRESS_PATTERN.fullmatch(address) or address in routes or session in sessions:
            raise ValueError("주소와 agent_id는 유효하고 각각 유일해야 합니다")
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
        identity = hashlib.sha256(address.encode()).hexdigest()[:32]
        routes[address] = SimpleNamespace(
            address=address, agent_id=session, senders=frozenset(senders), use_roster=use_roster,
            active_since=configured_time(row["active_since"]),
            workspace=SimpleNamespace(cwd=cwd),
            snapshot=state / f"cursor-bridge-letter-{identity}.md",
            api_base=api_base, api_key_file=key_file, server=data.get("server"), turn_timeout=timeout, busy_wait=busy_wait,
            usage_log=Path(data.get("usage_log", Path.home() / "Library/Logs/board-mail/cursor-bridge-usage.jsonl")).expanduser(),
        )
    return maximum, routes


def run_route(args, state):
    token = bc.token_for(args.address, None)
    if not token:
        raise BridgeError("게시판 주소 토큰 없음")
    args.snapshot.unlink(missing_ok=True)
    with closing(sqlite3.connect(state / "cursor-bridge.sqlite3", timeout=20)) as journal:
        journal.execute("CREATE TABLE IF NOT EXISTS dispatch2 (id TEXT PRIMARY KEY, at REAL NOT NULL)")
        sweep(args, bc.Client(args.server, token), journal)


def run_config(path, state, once, interval=10):
    active = {}
    version = None
    roster = RosterSenders()
    queue = []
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
                    except Exception:
                        print(f"{address}: 경로 처리 오류", file=sys.stderr, flush=True)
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
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                if once:
                    raise BridgeError("설정 오류") from None
                print("설정 오류", file=sys.stderr, flush=True)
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
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--interval", type=int, default=10)
    args = parser.parse_args()
    if args.interval < 1:
        parser.error("--interval은 양의 정수여야 합니다")
    path = args.config.expanduser().resolve()
    state = path.parent / "state"
    if args.check:
        try:
            _, routes = read_config(path, state)
            for route in routes.values():
                response = request(route, "GET", agent_path(route))
                print(status_of(route, response.get("agent", response)), flush=True)
        except BridgeError as error:
            parser.exit(1, f"{error}\n")
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            parser.exit(1, "설정 또는 Cursor API 점검 실패\n")
        return
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (state / "cursor-bridge.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("Cursor 브리지가 이미 실행 중입니다")
        run_config(path, state, args.once, args.interval)


if __name__ == "__main__":
    main()
