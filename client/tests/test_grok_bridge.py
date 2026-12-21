"""Headless Grok integration tests using a fake CLI and local FakeServer."""
import hashlib
import json
from pathlib import Path
import sys
import unittest
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_client import Base, ME, OTHER, TOK
from fake_server import FakeServer
import grok_bridge as bridge

FAKE = r'''
import json
import os
from pathlib import Path
import re
import sys
import time
sys.path.insert(0, CLIENT)
import board_common as bc

args = sys.argv[1:]
with open("calls", "a") as log:
    log.write(json.dumps(args) + "\n")
assert "--always-approve" not in args and "-p" not in args
assert args[args.index("--cwd") + 1] == os.getcwd()
assert args[args.index("--permission-mode") + 1] == "acceptEdits"
assert args[args.index("--output-format") + 1] == "json"
assert args[args.index("--allow") + 1] == "Shell(board_send)"
assert os.environ["BOARD_URL"] == URL
prompt_file = Path(args[args.index("--prompt-file") + 1])
prompt = prompt_file.read_text()
snapshot = Path(re.search(r"검증된 본문 파일: (.*)", prompt)[1])
assert snapshot.parent == prompt_file.parent
assert snapshot.parent.parent == Path.cwd()
assert snapshot.read_text() == "work"
assert snapshot.stat().st_mode & 0o777 == 0o600
assert str(snapshot.parent / "reply.md") in prompt
if "-r" in args:
    assert args[args.index("-r") + 1] == SESSION
mode = Path("mode").read_text()
if mode == "timeout":
    time.sleep(30)
if mode == "bad-json":
    print("not JSON")
    sys.exit(0)
if mode in ("normal", "stop"):
    lid = re.search(r"게시판 업무 편지 ID: (.*)", prompt)[1]
    reply = re.search(r"정해진 회신 ID: (.*)", prompt)[1]
    bc.Client(URL, TOKEN).post({"id": reply, "from": ME, "to": [OTHER],
                              "meta": {"in_reply_to": lid}, "body_md": "done"})
print(json.dumps({"text": "done", "sessionId": SESSION,
                  "stopReason": "cancelled" if mode == "stop" else "end_turn",
                  "usage": {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5}}))
'''


class GrokTest(Base):
    def setUp(self):
        super().setUp()
        self.server = FakeServer(TOK)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.root = Path(self.tmp)
        self.state = self.root / "state"
        self.state.mkdir()
        self.session = str(uuid.uuid4())
        fake = self.root / "fake-grok"
        fake.write_text("#!" + sys.executable + "\n" + "\n".join(
            f"{key} = {value!r}" for key, value in {
                "CLIENT": str(Path(bridge.__file__).parent), "SESSION": self.session,
                "URL": self.server.url, "TOKEN": next(k for k,v in TOK.items() if v == ME),
                "ME": ME, "OTHER": OTHER,
            }.items()) + "\n" + FAKE)
        fake.chmod(0o700)
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps({
            "grok": str(fake), "server": self.server.url, "turn_timeout": 1,
            "usage_log": str(self.root / "usage.jsonl"),
            "routes": [{"address": ME, "allowed_senders": [OTHER],
                        "cwd": str(self.root), "allow": ["Shell(board_send)"], "active_since": "2020-01-01T00:00:00Z"}],
        }))
        self.write("cfg/token", next(k for k,v in TOK.items() if v == ME))
        self.args = bridge.read_config(self.config, self.state)[1][ME]

    def letter(self, **changes):
        return self.server.store.add(**dict({"from": OTHER, "to": [ME], "body_md": "work"}, **changes))[0]

    def run_sweep(self, mode="normal"):
        (self.root / "mode").write_text(mode)
        bridge.run_route(self.args, self.state)

    def calls(self):
        path = self.root / "calls"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_reply_ack_and_idempotence(self):
        letter = self.letter()
        (self.root / "mode").write_text("normal")
        bridge.run_config(self.config, self.state, once=True)
        self.assertIn((letter["id"], ME), self.server.store.acked)
        self.server.store.acked.clear()
        self.run_sweep()
        self.assertIn((letter["id"], ME), self.server.store.acked)
        self.assertEqual(len(self.calls()), 1)
        row = json.loads((self.root / "usage.jsonl").read_text())
        self.assertEqual(row["letter_id"], letter["id"])
        self.assertEqual(row["reply_id"], "grok-bridge-reply-" +
                         hashlib.sha256(letter["id"].encode()).hexdigest()[:32])
        self.assertEqual(row["usage"]["total_tokens"], 5)
        self.assertFalse(list(self.root.glob(".grok-bridge-*")))

    def test_resume(self):
        self.letter()
        self.run_sweep()
        self.letter()
        self.run_sweep()
        first, second = self.calls()
        self.assertNotIn("-r", first)
        self.assertEqual(second[:2], ["-r", self.session])
        self.assertEqual(len(self.server.store.acked), 2)

    def test_configured_session(self):
        config = json.loads(self.config.read_text())
        config["routes"][0]["session_id"] = self.session
        self.config.write_text(json.dumps(config))
        self.args = bridge.read_config(self.config, self.state)[1][ME]
        self.letter()
        self.run_sweep()
        self.assertEqual(self.calls()[0][:2], ["-r", self.session])
        self.assertEqual(len(self.server.store.acked), 1)

    def test_no_reply_and_dispatch(self):
        self.letter()
        self.run_sweep("no-reply")
        self.run_sweep()
        self.assertFalse(self.server.store.acked)
        self.assertEqual(len(self.calls()), 1)

    def test_filters(self):
        self.letter(**{"from": "role:other"})
        self.letter(created_at="2019-01-01T00:00:00Z")
        self.letter(to=[OTHER], cc=[ME])
        self.run_sweep()
        self.assertEqual(self.calls(), [])

    def test_timeout(self):
        self.letter()
        self.run_sweep("timeout")
        self.assertFalse(self.server.store.acked)
        self.run_sweep()
        self.assertEqual(len(self.calls()), 1)

    def test_stop_reason(self):
        self.letter()
        self.run_sweep("stop")
        self.assertFalse(self.server.store.acked)
        self.assertEqual(len(self.server.store.letters), 2)

    def test_invalid_json(self):
        self.letter()
        self.run_sweep("bad-json")
        self.assertFalse(self.server.store.acked)
        self.run_sweep()
        self.assertEqual(len(self.calls()), 1)


if __name__ == "__main__":
    unittest.main()
