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
            {"to": ["all"], "cc": [bridge.ADDRESS]},
            {"created_at": "2026-12-13T02:59:59Z"},
            {"created_at": None},
        ):
            with self.subTest(changes=changes):
                self.assertFalse(bridge.is_allowed(self.args, dict(self.original, **changes)))

    def test_staff_mode_accepts_multi_recipient_letter_but_not_cc_or_broadcast_only(self):
        self.enable_staff_mode()
        self.args.workspace = object()                       # 직원(route) 모드
        self.args.address = bridge.ADDRESS
        self.args.senders = {self.original["from"]}
        self.assertTrue(bridge.is_allowed(self.args, dict(self.original, to=["all", bridge.ADDRESS])))
        self.assertTrue(bridge.is_allowed(self.args, dict(self.original, to=[bridge.ADDRESS, "role:other"])))
        self.assertFalse(bridge.is_allowed(self.args, dict(self.original, to=["role:other"], cc=[bridge.ADDRESS])))
        self.assertFalse(bridge.is_allowed(self.args, dict(self.original, to=["all"])))

    def test_repeated_failures_back_off_and_notice_is_printed_once(self):
        import io
        from contextlib import redirect_stderr
        bridge.RETRY.clear()
        key = ("role:x", "L1")
        out = io.StringIO()
        with redirect_stderr(out):
            for n in range(1, 5):
                bridge.note_failure(key, "thread/resume -32600 active writer", now=100.0)
        self.assertEqual(out.getvalue().count("대화창을 닫아라"), 1)
        fails, until = bridge.RETRY[key]
        self.assertEqual(fails, 4)
        self.assertEqual(until, 100.0 + 30 * 2 ** 3)
        bridge.RETRY.clear()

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

    def staff_route(self):
        self.enable_staff_mode()
        self.args.address = "proj:p60@dev1"
        self.args.senders = frozenset(["role:lead", "role:r27"])
        self.args.workspace = SimpleNamespace(cwd="/example", roots=["/example"])
        self.original.update({"to": [self.args.address], "from": "role:r27"})

    def test_own_site_default_is_exact_and_existing(self):
        site = self.args.snapshot.parent / "site"
        site.mkdir()
        own = site / "@proj_kbo-npb-01@dev1"
        own.mkdir()
        other = site / "@proj_kbo-npb-02@dev1"
        other.mkdir()
        with patch.object(bridge, "SITE_ROOT", site):
            self.assertEqual(bridge.own_site_root("proj:p60@dev1"), str(own.resolve()))
            self.assertIsNone(bridge.own_site_root("proj:missing"))
            alias = site / "@proj_alias"
            alias.symlink_to(other, target_is_directory=True)
            self.assertIsNone(bridge.own_site_root("proj:alias"))
            config = site / "config.json"
            config.write_text(json.dumps({"codex": sys.executable, "routes": [{
                "address": "proj:p60@dev1", "thread_id": self.args.thread_id,
                "allowed_senders": ["role:lead"],
                "active_since": "2026-12-14T12:00:00+09:00",
                "cwd": str(site.parent),
            }]}))
            _, routes = bridge.read_config(config, site)
            self.assertEqual(routes["proj:p60@dev1"].workspace.roots,
                             [str(site.parent.resolve()), str(own.resolve())])

    def test_staff_config_isolates_routes_and_rejects_shared_uuid(self):
        workspace = str(self.args.snapshot.parent)
        path = self.args.snapshot.with_suffix(".json")
        route = {
            "address": "proj:p60@dev1", "thread_id": self.args.thread_id,
            "allowed_senders": ["role:lead"], "active_since": "2026-12-14T12:00:00+09:00",
            "cwd": workspace,
        }
        another = dict(route, address="proj:p61@dev1", thread_id=str(uuid.uuid4()))
        data = {"codex": sys.executable, "max_workers": 1, "routes": [route, another]}
        path.write_text(json.dumps(data))
        maximum, routes = bridge.read_config(path, path.parent)
        self.assertEqual(maximum, 1)
        self.assertEqual(len({args.snapshot for args in routes.values()}), 2)
        another["thread_id"] = route["thread_id"]
        path.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "유일"):
            bridge.read_config(path, path.parent)

    def test_roster_refresh_keeps_last_good_list(self):
        path = self.args.snapshot.with_suffix(".md")
        roster = bridge.RosterSenders(path)
        path.write_text("| `role:lead` | x | x | x | x | 재직 | x |\n"
                        "| `proj:retired` | x | x | x | x | 퇴직 | x |\n")
        self.assertEqual(roster.refresh(), {"role:lead"})
        path.write_text("| `proj:new@dev1` | x | x | x | x | 재직 | x |\n")
        self.assertEqual(roster.refresh(), {"proj:new@dev1"})
        path.unlink()
        self.assertEqual(roster.refresh(), {"proj:new@dev1"})

    def test_roster_initial_failure_is_closed(self):
        roster = bridge.RosterSenders(self.args.snapshot.with_suffix(".missing"))
        self.assertEqual(roster.refresh(), set())

    def test_work_receipt_is_sent_by_worker_and_verified_before_ack(self):
        self.staff_route()
        self.assertTrue(bridge.is_allowed(self.args, self.original))
        self.assertFalse(bridge.is_allowed(self.args, dict(self.original, **{"from": "role:other"})))

        def receipt(lid):
            return {"id": lid, "from": self.args.address, "to": [self.original["from"]],
                    "meta": {"in_reply_to": self.original["id"]}}

        self.client.letter.side_effect = receipt
        self.deliver()
        self.client.post.assert_not_called()
        self.client.ack.assert_called_once_with("probe-1")
        prompt = self.app.start.call_args.args[0]
        self.assertIn(self.client.letter.call_args.args[0], prompt)
        self.assertNotIn(self.original["body_md"], prompt)

    def test_completed_worker_without_sent_reply_stays_unread(self):
        self.staff_route()
        self.client.letter.side_effect = bridge.bc.ApiError(404, "missing")
        with self.assertRaisesRegex(bridge.BridgeError, "회신이 확인되지"):
            self.deliver()
        self.client.ack.assert_not_called()
        self.client.post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
