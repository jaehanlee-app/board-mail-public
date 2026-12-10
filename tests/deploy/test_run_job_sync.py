"""deploy/macos/run_job.py — export 의 전체 --sync-status 패스는 1시간에 한 번만."""
import importlib.util
import io
import pathlib
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("run_job", ROOT / "deploy" / "macos" / "run_job.py")
run_job = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_job)


class FullSync(unittest.TestCase):
    def test_runs_once_per_hour(self):
        with tempfile.TemporaryDirectory() as t:
            appsup = pathlib.Path(t)
            log = io.StringIO()
            with mock.patch.object(run_job.subprocess, "call", return_value=0) as call:
                self.assertEqual(run_job.full_sync_pass(log, "/v", appsup, now=1000), 0)       # 첫 실행: 돈다
                self.assertEqual(call.call_count, 1)
                cmd = call.call_args[0][0]
                self.assertIn("--sync-status", cmd)
                self.assertNotIn("--state", cmd)                                                 # 전체 패스
                run_job.full_sync_pass(log, "/v", appsup, now=1000 + 100)                       # 100초 뒤: 안 돈다
                self.assertEqual(call.call_count, 1)
                import os
                os.utime(appsup / "export-fullsync.marker", (1000, 1000))
                run_job.full_sync_pass(log, "/v", appsup, now=1000 + run_job.FULL_SYNC_EVERY + 1)
                self.assertEqual(call.call_count, 2)                                             # 1시간 뒤: 또 돈다

    def test_failure_code_returned_but_marker_written(self):
        with tempfile.TemporaryDirectory() as t:
            appsup = pathlib.Path(t)
            with mock.patch.object(run_job.subprocess, "call", return_value=1):
                self.assertEqual(run_job.full_sync_pass(io.StringIO(), "/v", appsup, now=5), 1)
            self.assertTrue((appsup / "export-fullsync.marker").exists())      # 안 그러면 매 틱 전체를 돈다


if __name__ == "__main__":
    unittest.main()
