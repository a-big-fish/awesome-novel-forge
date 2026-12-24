from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from pipeline.metrics import RequestMetrics, metrics_report, normalized_route
from pipeline.store import PipelineStore


class MetricsTests(unittest.TestCase):
    def test_routes_normalize_dynamic_ids_and_report_errors_p95_without_paths(self):
        metrics = RequestMetrics()
        for seconds, code in [(0.1, 200), (0.2, 200), (0.4, 400)]:
            metrics.record("GET", "/api/pipeline/books/book-c955ddc4fe8b471bb6d8114c32a404da?x=1", code, seconds)
        rows = metrics.snapshot()
        self.assertEqual(rows[0]["route"], "GET /api/pipeline/books/:id")
        self.assertEqual((rows[0]["count"], rows[0]["errors"]), (3, 1))
        self.assertNotIn("c955ddc", str(rows))
        self.assertEqual(normalized_route("/api/pipeline/writing-runs/run-abc"), "/api/pipeline/writing-runs/:id")
        with tempfile.TemporaryDirectory() as tmp:
            store = PipelineStore(Path(tmp) / "db.sqlite3")
            report = metrics_report(SimpleNamespace(store=store, metrics=metrics))
            self.assertEqual(report["http"][0]["route"], "GET /api/pipeline/books/:id")
            self.assertFalse(report["first_output_latency"]["available"])


if __name__ == "__main__":
    unittest.main()
