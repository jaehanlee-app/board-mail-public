"""PTY integration tests using only the board-mail FakeServer."""
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_client import Base, ME, OTHER, TOK
from fake_server import FakeServer
import gemini_bridge as bridge


class GeminiTest(Base):
    def setUp(self):
        super().setUp()
        self.server = FakeServer(TOK)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.root = Path(self.tmp)
        self.state = self.root / "state"
        self.state.mkdir()
        fake = self.root / "fake-agy"
        script = Path(__file__).with_name("fake_agy_tui.py").read_text()
        fake.write_text("#!" + sys.executable + "\n" + script)
        fake.chmod(0o700)
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps({
            "agy": str(fake), "server": self.server.url, "turn_timeout": 3,
            "busy_wait": 2, "usage_log": str(self.root / "usage.jsonl"),
            "routes": [{"address": ME, "allowed_senders": [OTHER],
                        "conversation_id": str(uuid.uuid4()),
                        "cwd": str(self.root), "active_since": "2020-01-01T00:00:00Z"}],
        }))
        self.write("cfg/token", next(k for k,v in TOK.items() if v == ME))
        self.args = bridge.read_config(self.config, self.state)[1][ME]
        self.app = bridge.PtyAgy(self.args)
        self.addCleanup(self.app.close)

    def letter(self, **changes):
        return self.server.store.add(**dict({"from": OTHER, "to": [ME], "body_md": "work"}, **changes))[0]

    def run_sweep(self, mode="reply", seconds="1", config=False):
        stop = threading.Event()
        def reply():
            signal = self.root / "reply-signal"
            while not stop.wait(0.05):
                if signal.exists():
                    prompt = signal.read_text()
                    if not prompt:
                        continue
                    signal.unlink()
                    lid = re.search(r"게시판 업무 편지 ID: (\S+)", prompt)[1]
                    rid = re.search(r"정해진 회신 ID: (\S+)", prompt)[1]
                    self.server.store.add(id=rid, **{"from": ME, "to": [OTHER],
                        "meta": {"in_reply_to": lid}, "body_md": "done"})
        worker = threading.Thread(target=reply)
        worker.start()
        try:
            with patch.dict(os.environ, FAKE_AGY_MODE=mode, FAKE_AGY_BUSY_SECONDS=seconds):
                if config:
                    bridge.run_config(self.config, self.state, once=True)
                else:
                    bridge.run_route(self.args, self.state, self.app)
        finally:
            stop.set()
            worker.join()

    def prompts(self):
        path = self.root / "prompts"
        return path.read_text().splitlines() if path.exists() else []

    def dispatch(self):
        with sqlite3.connect(self.state / "gemini-bridge.sqlite3") as journal:
            return journal.execute("SELECT id FROM dispatch").fetchall()

    def test_reply_ack_and_idempotence(self):
        letter = self.letter()
        self.run_sweep(config=True)
        self.assertIn((letter["id"], ME), self.server.store.acked)
        self.server.store.acked.clear()
        self.run_sweep()
        self.assertIn((letter["id"], ME), self.server.store.acked)
        self.assertEqual(len(self.prompts()), 1)
        usage = json.loads((self.root / "usage.jsonl").read_text())
        self.assertEqual(set(usage), {"letter_id", "reply_id", "seconds"})

    def test_no_reply_and_dispatch(self):
        self.letter()
        self.run_sweep("noreply")
        self.assertTrue(self.app.failed)
        self.run_sweep()
        self.assertFalse(self.server.store.acked)
        self.assertEqual(len(self.prompts()), 1)

    def test_filters(self):
        self.letter(**{"from": "role:other"})
        self.letter(created_at="2019-01-01T00:00:00Z")
        self.letter(to=[ME, OTHER])
        self.run_sweep()
        self.assertEqual(self.prompts(), [])

    def test_onboarding(self):
        self.letter()
        self.run_sweep("onboarding")
        self.assertTrue(self.app.failed)
        self.assertIsNone(self.app.proc)
        self.assertEqual(self.dispatch(), [])
        self.assertFalse(self.server.store.acked)
        self.assertEqual(self.prompts(), [])

    def test_busy_then_reply(self):
        letter = self.letter()
        self.run_sweep("busy")
        self.assertIn((letter["id"], ME), self.server.store.acked)
        self.assertEqual(len(self.prompts()), 1)

    def test_busy_retry(self):
        letter = self.letter()
        self.run_sweep("busy", seconds="3")
        self.assertFalse(self.app.failed)
        self.assertEqual(self.dispatch(), [])
        self.run_sweep()
        self.assertIn((letter["id"], ME), self.server.store.acked)

    def test_conversation_required(self):
        data = json.loads(self.config.read_text())
        del data["routes"][0]["conversation_id"]
        self.config.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            bridge.read_config(self.config, self.state)

    def test_screen_state(self):
        self.assertEqual(bridge.screen_state("\x1b[32m? for shortcuts\x1b[0m\x1b]title\x07"), "idle")
        self.assertEqual(bridge.screen_state("? for shortcuts\nesc to cancel"), "busy")
        self.assertEqual(bridge.screen_state("esc to cancel\x1b[2J? for shortcuts"), "idle")
        self.assertEqual(bridge.screen_state("Choose your color scheme"), "human")
        self.assertEqual(bridge.screen_state("Allow once\n? for shortcuts"), "human")
        self.assertEqual(bridge.screen_state("esc to cancel\n" + "\n" * 40 + "? for shortcuts"), "idle")

    def test_single_line(self):
        self.assertEqual(bridge.single_line("a\nb\r\nc\rd"), "a ⏎ b ⏎ c ⏎ d")
        with self.assertRaises(bridge.BridgeError):
            bridge.single_line("a" * 6001)


if __name__ == "__main__":
    unittest.main()
