from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pipeline.observability import (
    PerformanceRecorder,
    StructuredLogger,
    default_logger,
    redact,
)
from pipeline.store import PipelineStore


class RedactTests(unittest.TestCase):
    def test_redacts_nested_sensitive_keys_and_sk_patterns(self):
        payload = {
            "api_key": "abc",
            "APIKEY": "abc",
            "token": "t",
            "secret": "s",
            "Authorization": "Bearer x",
            "cookie": "c",
            "password": "p",
            "key": "k",
            "nested": {
                "client_secret": "x",
                "x-api-key": "y",
                "set-cookie": "z",
                "items": [{"access_token": "y"}, "sk-abcdef123456"],
            },
            "safe": "hello",
            "monkey": "keep",
            "keyboard": "keep",
            "sort_key": "keep",
            "note": "prefix sk-live-1234567890 suffix",
        }
        result = redact(payload)
        for name in ["api_key", "APIKEY", "token", "secret", "Authorization", "cookie", "password", "key"]:
            self.assertEqual(result[name], "[REDACTED]")
        self.assertEqual(result["nested"]["client_secret"], "[REDACTED]")
        self.assertEqual(result["nested"]["x-api-key"], "[REDACTED]")
        self.assertEqual(result["nested"]["set-cookie"], "[REDACTED]")
        self.assertEqual(result["nested"]["items"][0]["access_token"], "[REDACTED]")
        self.assertEqual(result["nested"]["items"][1], "[REDACTED]")
        self.assertEqual(result["safe"], "hello")
        self.assertEqual(result["monkey"], "keep")
        self.assertEqual(result["keyboard"], "keep")
        self.assertEqual(result["sort_key"], "keep")
        self.assertNotIn("sk-live", result["note"])
        self.assertNotIn("sk-abcdef", json.dumps(result))
        # 入参不被修改
        self.assertEqual(payload["api_key"], "abc")
        self.assertEqual(payload["nested"]["items"][1], "sk-abcdef123456")

    def test_redacts_lists_tuples_and_unknown_objects(self):
        result = redact({"values": ("sk-abcdef123456", {"token": "t"}), "path": Path("C:/x")})
        self.assertEqual(result["values"][0], "[REDACTED]")
        self.assertEqual(result["values"][1]["token"], "[REDACTED]")
        self.assertIsInstance(result["path"], str)

    def test_redacts_camel_case_keys_and_bearer_or_assignment_text(self):
        result = redact(
            {
                "accessToken": "a",
                "clientSecret": "b",
                "refreshToken": "c",
                "nested": {"accessToken": "d", "safeKey": "keep"},
                "note": "Authorization: Bearer abcdef123456 and api_key=secret123&x=1",
                "query": "access_token=token456&refresh_token=token789",
            }
        )
        self.assertEqual(result["accessToken"], "[REDACTED]")
        self.assertEqual(result["clientSecret"], "[REDACTED]")
        self.assertEqual(result["refreshToken"], "[REDACTED]")
        self.assertEqual(result["nested"]["accessToken"], "[REDACTED]")
        self.assertEqual(result["nested"]["safeKey"], "keep")
        self.assertNotIn("abcdef123456", result["note"])
        self.assertNotIn("secret123", result["note"])
        self.assertIn("Bearer [REDACTED]", result["note"])
        self.assertIn("api_key=[REDACTED]", result["note"])
        self.assertNotIn("token456", result["query"])
        self.assertNotIn("token789", result["query"])


class StructuredLoggerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "logs" / "pipeline.jsonl"
        self.logger = StructuredLogger(self.path)

    def test_writes_jsonl_fields_and_tail_filters(self):
        self.logger.log(
            "info",
            "run.started",
            request_id="req-1",
            book_id="book-1",
            run_id="run-1",
            api_key="sk-secret-123456",
        )
        self.logger.log("ERROR", "run.failed", request_id="req-2", detail="token sk-abcdef123456 leaked")
        self.logger.log("info", "run.finished", request_id="req-3")

        lines = self.path.read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 3)
        first = json.loads(lines[0])
        self.assertEqual(first["level"], "INFO")
        self.assertEqual(first["event"], "run.started")
        self.assertEqual(first["request_id"], "req-1")
        self.assertEqual(first["book_id"], "book-1")
        self.assertEqual(first["run_id"], "run-1")
        self.assertEqual(first["api_key"], "[REDACTED]")
        self.assertIn("ts", first)

        raw = self.path.read_text(encoding="utf-8")
        self.assertNotIn("sk-secret", raw)
        self.assertNotIn("sk-abcdef", raw)

        tail = self.logger.tail()
        self.assertEqual([item["id"] for item in tail["items"]], [1, 2, 3])
        self.assertFalse(tail["truncated"])

        errors = self.logger.tail(level="error")
        self.assertEqual([item["event"] for item in errors["items"]], ["run.failed"])

        filtered = self.logger.tail(event="run.finished")
        self.assertEqual([item["id"] for item in filtered["items"]], [3])

        after = self.logger.tail(after_id=1)
        self.assertEqual([item["id"] for item in after["items"]], [2, 3])

        limited = self.logger.tail(limit=2)
        self.assertEqual([item["id"] for item in limited["items"]], [2, 3])
        self.assertTrue(limited["truncated"])

    def test_rotation_keeps_backups(self):
        logger = StructuredLogger(self.path, max_bytes=200, backups=2)
        for index in range(10):
            logger.log("info", "tick", index=index, payload="x" * 60)
        self.assertTrue(self.path.exists())
        self.assertTrue(self.path.with_name("pipeline.jsonl.1").exists())
        self.assertTrue(self.path.with_name("pipeline.jsonl.2").exists())
        self.assertFalse(self.path.with_name("pipeline.jsonl.3").exists())
        self.assertLessEqual(self.path.stat().st_size, 200)

    def test_tail_skips_malformed_lines(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            '{"ts":"x","level":"INFO","event":"ok"}\n'
            "not json\n"
            "[1,2]\n"
            '{"ts":"y","level":"ERROR","event":"bad"}\n',
            encoding="utf-8",
        )
        result = self.logger.tail()
        self.assertEqual([item["id"] for item in result["items"]], [1, 4])
        self.assertEqual(result["items"][1]["event"], "bad")

    def test_tail_missing_file_is_empty(self):
        result = self.logger.tail()
        self.assertEqual(result, {"items": [], "truncated": False})

    def test_default_logger_path(self):
        logger = default_logger(Path(self.tmp.name))
        self.assertEqual(
            logger.path,
            Path(self.tmp.name) / ".pipeline-runtime" / "logs" / "pipeline.jsonl",
        )


class PerformanceRecorderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = PipelineStore(Path(self.tmp.name) / "pipeline.db")
        self.recorder = PerformanceRecorder(self.store)

    def test_record_timer_summary_and_recent(self):
        self.recorder.record(
            "http.request",
            12.5,
            book_id="book-1",
            run_id="run-1",
            metadata={"route": "GET /api/pipeline/books", "api_key": "sk-secret-123456"},
        )
        with self.recorder.timer(
            "writing.execute",
            book_id="book-1",
            run_id="run-1",
            metadata={"mode": "drafting"},
        ) as details:
            details["chapters"] = 3
        self.recorder.record("writing.execute", 30.0, metadata={"mode": "revision"})

        recent = self.recorder.recent()
        self.assertEqual(len(recent), 3)
        self.assertEqual(recent[0]["name"], "writing.execute")
        self.assertEqual(recent[0]["metadata"]["mode"], "revision")
        self.assertEqual(recent[1]["metadata"]["chapters"], 3)
        self.assertEqual(recent[2]["metadata"]["api_key"], "[REDACTED]")
        self.assertNotIn("sk-secret", json.dumps(recent))

        summary = {row["name"]: row for row in self.recorder.summary()}
        self.assertEqual(summary["http.request"]["count"], 1)
        self.assertEqual(summary["writing.execute"]["count"], 2)
        self.assertEqual(summary["writing.execute"]["max_ms"], 30.0)
        self.assertIn("last_at", summary["writing.execute"])
        self.assertGreaterEqual(summary["writing.execute"]["avg_ms"], 0)
        self.assertGreaterEqual(summary["writing.execute"]["p95_ms"], 0)

    def test_timer_records_error_metadata(self):
        with self.assertRaises(RuntimeError):
            with self.recorder.timer("gate.evaluate") as details:
                details["gate"] = "g1"
                raise RuntimeError("boom")
        rows = self.recorder.recent()
        self.assertEqual(rows[0]["name"], "gate.evaluate")
        self.assertEqual(rows[0]["metadata"]["gate"], "g1")
        self.assertEqual(rows[0]["metadata"]["error"], "RuntimeError")

    def test_record_prunes_old_rows_and_keeps_configured_max_rows(self):
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "INSERT INTO performance_checkpoints(name,duration_ms,metadata_json,created_at)"
                " VALUES(?,?,?,?)",
                ("http.request", 1.0, "{}", "2000-01-01T00:00:00+08:00"),
            )
        self.recorder.record("http.request", 2.0)
        self.assertEqual(
            [row["name"] for row in self.recorder.recent()],
            ["http.request"],
        )
        self.assertEqual(self.recorder.recent()[0]["duration_ms"], 2.0)

        limited = PerformanceRecorder(self.store, max_rows=3)
        for index in range(5):
            limited.record("writing.execute", float(index))
        rows = limited.recent(limit=10)
        self.assertEqual(len(rows), 3)
        self.assertEqual([row["duration_ms"] for row in rows], [4.0, 3.0, 2.0])


if __name__ == "__main__":
    unittest.main()
