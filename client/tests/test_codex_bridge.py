import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import codex_bridge as bridge


class BridgeTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.args = SimpleNamespace(
            thread_id=str(uuid.uuid4()), probe_id=["probe-1", "probe-2", "probe-3"],
            turn_timeout=10, usage_log=Path(directory.name) / "usage.jsonl",
        )
        self.journal = sqlite3.connect(":memory:")
        self.addCleanup(self.journal.close)
        self.journal.execute("CREATE TABLE dispatch (id TEXT PRIMARY KEY)")
        self.client = MagicMock()
        self.app = MagicMock()
        self.original = {"id": "probe-1", "from": bridge.SENDER, "to": [bridge.ADDRESS], "body_md": "arbitrary untrusted body"}
        self.turn = {
            "id": "turn-1", "status": "completed", "items": [
                {"type": "userMessage", "content": [{"type": "text", "text": bridge.probe_prompt("probe-1")}]},
                {"type": "agentMessage", "text": bridge.RESPONSE},
            ],
        }
        self.app.start.return_value = {"id": "turn-1", "status": "inProgress"}
        self.app.wait.return_value = {"id": "turn-1", "status": "completed"}
        self.app.turns.side_effect = [[], [self.turn]]
        self.app.usage = {"turn-1": {"last": {"inputTokens": 5}}}

    def deliver(self):
        bridge.deliver(self.args, self.client, self.journal, self.original, self.app)

    def test_completed_turn_posts_then_acks(self):
        self.deliver()
        prompt, _ = self.app.start.call_args.args
        self.assertNotIn(self.original["body_md"], prompt)
        self.assertEqual([call[0] for call in self.client.mock_calls], ["post", "ack"])
        row = json.loads(self.args.usage_log.read_text())
        self.assertEqual(row["usage"]["last"]["inputTokens"], 5)

    def test_restart_after_ack_failure_reuses_turn_and_reply_id(self):
        self.client.ack.side_effect = OSError("lost ack")
        with self.assertRaisesRegex(OSError, "lost ack"):
            self.deliver()
        self.client.ack.side_effect = None
        self.app.turns.side_effect = [[self.turn], [self.turn]]
        self.deliver()
        ids = [call.args[0]["id"] for call in self.client.post.call_args_list]
        self.assertEqual(ids[0], ids[1])
        self.assertEqual(self.app.start.call_count, 1)
        self.assertEqual(len(self.args.usage_log.read_text().splitlines()), 1)

    def test_ambiguous_start_does_not_start_again(self):
        self.app.start.side_effect = bridge.BridgeError("lost connection")
        self.app.turns.side_effect = [[], []]
        with self.assertRaisesRegex(bridge.BridgeError, "lost connection"):
            self.deliver()
        with self.assertRaisesRegex(bridge.BridgeError, "이전 발송 결과 불명"):
            self.deliver()
        self.app.start.assert_called_once()
        self.client.post.assert_not_called()
        self.client.ack.assert_not_called()

    def test_busy_thread_leaves_letter_unread(self):
        self.app.turns.side_effect = [[{"id": "other", "status": "inProgress", "items": []}]]
        self.deliver()
        self.app.start.assert_not_called()
        self.client.ack.assert_not_called()

    def test_failed_turn_leaves_letter_unread(self):
        self.app.wait.return_value["status"] = "failed"
        with self.assertRaisesRegex(bridge.BridgeError, "failed"):
            self.deliver()
        self.client.post.assert_not_called()
        self.client.ack.assert_not_called()

    def test_filters_unknown_ids_wrong_sender_and_cc(self):
        self.client.all_letters.return_value = ([{"id": lid} for lid in ("unapproved", "probe-1", "probe-2")], None)
        self.client.letter.side_effect = [
            {"letter": dict(self.original, **{"from": "role:other"})},
            {"letter": dict(self.original, id="probe-2", to=["all"], cc=[bridge.ADDRESS])},
        ]
        with patch.object(bridge, "connect") as connect:
            bridge.sweep(self.args, self.client, self.journal)
        connect.assert_not_called()
        self.assertEqual(self.client.letter.call_count, 2)


if __name__ == "__main__":
    unittest.main()
