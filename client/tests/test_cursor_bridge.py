"""Cursor bridge integration tests using local HTTP and board-mail fake servers."""
import base64
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_client import Base, ME, OTHER, TOK
from fake_server import FakeServer
import cursor_bridge as bridge

SECRET = "SECRETKEY123"


class CursorTest(Base):
    def setUp(self):
        super().setUp()
        self.board = FakeServer(TOK)
        self.board.start()
        self.addCleanup(self.board.stop)
        self.root = Path(self.tmp)
        self.state = self.root / "state"
        self.state.mkdir()
        self.key = self.root / "key"
        self.key.write_text(SECRET)
        self.key.chmod(0o600)
        self.posts = []
        self.gets = []
        self.auth = []
        self.busy = 0
        self.http_error = None
        self.finish = "FINISHED"
        self.write_reply = True
        self.wrapped = True
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self, code, data):
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(data).encode())

            def do_POST(self):
                owner.auth.append(self.headers.get("Authorization"))
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                owner.posts.append((self.path, data))
                if owner.http_error:
                    self.respond(owner.http_error, {"error": SECRET})
                    return
                if owner.busy:
                    owner.busy -= 1
                    self.respond(409, {"error": {"code": "agent_busy"}})
                    return
                owner.polls = 0
                if owner.write_reply:
                    target = re.search(r"\): (.+) — 이 파일", data["prompt"]["text"])[1]
                    Path(target).write_text("# 시험 회신\n\n완료했습니다.")
                run = {"id": "run-1", "agentId": "bc-test", "status": "PENDING"}
                self.respond(200, {"run": run} if owner.wrapped else run)

            def do_GET(self):
                owner.auth.append(self.headers.get("Authorization"))
                owner.gets.append(self.path)
                if owner.http_error:
                    self.respond(owner.http_error, {"error": SECRET})
                elif self.path == "/v1/agents/bc-test":
                    self.respond(200, {"status": "IDLE"})
                else:
                    owner.polls += 1
                    self.respond(200, {"status": "RUNNING" if owner.polls == 1 else owner.finish})

        server = ThreadingHTTPServer(("localhost", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps({
            "api_base": f"http://localhost:{server.server_port}",
            "api_key_file": str(self.key), "server": self.board.url,
            "turn_timeout": 3, "busy_wait": 1,
            "usage_log": str(self.root / "usage.jsonl"),
            "routes": [{"address": ME, "allowed_senders": [OTHER],
                        "agent_id": "bc-test", "cwd": str(self.root),
                        "active_since": "2020-01-01T00:00:00Z"}],
        }))
        self.write("cfg/token", next(k for k, v in TOK.items() if v == ME))
        self.args = bridge.read_config(self.config, self.state)[1][ME]
        self.addCleanup(patch.stopall)
        patch.object(bridge, "BUSY_INTERVAL", 0.02).start()
        patch.object(bridge, "POLL_INTERVAL", 0.02).start()

    def letter(self, **changes):
        return self.board.store.add(**dict({"from": OTHER, "to": [ME], "body_md": "work"}, **changes))[0]

    def sweep(self, config=False):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            if config:
                bridge.run_config(self.config, self.state, once=True)
            else:
                bridge.run_route(self.args, self.state)
        logs = out.getvalue() + err.getvalue()
        self.assertNotIn(SECRET, logs)
        return logs

    def dispatch(self):
        with sqlite3.connect(self.state / "cursor-bridge.sqlite3") as journal:
            return journal.execute("SELECT id FROM dispatch2").fetchall()

    def test_reply_ack_and_idempotence(self):
        letter = self.letter()
        self.sweep(config=True)
        self.assertIn((letter["id"], ME), self.board.store.acked)
        self.assertEqual(self.gets, ["/v1/agents/bc-test/runs/run-1"] * 2)
        self.assertEqual(self.posts[0][0], "/v1/agents/bc-test/runs")
        self.assertEqual(set(self.posts[0][1]), {"prompt"})
        self.assertIn("게시판 도구", self.posts[0][1]["prompt"]["text"])
        self.assertEqual(set(self.auth), {"Basic " + base64.b64encode((SECRET + ":").encode()).decode()})
        self.assertFalse(list(self.root.glob(".cursor-bridge-*")))
        self.board.store.acked.clear()
        self.sweep()
        self.assertIn((letter["id"], ME), self.board.store.acked)
        self.assertEqual(len(self.posts), 1)
        usage = json.loads((self.root / "usage.jsonl").read_text())
        self.assertEqual(set(usage), {"letter_id", "reply_id", "run_id", "seconds"})
        self.assertEqual(usage["run_id"], "run-1")
        self.assertTrue(usage["reply_id"].startswith("cursor-bridge-reply-"))
        posted = [l for l in self.board.store.letters if l["from"] == ME]
        self.assertEqual(len(posted), 1)
        self.assertIn("완료했습니다", posted[0]["body_md"])

    def test_busy_then_reply(self):
        letter = self.letter()
        self.busy = 1
        self.wrapped = False
        self.sweep()
        self.assertEqual(len(self.posts), 2)
        self.assertIn((letter["id"], ME), self.board.store.acked)

    def test_busy_wait_expired(self):
        self.letter()
        self.busy = 1000
        self.sweep()
        self.assertEqual(self.dispatch(), [])
        self.assertFalse(self.board.store.acked)

    def test_run_failure(self):
        self.letter()
        self.finish = "failed"
        self.sweep()
        self.assertFalse(self.board.store.acked)
        self.assertEqual(len(self.dispatch()), 1)

    def test_auth_error_secret_free(self):
        self.letter()
        self.http_error = 401
        self.assertIn("API 키 거부", self.sweep())
        self.assertFalse(self.board.store.acked)
        self.assertEqual(len(self.posts), 1)
        with self.assertRaisesRegex(bridge.BridgeError, "API 키 거부") as error:
            bridge.request(self.args, "GET", bridge.agent_path(self.args))
        self.assertNotIn(SECRET, str(error.exception))

    def test_missing_reply_and_stale_retry(self):
        letter = self.letter()
        self.write_reply = False
        self.assertIn("회신 파일이 없습니다", self.sweep())
        self.sweep()
        self.assertFalse(self.board.store.acked)
        self.assertEqual(len(self.posts), 1)
        with sqlite3.connect(self.state / "cursor-bridge.sqlite3") as journal:
            journal.execute("UPDATE dispatch2 SET at = ?", (time.time() - 3600,))
        self.write_reply = True
        self.sweep()
        self.assertEqual(len(self.posts), 2)
        self.assertIn((letter["id"], ME), self.board.store.acked)

    def test_filters(self):
        self.letter(**{"from": "role:other"})
        self.letter(created_at="2019-01-01T00:00:00Z")
        self.letter(to=[OTHER], cc=[ME])
        self.sweep()
        self.assertEqual(self.posts, [])

    def test_check(self):
        with patch.object(sys, "argv", ["cursor_bridge.py", "--config", str(self.config), "--check"]):
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                bridge.main()
        self.assertEqual(out.getvalue().strip(), "IDLE")
        self.assertNotIn(SECRET, err.getvalue())
        self.assertEqual(self.gets, ["/v1/agents/bc-test"])
        self.assertEqual(self.posts, [])

    def test_server_error_retry(self):
        letter = self.letter()
        self.http_error = 503
        self.assertIn("HTTP 503", self.sweep())
        self.assertEqual(self.dispatch(), [])
        self.http_error = None
        self.sweep()
        self.assertIn((letter["id"], ME), self.board.store.acked)

    def test_key_reloaded(self):
        self.key.write_text("NEW-KEY")
        bridge.request(self.args, "GET", bridge.agent_path(self.args))
        self.assertEqual(self.auth, ["Basic " + base64.b64encode(b"NEW-KEY:").decode()])


if __name__ == "__main__":
    unittest.main()
