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
                    target = re.search(r"\): (\S+) — 이 파일", prompt)[1]
                    Path(target).write_text("# 시험 회신\n\n완료했습니다.", encoding="utf-8")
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
            return journal.execute("SELECT id FROM dispatch2").fetchall()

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

    def test_stale_dispatch_is_retried(self):
        letter = self.letter()
        self.run_sweep("noreply")
        with sqlite3.connect(self.state / "gemini-bridge.sqlite3") as journal:
            journal.execute("UPDATE dispatch2 SET at = ?", (time.time() - 3600,))
        self.run_sweep()
        self.assertIn((letter["id"], ME), self.server.store.acked)
        self.assertEqual(len(self.prompts()), 2)
        posted = [l for l in self.server.store.letters if l["from"] == ME]
        self.assertEqual(len(posted), 1)
        self.assertIn("완료했습니다", posted[0]["body_md"])

    def test_multi_recipient_letter_is_processed(self):
        letter = self.letter(to=[ME, OTHER])
        self.run_sweep()
        self.assertIn((letter["id"], ME), self.server.store.acked)

    def test_filters(self):
        self.letter(**{"from": "role:other"})
        self.letter(created_at="2019-01-01T00:00:00Z")
        self.letter(to=[OTHER], cc=[ME])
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


class SkipReasonTest(unittest.TestCase):
    def test_reason_names_active_since(self):
        from datetime import datetime, timezone
        import gemini_bridge as g
        args = type("A", (), {"senders": {"role:x"}, "address": "role:y",
                              "active_since": datetime(2026, 12, 20, 11, 30, tzinfo=timezone.utc)})()
        letter = {"from": "role:x", "to": ["role:y"], "created_at": "2026-12-20T10:00:00+00:00"}
        self.assertIn("active_since", g.skip_reason(args, letter))
        self.assertIn("허용 목록", g.skip_reason(args, dict(letter, **{"from": "role:z"})))
