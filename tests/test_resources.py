import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import orchestrator.server as server
from market.resources import assess


GOOD = {"available_gb": 8, "commit_headroom_gb": 9,
        "cpu_percent": 20, "disk_free_gb": 100}


class ResourceTests(unittest.TestCase):
    def test_four_way_thresholds_depend_on_mode(self):
        data = {**GOOD, "available_gb": 5}
        self.assertTrue(assess(data, 4, "headed"))
        self.assertEqual(assess(data, 4, "http"), [])
        self.assertEqual(assess(data, 2, "headed"), [])

    def test_runtime_pressure_has_separate_emergency_line(self):
        data = {**GOOD, "available_gb": 1.5}
        self.assertTrue(assess(data, 4, "headed", runtime=True))
        self.assertEqual(assess({**GOOD, "available_gb": 3}, 4, "headed", runtime=True), [])

    def test_server_rejects_four_before_job_is_created(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "test.db"
            with patch.object(server, "DB", db), patch.object(
                server, "resource_snapshot", return_value={**GOOD, "available_gb": 3}
            ):
                with self.assertRaisesRegex(RuntimeError, "四开资源不足"):
                    server.create_market_job(module="platform", rank_workers=4, collector_mode="headed")
                self.assertFalse(db.exists())

    def test_user_cancel_reaches_terminal_status(self):
        class WaitingRunner:
            def __init__(self, **_kwargs):
                pass

            def run(self, job, _on_event):
                started.set()
                job["cancel_event"].wait(3)
                raise RuntimeError("采集已停止")

        started = threading.Event()
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(server, "DB", Path(directory) / "test.db"), patch.object(
                server, "PLATFORM_REPORT_DIR", Path(directory) / "reports"
            ), patch.object(server, "MarketRunner", WaitingRunner):
                job_id = server.create_market_job(module="platform", rank_workers=2)
                self.assertTrue(started.wait(3))
                self.assertEqual(server.cancel_platform_job(job_id), "cancelling")
                for _ in range(50):
                    if server.market_jobs("platform")[0]["status"] == "cancelled":
                        break
                    time.sleep(0.02)
                self.assertEqual(server.market_jobs("platform")[0]["status"], "cancelled")


if __name__ == "__main__":
    unittest.main()
