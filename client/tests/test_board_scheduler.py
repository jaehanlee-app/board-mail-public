# -*- coding: utf-8 -*-
"""예약 편지 시험 — 실제 게시판과 launchd 없이 FakeServer만 사용."""
import json
import os
import sys
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import board_common as bc
import board_scheduler as scheduler
import fake_server
from fake_server import FakeServer
from test_client import Base, ME, OTHER, TOK, call


def at(time):
    return scheduler.parse_time("2026-12-21T" + time)


class CronTest(unittest.TestCase):
    def test_fields(self):
        for field, expected in [
            ("*", range(60)), ("5", [5]), ("1,3,8", [1, 3, 8]),
            ("1-4", range(1, 5)), ("*/15", [0, 15, 30, 45]),
            ("2-8/3", [2, 5, 8]), ("51/3", [51, 54, 57]),
        ]:
            with self.subTest(field=field):
                self.assertEqual(scheduler.parse_field(field, 0, 59), set(expected))

    def test_weekdays_and_or(self):
        sunday = scheduler.parse_time("2026-12-20T09:00")
        monday = at("09:00")
        for expr in ("0 9 * * 0", "0 9 * * 7", "0 9 21 * 7"):
            self.assertTrue(scheduler.Cron(expr).matches_day(sunday.date()))
        self.assertTrue(scheduler.Cron("0 9 21 * 7").matches_day(monday.date()))
        self.assertFalse(scheduler.Cron("0 9 * * 7").matches_day(monday.date()))
        self.assertFalse(scheduler.Cron("0 9 20 * *").matches_day(monday.date()))

    def test_invalid(self):
        for expr in ("@daily", "0 9 * JAN *", "0 9 * * MON", "60 9 * * *",
                     "0 24 * * *", "0 9 0 * *", "0 9 * 13 *", "0 9 * * 8",
                     "*/0 * * * *", "9-2 * * * *", "1,,2 * * * *", "* * * *"):
            with self.subTest(expr=expr), self.assertRaises(ValueError):
                scheduler.Cron(expr)

    def test_next_times(self):
        self.assertEqual(scheduler.Cron("*/5 9 * * *").next_times(at("09:01")),
                         [at("09:05"), at("09:10"), at("09:15")])
        leap = scheduler.Cron("0 0 29 2 *").next_times(at("09:00"))
        self.assertEqual([t.year for t in leap], [2028, 2032, 2036])
        self.assertEqual(scheduler.Cron("0 0 31 2 *").next_times(at("09:00")), [])


