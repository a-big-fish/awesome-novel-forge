from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from pipeline.metrics import RequestMetrics, metrics_report, normalized_route
from pipeline.observability import PerformanceRecorder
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

    def test_normalized_route_handles_review_supervisor_lock_artifact_doc_and_consoles(self):
        self.assertEqual(
            normalized_route("/api/pipeline/global-reviews/review-abc"),
            "/api/pipeline/global-reviews/:id",
        )
        self.assertEqual(
            normalized_route("/api/pipeline/supervisors/supervisor-abc"),
            "/api/pipeline/supervisors/:id",
        )
        self.assertEqual(
            normalized_route("/api/pipeline/books/book-1/locks"),
            "/api/pipeline/books/:id/locks",
        )
        self.assertEqual(
            normalized_route("/api/pipeline/artifacts/artifact-abc"),
            "/api/pipeline/artifacts/:id",
        )
        self.assertEqual(
            normalized_route("/api/pipeline/documents/doc-abc"),
            "/api/pipeline/documents/:id",
        )
        self.assertEqual(
            normalized_route("/api/pipeline/consoles/proposal/abc"),
            "/api/pipeline/consoles/:kind/:id",
        )
        self.assertEqual(
            normalized_route("/api/pipeline/consoles/writing/run-abc"),
            "/api/pipeline/consoles/:kind/:id",
        )

    def test_metrics_report_includes_performance_setup_reviews_and_supervisor(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = PipelineStore(Path(tmp) / "db.sqlite3")
            book_dir = Path(tmp) / "book"
            book_dir.mkdir()
            book = store.create_book(title="指标", directory=book_dir)
            perf = PerformanceRecorder(store)
            perf.record("http.request", 12.0, metadata={"route": "GET /api/pipeline/health"})
            jobs = {
                "setup-1": {
                    "action": "download_publisher",
                    "state": "succeeded",
                    "created_at": "2026-01-01T00:00:00+08:00",
                    "finished_at": "2026-01-01T00:00:10+08:00",
                },
                "setup-2": {
                    "action": "download_publisher",
                    "state": "failed",
                    "created_at": "2026-01-01T00:00:00+08:00",
                    "finished_at": "2026-01-01T00:00:05+08:00",
                },
            }
            with store.transaction(immediate=True) as db:
                db.execute(
                    "INSERT INTO global_review_runs(id,book_id,status,instructions,created_at,finished_at)"
                    " VALUES(?,?,?,?,?,?)",
                    (
                        "review-1", book["id"], "succeeded", "",
                        "2026-01-01T00:00:00+08:00", "2026-01-01T00:00:20+08:00",
                    ),
                )
                db.execute(
                    "INSERT INTO supervisor_sessions(id,book_id,status,max_batches,max_chapters,"
                    "batches_started,chapters_started,interval_seconds,backoff_seconds,"
                    "consecutive_failures,created_at,updated_at,request_id)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        "supervisor-1", book["id"], "active", 3, 9, 2, 6, 5, 30, 0,
                        "2026-01-01T00:00:00+08:00", "2026-01-01T00:00:00+08:00", "req-1",
                    ),
                )
            report = metrics_report(
                SimpleNamespace(
                    store=store,
                    metrics=RequestMetrics(),
                    perf=perf,
                    setup_manager=SimpleNamespace(jobs=jobs),
                )
            )
            self.assertEqual(report["performance"][0]["name"], "http.request")
            setup = {(row["action"], row["state"]): row for row in report["setup"]}
            self.assertEqual(setup[("download_publisher", "succeeded")]["count"], 1)
            self.assertEqual(setup[("download_publisher", "succeeded")]["avg_seconds"], 10.0)
            self.assertEqual(setup[("download_publisher", "failed")]["avg_seconds"], 5.0)
            self.assertEqual(report["global_reviews"]["total"], 1)
            self.assertEqual(report["global_reviews"]["statuses"], {"succeeded": 1})
            self.assertEqual(report["global_reviews"]["avg_seconds"], 20.0)
            self.assertEqual(report["supervisor"]["total"], 1)
            self.assertEqual(report["supervisor"]["statuses"], {"active": 1})
            self.assertEqual(report["supervisor"]["batches_started"], 2)
            self.assertEqual(report["supervisor"]["chapters_started"], 6)
            self.assertNotIn(str(book_dir), str(report))

    def test_metrics_report_snapshots_setup_jobs_under_manager_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = PipelineStore(Path(tmp) / "db.sqlite3")
            entered = []

            class FakeLock:
                def __enter__(self):
                    entered.append(True)
                    return self

                def __exit__(self, *exc):
                    return False

            jobs = {
                "setup-1": {
                    "action": "install_node",
                    "state": "succeeded",
                    "created_at": "2026-01-01T00:00:00+08:00",
                    "finished_at": "2026-01-01T00:00:02+08:00",
                }
            }
            report = metrics_report(
                SimpleNamespace(
                    store=store,
                    metrics=RequestMetrics(),
                    setup_manager=SimpleNamespace(jobs=jobs, lock=FakeLock()),
                )
            )
            self.assertTrue(entered)
            self.assertEqual(report["setup"][0]["action"], "install_node")
            self.assertEqual(report["setup"][0]["count"], 1)

    def test_metrics_report_does_not_crash_when_setup_jobs_mutate_without_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = PipelineStore(Path(tmp) / "db.sqlite3")

            class MutatingJobs(dict):
                def values(self):
                    for value in super().values():
                        yield value
                        self["setup-extra"] = {"action": "install_node", "state": "queued"}

            jobs = MutatingJobs(
                {
                    "setup-1": {
                        "action": "install_node",
                        "state": "succeeded",
                        "created_at": "2026-01-01T00:00:00+08:00",
                        "finished_at": "2026-01-01T00:00:02+08:00",
                    }
                }
            )
            report = metrics_report(
                SimpleNamespace(
                    store=store,
                    metrics=RequestMetrics(),
                    setup_manager=SimpleNamespace(jobs=jobs),
                )
            )
            self.assertIsInstance(report["setup"], list)


if __name__ == "__main__":
    unittest.main()
