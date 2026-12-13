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
            active_since=None, allowed_sender=bridge.SENDER,
            snapshot=Path(directory.name) / "letter.md",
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

    def enable_staff_mode(self):
        self.args.active_since = bridge.bc.parse_time("2026-12-13T12:00:00+09:00")
        self.args.probe_id = []
        self.original["created_at"] = "2026-12-13T03:00:01Z"

    def test_staff_mode_requires_fresh_direct_authenticated_letter(self):
        self.enable_staff_mode()
        self.assertTrue(bridge.is_allowed(self.args, self.original))
        for changes in (
            {"from": "role:other"},
            {"to": ["all", bridge.ADDRESS]},
            {"to": ["all"], "cc": [bridge.ADDRESS]},
            {"created_at": "2026-12-13T02:59:59Z"},
            {"created_at": None},
        ):
            with self.subTest(changes=changes):
                self.assertFalse(bridge.is_allowed(self.args, dict(self.original, **changes)))

    def test_staff_mode_snapshots_body_and_keeps_summary_in_chat(self):
        self.enable_staff_mode()
        self.client.all_letters.return_value = ([{"id": "probe-1"}], None)
        self.client.letter.return_value = {"letter": self.original}
        self.turn["items"][-1]["text"] = "내부 요약\n" + bridge.WAKE_RESPONSE

        def start(prompt, delivery_id):
            self.assertNotIn(self.original["body_md"], prompt)
            self.assertEqual(self.args.snapshot.read_text(), self.original["body_md"])
            self.assertEqual(self.args.snapshot.stat().st_mode & 0o777, 0o600)
            return {"id": "turn-1", "status": "inProgress"}

        self.app.start.side_effect = start
        with patch.object(bridge, "connect") as connect:
            connect.return_value.__enter__.return_value = self.app
            bridge.sweep(self.args, self.client, self.journal)
        self.assertFalse(self.args.snapshot.exists())
        sent = self.client.post.call_args.args[0]
        self.assertNotIn("내부 요약", sent["body_md"])
        self.assertIn(bridge.WAKE_RESPONSE, sent["body_md"])
        self.client.ack.assert_called_once_with("probe-1")

    def test_staff_mode_rejects_confirmation_without_summary(self):
        self.enable_staff_mode()
        self.turn["items"][-1]["text"] = bridge.WAKE_RESPONSE
        with self.assertRaisesRegex(bridge.BridgeError, "합의된 확인 응답"):
            self.deliver()
        self.client.ack.assert_not_called()


if __name__ == "__main__":
    unittest.main()