class SchedulerTest(Base):
    def setUp(self):
        super().setUp()
        self.env["BOARD_MAIL_TOKEN"] = os.environ.pop("BOARD_MAIL_TOKEN", None)
        self.server = FakeServer(TOK).__enter__()
        self.addCleanup(self.server.stop)
        os.environ["BOARD_URL"] = self.server.url
        for token, addr in TOK.items():
            self.write("cfg/tokens/" + bc.url_addr(addr), token)
        self.job = {"name": "daily", "cron": "* * * * *", "from": OTHER,
                    "to": [ME], "cc": [], "subject": "[예약] {date} {unknown}",
                    "body": "{yymmdd} {time} {weekday} {name}",
                    "impact": "medium", "for_program": "teams"}
        self.path = os.path.join(bc.config_dir(), "state", "scheduler.json")
        self.configure(self.job)

    def configure(self, *jobs):
        self.config = self.write("jobs.json", json.dumps({"jobs": jobs}))

    def run_at(self, time, *flags):
        code, out, err = call(scheduler.main, ["--config", self.config,
                                                "--now", "2026-12-21T" + time, *flags])
        for token in TOK:
            self.assertNotIn(token, out + err)
        return code, out

    def state(self):
        return bc.load_json(self.path, {})

    def ids(self):
        return [l["id"] for l in self.server.store.letters]

    def test_on_time_and_templates(self):
        self.assertEqual(self.run_at("09:00:45")[0], 0)
        self.assertEqual(self.ids(), ["261221-0900_sched_daily"])
        letter = self.server.store.letters[0]
        self.assertEqual(letter["subject"], "[예약] 2026-12-21 {unknown}")
        self.assertEqual(letter["body_md"], "> 예약 편지(자동) — daily · 2026-12-21 09:00 KST\n\n261221 09:00 월 daily")
        for token in TOK:
            self.assertNotIn(token, json.dumps(letter) + json.dumps(self.state()))
        self.assertEqual(self.run_at("09:00:59")[0], 0)
        self.assertEqual(len(self.server.store.requests), 1)
        self.assertEqual(self.state()["daily"]["last_fired"], "2026-12-21T09:00+09:00")

    def test_duplicate_server(self):
        self.run_at("09:00")
        os.unlink(self.path)
        code, out = self.run_at("09:00")
        self.assertEqual(code, 0)
        self.assertIn("중복 무시", out)
        self.assertEqual(len(self.ids()), 1)

    def test_catchup(self):
        self.run_at("08:57")
        self.run_at("09:02")
        self.assertEqual(self.ids(), ["261221-" + t + "_sched_daily"
                                     for t in ("0857", "0858", "0859", "0900", "0901", "0902")])

    def test_expired(self):
        self.configure(dict(self.job, max_catchup_minutes=2))
        self.run_at("08:57")
        code, out = self.run_at("09:02")
        self.assertEqual(code, 0)
        self.assertEqual(out.count("⏹ 놓침"), 2)
        self.assertEqual(len(self.ids()), 4)

    def test_500_retry(self):
        self.run_at("09:00")
        prior = self.state()
        self.server.store.fail_next = 1
        self.assertEqual(self.run_at("09:02")[0], 1)
        self.assertEqual(self.state(), prior)
        self.assertEqual(self.run_at("09:03")[0], 0)
        self.assertEqual(len(self.ids()), 4)

    def test_unreachable_first_run(self):
        with FakeServer(TOK) as offline:
            url = offline.url
        os.environ["BOARD_URL"] = url
        self.assertEqual(self.run_at("09:00")[0], 1)
        os.environ["BOARD_URL"] = self.server.url
        self.assertEqual(self.run_at("09:01")[0], 0)
        self.assertEqual(len(self.ids()), 2)

    def test_400_moves_on(self):
        original = fake_server.make_handler

        def handler(store):
            class RejectOnce(original(store)):
                def do_POST(self):
                    if not store.requests:
                        store.requests.append(("POST", self.path, ""))
                        return self._err(400, "unknown_recipient tok-infra")
                    return super().do_POST()
            return RejectOnce

        with patch.object(fake_server, "make_handler", handler):
            with FakeServer(TOK) as server:
                os.environ["BOARD_URL"] = server.url
                self.assertEqual(self.run_at("09:00")[0], 2)
                self.assertEqual(self.state()["daily"]["last_fired"], "2026-12-21T09:00+09:00")
                self.assertEqual(self.run_at("09:01")[0], 0)
                self.assertEqual(len(server.store.letters), 1)

    def test_invalid_job_isolated(self):
        self.configure(dict(self.job, name="bad", cron="@daily"), self.job)
        code, out = self.run_at("09:00")
        self.assertEqual(code, 2)
        self.assertIn("cron", out)
        self.assertEqual(len(self.ids()), 1)

    def test_dry_run_and_list(self):
        code, out = self.run_at("09:00", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("(시험)", out)
        code, out = self.run_at("09:00", "--list")
        self.assertEqual(code, 0)
        for t in ("09:01", "09:02", "09:03"):
            self.assertIn(t, out)
        self.assertFalse(os.path.exists(os.path.dirname(self.path)))
        self.assertEqual(self.server.store.requests, [])
        self.run_at("09:00")
        previous = self.state()
        self.run_at("09:02", "--dry-run")
        self.run_at("09:02", "--list")
        self.assertEqual(self.state(), previous)
        self.assertEqual(len(self.server.store.requests), 1)

    def test_disabled_and_missing_token(self):
        self.configure(dict(self.job, name="inactive", enabled=False),
                       dict(self.job, name="missing", **{"from": "role:unknown"}), self.job)
        self.assertEqual(self.run_at("09:00")[0], 2)
        self.assertEqual(len(self.ids()), 1)
        self.assertNotIn("inactive", self.state())

    def test_lock(self):
        import fcntl
        os.makedirs(os.path.dirname(self.path))
        with open(os.path.join(os.path.dirname(self.path), "scheduler.lock"), "a") as holder:
            fcntl.flock(holder, fcntl.LOCK_EX)
            self.assertEqual(self.run_at("09:00"), (0, ""))
        self.assertEqual(self.server.store.requests, [])
        self.assertFalse(os.path.exists(self.path))


if __name__ == "__main__":
    unittest.main()
