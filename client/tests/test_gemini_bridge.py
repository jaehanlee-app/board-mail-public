"""ACP subprocess integration tests using only the board-mail FakeServer."""
import json
from pathlib import Path
import sys
import unittest
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_client import Base, ME, OTHER, TOK
from fake_server import FakeServer
import gemini_bridge as bridge

FAKE = r'''
import json
from pathlib import Path
import re
import sys
import time
sys.path.insert(0, CLIENT)
import board_common as bc

def send(message):
    print(json.dumps(dict(message, jsonrpc="2.0")), flush=True)

def receive():
    return json.loads(sys.stdin.readline())

for line in sys.stdin:
    request = json.loads(line)
    method = request["method"]
    with open("methods", "a") as log:
        log.write(method + "\n")
    params = request["params"]
    response = {"id": request.get("id"), "result": {}}
    mode = Path("mode").read_text()
    if method == "session/new":
        response["result"] = {"sessionId": SESSION}
    elif method == "session/load":
        send({"method": "session/update", "params": {"sessionId": params["sessionId"],
              "update": {"sessionUpdate": "agent_message_chunk"}}})
        if mode == "missing":
            response = {"id": request["id"], "error": {"code": -32000, "message": "not found"}}
        else:
            assert params["sessionId"] == SESSION
    elif method == "session/prompt":
        if mode == "busy":
            send({"id": request["id"], "error": {"code": -32000, "message": "session busy"}})
            continue
        prompt = params["prompt"][0]["text"]
        command = re.search(r"회신 도구: (.*)", prompt)[1]
        if mode == "timeout":
            cancel = receive()
            assert cancel["method"] == "session/cancel"
            continue
        send({"id": 99, "method": "session/request_permission", "params": {
            "sessionId": SESSION, "toolCall": {"kind": "execute", "args": {"CommandLine": command, "WaitMsBeforeAsync": 5000}},
            "options": [{"kind": "allow_always", "optionId": "always"},
                        {"kind": "allow_once", "optionId": "once"}]}})
        assert receive() == {"jsonrpc": "2.0", "id": 99,
                             "result": {"outcome": {"outcome": "selected", "optionId": "once"}}}
        send({"id": 100, "method": "unknown", "params": {}})
        assert receive()["error"]["code"] == -32601
        if mode in ("normal", "stop"):
            lid = re.search(r"게시판 업무 편지 ID: (.*)", prompt)[1]
            reply = re.search(r"정해진 회신 ID: (.*)", prompt)[1]
            bc.Client(URL, TOKEN).post({"id": reply, "from": ME, "to": [OTHER],
                                      "meta": {"in_reply_to": lid}, "body_md": "done"})
        response["result"] = {"stopReason": "cancelled" if mode == "stop" else "end_turn",
                              "usage": {"inputTokens": 3, "outputTokens": 2, "totalTokens": 5}}
    send(response)
'''


