from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from pipeline.documents import DocumentService
from pipeline.metrics import RequestMetrics, metrics_report
from pipeline.observability import PerformanceRecorder
from pipeline.store import PipelineStore


class PerformanceSmokeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.book_dir = self.root / "book"
        (self.book_dir / "设定").mkdir(parents=True)
        (self.book_dir / "设定" / "人物卡.md").write_text(
            "# 人物卡：林舟\n\n姓名：林舟\n别名：小舟\n", encoding="utf-8"
        )
        self.store = PipelineStore(self.root / "pipeline.db")
        self.book = self.store.create_book(title="性能冒烟测试书", directory=self.book_dir)
        self.book_id = self.book["id"]
        self.documents = DocumentService(self.store)
        self.perf = PerformanceRecorder(self.store)

    def tearDown(self):
        self.tmp.cleanup()

    def test_fifty_document_saves_are_recorded_and_metrics_report_has_sections(self):
        started = time.perf_counter()
        for index in range(50):
            with self.perf.timer(
                "documents.save", book_id=self.book_id, metadata={"index": index}
            ) as details:
                details["source"] = "manual"
                self.documents.save(
                    self.book_id,
                    "设定/人物卡.md",
                    f"# 人物卡：林舟\n\n姓名：林舟\n版本：{index}\n",
                    request_id=f"perf-save-{index}",
                )
        elapsed = time.perf_counter() - started
        self.assertLess(
            elapsed, 10.0, f"50 次文档保存耗时 {elapsed:.2f}s，超过宽松本地阈值"
        )

        rows = [
            row
            for row in self.perf.recent(limit=100)
            if row["name"] == "documents.save"
        ]
        self.assertEqual(len(rows), 50)
        summary = {row["name"]: row for row in self.perf.summary()}
        self.assertIn("documents.save", summary)
        self.assertEqual(summary["documents.save"]["count"], 50)
        self.assertIn("p95_ms", summary["documents.save"])
        self.assertGreaterEqual(summary["documents.save"]["p95_ms"], 0.0)
        self.assertGreaterEqual(summary["documents.save"]["avg_ms"], 0.0)

        server = SimpleNamespace(
            store=self.store,
            perf=self.perf,
            metrics=RequestMetrics(),
            setup_manager=None,
        )
        report = metrics_report(server)
        for key in ("performance", "setup", "global_reviews", "supervisor"):
            self.assertIn(key, report)
        names = {row["name"] for row in report["performance"]}
        self.assertIn("documents.save", names)
        self.assertEqual(report["global_reviews"]["total"], 0)
        self.assertEqual(report["supervisor"]["total"], 0)
        self.assertEqual(report["setup"], [])


if __name__ == "__main__":
    unittest.main()
