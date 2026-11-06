# -*- coding: utf-8 -*-
"""계약 시험 공통 — **실제 서버**(`python3 -m server.app`)를 띄우고 클라이언트 스크립트를 프로세스로 돌린다.

가짜 서버를 쓰지 않는다: 서버(WP1)·클라이언트(WP2)·폰 웹(WP3)이 API.md v1 에서 실제로 맞물리는지 본다.
"""
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
CLIENT = ROOT / "client"

TOKENS = {
    "admin": "tok-admin-contract",
    "boards": {
        "role:coordinator": "tok-meta",
        "role:lead": "tok-infra",
        "proj:client-tools": "tok-client",
    },
}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class LiveServer:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="bm-contract-")
        d = pathlib.Path(self.tmp.name)
        self.db = d / "board.sqlite3"
        self.tokens_file = d / "tokens.json"
        self.tokens_file.write_text(json.dumps(TOKENS), encoding="utf-8")
        self.port = free_port()
        self.url = "http://127.0.0.1:%d" % self.port
        self.proc = None

    def start(self):
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "server.app", "--port", str(self.port), "--db", str(self.db),
             "--tokens", str(self.tokens_file), "--web-dir", str(ROOT / "web"), "--quiet"],
            cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for _ in range(100):
            try:
                if self.call("GET", "/v0/health")[0] == 200:
                    return self
            except OSError:
                pass
            if self.proc.poll() is not None:
                raise RuntimeError("서버가 죽었다: " + self.proc.stdout.read())
            time.sleep(0.1)
        raise RuntimeError("서버가 뜨지 않는다")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if self.proc and self.proc.stdout:
            self.proc.stdout.close()
        self.tmp.cleanup()

    # --- 원시 HTTP --------------------------------------------------------
    def call(self, method, path, body=None, token=None, timeout=40):
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("Authorization", "Bearer " + token)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read().decode()
                return r.status, (json.loads(raw) if raw.strip() else {})
        except urllib.error.HTTPError as e:
            raw = e.read().decode()
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, {"raw": raw}

    def post(self, letter, token=TOKENS["admin"]):
        return self.call("POST", "/v0/letters", letter, token)


def tok(addr):
    return TOKENS["boards"][addr]


def run_client(script, *args, server=None, token=None, home=None, timeout=60, env_extra=None):
    """client/<script>.py 를 실제 프로세스로 → CompletedProcess."""
    env = dict(os.environ)
    for k in ("BOARD_URL", "BOARD_TOKEN", "BOARD_MAIL_HOME", "BOARD_INBOX_PY", "PYTHONIOENCODING"):
        env.pop(k, None)
    if server:
        env["BOARD_URL"] = server
    if token:
        env["BOARD_TOKEN"] = token
    if home:
        env["BOARD_MAIL_HOME"] = str(home)
    env.update(env_extra or {})
    return subprocess.run([sys.executable, str(CLIENT / (script + ".py"))] + list(args),
                          capture_output=True, text=True, encoding="utf-8", env=env, timeout=timeout)


def spawn_client(script, *args, server=None, token=None, home=None):
    env = dict(os.environ)
    for k in ("BOARD_URL", "BOARD_TOKEN", "BOARD_MAIL_HOME", "BOARD_INBOX_PY"):
        env.pop(k, None)
    env.update({"BOARD_URL": server or "", "BOARD_TOKEN": token or "", "BOARD_MAIL_HOME": str(home)})
    return subprocess.Popen([sys.executable, str(CLIENT / (script + ".py"))] + list(args),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", env=env)