class GeminiTest(Base):
    def setUp(self):
        super().setUp()
        self.server = FakeServer(TOK)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.root = Path(self.tmp)
        self.state = self.root / "state"
        self.state.mkdir()
        self.session = str(uuid.uuid4())
        fake = self.root / "fake-agy"
        fake.write_text("#!" + sys.executable + "\n" + "\n".join(
            f"{key} = {value!r}" for key, value in {
                "CLIENT": str(Path(bridge.__file__).parent), "SESSION": self.session,
                "URL": self.server.url, "TOKEN": next(k for k,v in TOK.items() if v == ME),
                "ME": ME, "OTHER": OTHER,
            }.items()) + "\n" + FAKE)
        fake.chmod(0o700)
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps({
            "agy": str(fake), "server": self.server.url, "turn_timeout": 1,
            "usage_log": str(self.root / "usage.jsonl"),
            "routes": [{"address": ME, "allowed_senders": [OTHER],
                        "cwd": str(self.root), "active_since": "2020-01-01T00:00:00Z"}],
        }))
        self.write("cfg/token", next(k for k,v in TOK.items() if v == ME))
        self.args = bridge.read_config(self.config, self.state)[1][ME]
        self.app = bridge.ACP(self.args)
        self.addCleanup(self.app.close)

    def letter(self, **changes):
        return self.server.store.add(**dict({"from": OTHER, "to": [ME], "body_md": "work"}, **changes))[0]

    def run_sweep(self, mode="normal"):
        (self.root / "mode").write_text(mode)
        bridge.run_route(self.args, self.state, self.app)

    def methods(self):
        path = self.root / "methods"
        return path.read_text().splitlines() if path.exists() else []

    def test_reply_ack_and_idempotence(self):
        letter = self.letter()
        (self.root / "mode").write_text("normal")
        bridge.run_config(self.config, self.state, once=True)
        self.assertIn((letter["id"], ME), self.server.store.acked)
        self.server.store.acked.clear()
        self.run_sweep()
        self.assertIn((letter["id"], ME), self.server.store.acked)
        self.assertEqual(self.methods().count("session/prompt"), 1)
        self.assertEqual(len((self.root / "usage.jsonl").read_text().splitlines()), 1)

    def test_no_reply_and_dispatch(self):
        self.letter()
        self.run_sweep("no-reply")
        self.run_sweep()
        self.assertFalse(self.server.store.acked)
        self.assertEqual(self.methods().count("session/prompt"), 1)

    def test_filters(self):
        self.letter(**{"from": "role:other"})
        self.letter(created_at="2019-01-01T00:00:00Z")
        self.letter(to=[ME, OTHER])
        self.run_sweep()
        self.assertEqual(self.methods(), [])

    def test_load_and_failed_load(self):
        self.letter()
        self.run_sweep()
        self.app.close()
        self.letter()
        self.run_sweep()
        self.assertEqual(self.methods().count("session/load"), 1)
        self.app.close()
        self.letter()
        self.run_sweep("missing")
        self.assertEqual(self.methods().count("session/new"), 1)
        self.assertEqual(self.methods().count("session/prompt"), 2)
        self.assertEqual(len(self.server.store.acked), 2)

    def test_timeout(self):
        self.letter()
        self.run_sweep("timeout")
        self.assertFalse(self.server.store.acked)
        self.run_sweep()
        self.assertEqual(self.methods().count("session/prompt"), 1)

    def test_stop_reason(self):
        self.letter()
        self.run_sweep("stop")
        self.assertFalse(self.server.store.acked)
        self.assertEqual(len(self.server.store.letters), 2)

    def test_busy_retry(self):
        letter = self.letter()
        self.run_sweep("busy")
        self.run_sweep()
        self.assertIn((letter["id"], ME), self.server.store.acked)
        self.assertEqual(self.methods().count("session/prompt"), 2)

    def test_permission_policy(self):
        cwd = self.root / "work"
        cwd.mkdir()
        (cwd / "escape").symlink_to(self.root, target_is_directory=True)
        command = bridge.reply_command(cwd / "reply.md")
        def allowed(kind, **fields):
            return bridge.permission_policy(dict(kind=kind, **fields), str(cwd), [], command)
        self.assertTrue(allowed("read"))
        self.assertTrue(allowed("edit", locations=[{"path": "reply.md"}]))
        self.assertFalse(allowed("edit", args={"path": "../outside"}))
        self.assertFalse(allowed("edit", locations=[{"path": "escape/outside"}]))
        self.assertFalse(allowed("edit", locations=[{"path": "ok"}], args={"path": "../outside"}))
        self.assertTrue(allowed("execute", args={"CommandLine": command, "toolSummary": "x"}))
        self.assertFalse(allowed("execute", args={"CommandLine": command + "; echo bad"}))
        self.assertFalse(allowed("delete"))
        self.assertFalse(allowed("edit"))


if __name__ == "__main__":
    unittest.main()
