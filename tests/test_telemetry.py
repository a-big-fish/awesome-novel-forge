import json
import tempfile
import time
import unittest
from pathlib import Path

from market.telemetry import ResourceRecorder


class TelemetryTests(unittest.TestCase):
    def test_recorder_writes_samples_events_and_summary(self):
        def sample(_work_dir):
            return {"available_gb": 3.5, "commit_headroom_gb": 12,
                    "cpu_percent": 42, "disk_free_gb": 100}

        def processes(_pid):
            return {"count": 3, "private_mb": 230, "working_set_mb": 280}

        with tempfile.TemporaryDirectory() as directory:
            recorder = ResourceRecorder(Path(directory), Path(directory), 7, 2, "headed",
                                        interval=0.02, sample_func=sample, process_func=processes)
            recorder.start()
            recorder.event(board="male-read", progress={"status": "running"})
            recorder.event(phase="analyze")
            time.sleep(0.07)
            summary = recorder.stop("done")
            records = [json.loads(line) for line in recorder.samples_path.read_text(encoding="utf-8").splitlines()]
            self.assertGreaterEqual(summary["sample_count"], 2)
            self.assertEqual(summary["peak_process_private_mb"], 230)
            self.assertEqual(summary["min_available_gb"], 3.5)
            self.assertTrue(any(row["kind"] == "board" for row in records))
            self.assertTrue(any(row["kind"] == "phase" for row in records))
            self.assertEqual(json.loads(recorder.summary_path.read_text(encoding="utf-8"))["status"], "done")


if __name__ == "__main__":
    unittest.main()
