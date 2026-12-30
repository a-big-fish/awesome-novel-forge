from __future__ import annotations

import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from pipeline.errors import ConflictError, NotFoundError, ValidationError
from pipeline.store import PipelineStore
from pipeline.supervisor import SESSION_FIELDS, SupervisorService


class FakeClock:
    def __init__(self, value: str = "2026-01-01T00:00:00+08:00"):
        self.value = value

    def __call__(self) -> str:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value = (datetime.fromisoformat(self.value) + timedelta(seconds=seconds)).isoformat()


class FakeWritingService:
    """只实现监督器需要的两个方法；不提供 approve/review/publish。"""

    def __init__(self, store=None):
        self.store = store
        self.runs: list[dict] = []
        self.calls: list[dict] = []
        self.failures: list[Exception] = []
        self.continue_done = False
        self._counter = 0

    def add_run(self, run_id: str, *, status: str = "approved", mode: str = "drafting", book_id: str | None = None):
        run = {"id": run_id, "book_id": book_id, "status": status, "mode": mode}
        self.runs.insert(0, run)
        return run

    def list_for_book(self, book_id: str):
        return [dict(run) for run in self.runs if run["book_id"] == book_id]

    def continue_next(self, run_id: str, *, request_id: str, max_chapters=None, max_total_chapters=None):
        payload = {
            "run_id": run_id,
            "max_chapters": max_chapters,
            "max_total_chapters": max_total_chapters,
        }
        if self.store is not None:
            cached = self.store.run_command(request_id, "writing.run.continue_next", payload)
            if cached is not None:
                return cached
        self.calls.append(
            {
                "run_id": run_id,
                "request_id": request_id,
                "max_chapters": max_chapters,
                "max_total_chapters": max_total_chapters,
            }
        )
        if self.failures:
            raise self.failures.pop(0)
        parent = next((run for run in self.runs if run["id"] == run_id), None)
        self._counter += 1
        run = {
            "id": f"run-new-{self._counter}",
            "book_id": parent["book_id"] if parent else None,
            "status": "queued",
            "mode": "drafting",
            "parent_run_id": run_id,
        }
        self.runs.insert(0, run)
        if self.store is not None:
            self.store.save_command_result(request_id, "writing.run.continue_next", payload, run)
        self.continue_done = True
        return dict(run)


class SupervisorServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.store = PipelineStore(self.base / "pipeline.db")
        self.book_dir = self.base / "book"
        self.book_dir.mkdir()
        self.book = self.store.create_book(title="监督测试", directory=self.book_dir)
        self.book_id = self.book["id"]
        self.clock = FakeClock()
        self.fake = FakeWritingService(self.store)
        self.service = SupervisorService(self.store, self.fake, clock=self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def _events(self, kind: str):
        return [
            event
            for event in self.store.list_events(book_id=self.book_id, limit=1000)
            if event["kind"] == kind
        ]

    # ------------------------------------------------------------------ start
    def test_start_creates_active_session_and_is_idempotent(self):
        session = self.service.start(self.book_id, request_id="req-1")
        self.assertEqual(tuple(session), SESSION_FIELDS)
        self.assertEqual(session["status"], "active")
        self.assertEqual(session["max_batches"], 3)
        self.assertEqual(session["max_chapters"], 9)
        self.assertEqual(session["batches_started"], 0)
        self.assertEqual(session["chapters_started"], 0)
        self.assertEqual(session["consecutive_failures"], 0)
        self.assertEqual(session["next_run_at"], self.clock.value)
        self.assertEqual(session["request_id"], "req-1")
        self.assertIsNone(session["last_run_id"])
        self.assertIsNone(session["last_error"])

        again = self.service.start(self.book_id, request_id="req-1")
        self.assertEqual(again["id"], session["id"])
        self.assertEqual(len(self.service.list_for_book(self.book_id)), 1)
        self.assertEqual(len(self._events("supervisor.started")), 1)

        with self.assertRaises(ConflictError):
            self.service.start(self.book_id, request_id="req-1", max_batches=2)

    def test_start_validates_book_and_budgets(self):
        with self.assertRaises(NotFoundError):
            self.service.start("missing-book", request_id="req-1")
        for kwargs in (
            {"max_batches": 0},
            {"max_batches": -1},
            {"max_chapters": 0},
            {"max_chapters": -1},
            {"interval_seconds": 0},
            {"backoff_seconds": 0},
        ):
            with self.assertRaises(ValidationError):
                self.service.start(self.book_id, request_id="req-x", **kwargs)
        with self.assertRaises(ValidationError):
            self.service.start(self.book_id, request_id="")
        self.assertEqual(self.service.list_for_book(self.book_id), [])

    def test_start_rejects_second_active_session_for_same_book(self):
        first = self.service.start(self.book_id, request_id="req-1")
        with self.assertRaises(ConflictError):
            self.service.start(self.book_id, request_id="req-2")
        self.assertEqual(len(self.service.list_for_book(self.book_id)), 1)
        self.assertEqual(self.service.get(first["id"])["status"], "active")

        # 取消后可以重新开始。
        self.service.cancel(first["id"])
        second = self.service.start(self.book_id, request_id="req-3")
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual(len(self.service.list_for_book(self.book_id)), 2)

    def test_get_and_list_raise_for_unknown(self):
        with self.assertRaises(NotFoundError):
            self.service.get("missing-session")
        with self.assertRaises(NotFoundError):
            self.service.list_for_book("missing-book")

    # ------------------------------------------------------------------ tick
    def test_tick_queues_next_batch_after_approved_run(self):
        self.fake.add_run("run-1", status="approved", mode="drafting", book_id=self.book_id)
        session = self.service.start(self.book_id, request_id="req-1")

        result = self.service.tick()
        self.assertEqual(result["checked"], 1)
        self.assertEqual(
            result["started"],
            [{"session_id": session["id"], "run_id": "run-new-1", "chapters": 3}],
        )
        self.assertEqual(result["completed"], [])
        self.assertEqual(result["errors"], [])

        updated = self.service.get(session["id"])
        self.assertEqual(updated["batches_started"], 1)
        self.assertEqual(updated["chapters_started"], 3)
        self.assertEqual(updated["last_run_id"], "run-new-1")
        self.assertEqual(updated["next_run_at"], "2026-01-01T00:00:05+08:00")
        self.assertEqual(self.fake.calls[0]["run_id"], "run-1")
        self.assertEqual(self.fake.calls[0]["request_id"], f"supervisor:{session['id']}:batch:1")
        self.assertEqual(self.fake.calls[0]["max_chapters"], 3)
        self.assertEqual(self.fake.calls[0]["max_total_chapters"], 3)
        self.assertEqual(len(self._events("supervisor.batch_queued")), 1)

        # 同一时刻重复 tick 不重复排队。
        again = self.service.tick()
        self.assertEqual(again["started"], [])
        self.assertEqual(len(self.fake.calls), 1)

        # 新批次仍在排队时跳过。
        self.clock.advance(5)
        queued = self.service.tick()
        self.assertEqual(queued["started"], [])
        self.assertEqual(len(self.fake.calls), 1)

        # 作者批准监督器排队的批次后，继续下一批。
        self.fake.runs[0]["status"] = "approved"
        result = self.service.tick()
        self.assertEqual(
            result["started"],
            [{"session_id": session["id"], "run_id": "run-new-2", "chapters": 3}],
        )
        self.assertEqual(self.fake.calls[1]["run_id"], "run-new-1")
        self.assertEqual(self.fake.calls[1]["request_id"], f"supervisor:{session['id']}:batch:2")
        updated = self.service.get(session["id"])
        self.assertEqual(updated["batches_started"], 2)
        self.assertEqual(updated["chapters_started"], 6)
        self.assertEqual(updated["last_run_id"], "run-new-2")

    def test_tick_skips_when_latest_not_approved_or_wrong_mode(self):
        session = self.service.start(self.book_id, request_id="req-1")

        # 没有任何写作运行。
        result = self.service.tick()
        self.assertEqual(result["started"], [])
        self.assertEqual(self.fake.calls, [])

        # 最新批次未批准。
        self.fake.add_run("run-1", status="awaiting_review", mode="drafting", book_id=self.book_id)
        result = self.service.tick()
        self.assertEqual(result["started"], [])
        self.assertEqual(self.fake.calls, [])

        # 已批准但为规划批次。
        self.fake.runs[0]["status"] = "approved"
        self.fake.runs[0]["mode"] = "planning"
        result = self.service.tick()
        self.assertEqual(result["started"], [])
        self.assertEqual(self.fake.calls, [])

        # 已批准的返修批次允许继续。
        self.fake.runs[0]["mode"] = "revision"
        result = self.service.tick()
        self.assertEqual(len(result["started"]), 1)
        self.assertEqual(self.service.get(session["id"])["batches_started"], 1)

    def test_tick_skips_already_consumed_approved_run(self):
        session = self.service.start(self.book_id, request_id="req-1")
        self.fake.add_run("run-1", status="approved", mode="drafting", book_id=self.book_id)
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "UPDATE supervisor_sessions SET last_run_id=? WHERE id=?",
                ("run-1", session["id"]),
            )
        result = self.service.tick()
        self.assertEqual(result["started"], [])
        self.assertEqual(self.fake.calls, [])

    def test_tick_skips_when_next_run_at_in_future(self):
        self.fake.add_run("run-1", status="approved", mode="drafting", book_id=self.book_id)
        session = self.service.start(self.book_id, request_id="req-1")
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "UPDATE supervisor_sessions SET next_run_at=? WHERE id=?",
                ("2026-01-01T00:10:00+08:00", session["id"]),
            )
        result = self.service.tick()
        self.assertEqual(result["checked"], 1)
        self.assertEqual(result["started"], [])
        self.assertEqual(self.fake.calls, [])

    def test_retry_after_session_update_failure_reconciles_without_duplicate_run(self):
        self.fake.add_run("run-1", status="approved", mode="drafting", book_id=self.book_id)
        session = self.service.start(self.book_id, request_id="req-1")

        original_transaction = self.store.transaction
        state = {"failed": False}

        def flaky_transaction(*args, **kwargs):
            if kwargs.get("immediate") and self.fake.continue_done and not state["failed"]:
                state["failed"] = True
                raise RuntimeError("session update failed")
            return original_transaction(*args, **kwargs)

        self.store.transaction = flaky_transaction
        first = self.service.tick()
        self.assertEqual(first["started"], [])
        self.assertEqual(len(first["errors"]), 1)
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual(len(self.fake.runs), 2)
        stale = self.service.get(session["id"])
        self.assertEqual(stale["batches_started"], 0)
        self.assertEqual(stale["chapters_started"], 0)
        self.assertIsNone(stale["last_run_id"])
        self.assertEqual(stale["consecutive_failures"], 1)

        # 作者批准监督器已排队的新批次后重试：不重复调用 continue_next，补记会话。
        self.fake.runs[0]["status"] = "approved"
        self.clock.advance(60)
        second = self.service.tick()
        self.assertEqual(second["errors"], [])
        self.assertEqual(
            second["started"],
            [{"session_id": session["id"], "run_id": "run-new-1", "chapters": 3}],
        )
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual(len(self.fake.runs), 2)
        reconciled = self.service.get(session["id"])
        self.assertEqual(reconciled["batches_started"], 1)
        self.assertEqual(reconciled["chapters_started"], 3)
        self.assertEqual(reconciled["last_run_id"], "run-new-1")
        self.assertEqual(reconciled["consecutive_failures"], 0)
        self.assertIsNone(reconciled["last_error"])
        self.assertEqual(reconciled["status"], "active")
        self.assertEqual(len(self._events("supervisor.batch_queued")), 1)

        # 对账后会话继续正常调度下一批。
        self.clock.advance(5)
        third = self.service.tick()
        self.assertEqual(third["errors"], [])
        self.assertEqual(
            third["started"],
            [{"session_id": session["id"], "run_id": "run-new-2", "chapters": 3}],
        )
        self.assertEqual(len(self.fake.calls), 2)
        self.assertEqual(self.fake.calls[1]["request_id"], f"supervisor:{session['id']}:batch:2")
        self.assertEqual(self.fake.calls[1]["run_id"], "run-new-1")

    # ------------------------------------------------------------------ 预算
    def test_budget_completion_by_batches(self):
        self.fake.add_run("run-1", status="approved", mode="drafting", book_id=self.book_id)
        session = self.service.start(
            self.book_id, request_id="req-1", max_batches=1, max_chapters=3
        )
        self.service.tick()
        self.assertEqual(len(self.fake.calls), 1)

        self.fake.runs[0]["status"] = "approved"
        self.clock.advance(5)
        result = self.service.tick()
        self.assertEqual(result["started"], [])
        self.assertEqual(len(result["completed"]), 1)
        self.assertEqual(result["completed"][0]["session_id"], session["id"])
        updated = self.service.get(session["id"])
        self.assertEqual(updated["status"], "completed")
        self.assertIsNone(updated["next_run_at"])
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual(len(self._events("supervisor.completed")), 1)

        # 完成后不再调度。
        self.clock.advance(60)
        self.assertEqual(self.service.tick()["checked"], 0)

    def test_budget_caps_last_batch_to_remaining_chapters(self):
        self.fake.add_run("run-1", status="approved", mode="drafting", book_id=self.book_id)
        session = self.service.start(
            self.book_id, request_id="req-1", max_batches=3, max_chapters=4
        )
        self.service.tick()
        self.assertEqual(self.fake.calls[0]["max_chapters"], 3)

        self.fake.runs[0]["status"] = "approved"
        self.clock.advance(5)
        self.service.tick()
        self.assertEqual(self.fake.calls[1]["max_chapters"], 1)
        updated = self.service.get(session["id"])
        self.assertEqual(updated["batches_started"], 2)
        self.assertEqual(updated["chapters_started"], 4)

        self.fake.runs[0]["status"] = "approved"
        self.clock.advance(5)
        result = self.service.tick()
        self.assertEqual(len(result["completed"]), 1)
        self.assertEqual(len(self.fake.calls), 2)

    # ------------------------------------------------------------------ 暂停/恢复/取消
    def test_pause_resume_cancel(self):
        session = self.service.start(self.book_id, request_id="req-1")
        paused = self.service.pause(session["id"])
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(paused["paused_at"], self.clock.value)
        with self.assertRaises(ConflictError):
            self.service.pause(session["id"])

        # 暂停期间 tick 不处理。
        self.fake.add_run("run-1", status="approved", mode="drafting", book_id=self.book_id)
        result = self.service.tick()
        self.assertEqual(result["checked"], 0)
        self.assertEqual(self.fake.calls, [])

        self.clock.advance(10)
        resumed = self.service.resume(session["id"])
        self.assertEqual(resumed["status"], "active")
        self.assertEqual(resumed["next_run_at"], self.clock.value)
        self.assertIsNone(resumed["paused_at"])
        with self.assertRaises(ConflictError):
            self.service.resume(session["id"])

        cancelled = self.service.cancel(session["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["cancelled_at"], self.clock.value)
        with self.assertRaises(ConflictError):
            self.service.cancel(session["id"])

        self.assertEqual(len(self._events("supervisor.paused")), 1)
        self.assertEqual(len(self._events("supervisor.resumed")), 1)
        self.assertEqual(len(self._events("supervisor.cancelled")), 1)

    def test_cancel_from_paused(self):
        session = self.service.start(self.book_id, request_id="req-1")
        self.service.pause(session["id"])
        cancelled = self.service.cancel(session["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(len(self._events("supervisor.cancelled")), 1)

    # ------------------------------------------------------------------ 失败退避
    def test_backoff_on_exception_and_failure_threshold(self):
        self.fake.add_run("run-1", status="approved", mode="drafting", book_id=self.book_id)
        session = self.service.start(self.book_id, request_id="req-1", backoff_seconds=30)
        self.fake.failures = [RuntimeError("boom")] * 5
        expected_next = [
            "2026-01-01T00:00:30+08:00",
            "2026-01-01T00:01:30+08:00",
            "2026-01-01T00:03:30+08:00",
            "2026-01-01T00:07:30+08:00",
            "2026-01-01T00:15:30+08:00",
        ]
        delays = [30, 60, 120, 240, 480]
        for index, delay in enumerate(delays, start=1):
            result = self.service.tick()
            self.assertEqual(len(result["errors"]), 1)
            self.assertEqual(result["errors"][0]["consecutive_failures"], index)
            updated = self.service.get(session["id"])
            self.assertEqual(updated["consecutive_failures"], index)
            self.assertEqual(updated["last_error"], "boom")
            self.assertEqual(updated["next_run_at"], expected_next[index - 1])
            self.assertEqual(updated["status"], "failed" if index >= 5 else "active")
            self.clock.advance(delay)

        self.assertEqual(len(self._events("supervisor.tick_failed")), 5)
        # 达到阈值后不再调度。
        self.clock.advance(480)
        self.assertEqual(self.service.tick()["checked"], 0)
        self.assertEqual(len(self.fake.calls), 5)

    def test_backoff_is_capped_at_one_hour(self):
        self.fake.add_run("run-1", status="approved", mode="drafting", book_id=self.book_id)
        session = self.service.start(self.book_id, request_id="req-1", backoff_seconds=1000)
        self.fake.failures = [RuntimeError("boom")] * 3
        expected_next = [
            "2026-01-01T00:16:40+08:00",
            "2026-01-01T00:50:00+08:00",
            "2026-01-01T01:50:00+08:00",
        ]
        delays = [1000, 2000, 3600]
        for index, delay in enumerate(delays, start=1):
            self.service.tick()
            updated = self.service.get(session["id"])
            self.assertEqual(updated["next_run_at"], expected_next[index - 1])
            self.clock.advance(delay)

    def test_success_resets_failures_and_last_error(self):
        self.fake.add_run("run-1", status="approved", mode="drafting", book_id=self.book_id)
        session = self.service.start(self.book_id, request_id="req-1")
        self.fake.failures = [RuntimeError("boom")]
        self.service.tick()
        self.assertEqual(self.service.get(session["id"])["consecutive_failures"], 1)

        self.clock.advance(30)
        result = self.service.tick()
        self.assertEqual(len(result["started"]), 1)
        updated = self.service.get(session["id"])
        self.assertEqual(updated["consecutive_failures"], 0)
        self.assertIsNone(updated["last_error"])
        self.assertEqual(updated["batches_started"], 1)

    # ------------------------------------------------------------------ 边界
    def test_never_auto_approves_reviews_or_publishes(self):
        self.fake.add_run("run-1", status="approved", mode="drafting", book_id=self.book_id)
        self.service.start(self.book_id, request_id="req-1")
        self.service.tick()

        # 原批准批次保持 approved，新批次只是 queued。
        self.assertEqual(self.fake.runs[0]["status"], "queued")
        self.assertEqual(self.fake.runs[1]["status"], "approved")
        self.assertEqual(len(self.fake.calls), 1)
        for name in ("approve", "review", "publish", "request_revision"):
            self.assertFalse(hasattr(self.fake, name))
        kinds = [event["kind"] for event in self.store.list_events(book_id=self.book_id, limit=1000)]
        self.assertFalse(
            any("review" in kind or "publish" in kind or "approv" in kind for kind in kinds)
        )

    def test_perf_and_logger_are_used(self):
        class _Perf:
            def __init__(self):
                self.records = []

            def record(self, name, duration_ms, *, book_id=None, run_id=None, metadata=None):
                self.records.append(
                    {
                        "name": name,
                        "duration_ms": duration_ms,
                        "book_id": book_id,
                        "run_id": run_id,
                        "metadata": metadata,
                    }
                )

        class _Logger:
            def __init__(self):
                self.entries = []

            def log(self, level, event, **fields):
                self.entries.append({"level": level, "event": event, "fields": fields})

        perf = _Perf()
        logger = _Logger()
        service = SupervisorService(
            self.store, self.fake, clock=self.clock, perf=perf, logger=logger
        )
        self.fake.add_run("run-1", status="approved", mode="drafting", book_id=self.book_id)
        service.start(self.book_id, request_id="req-1")
        service.tick()

        self.assertEqual(perf.records[0]["name"], "supervisor.tick")
        self.assertEqual(perf.records[0]["metadata"]["checked"], 1)
        events = [entry["event"] for entry in logger.entries]
        self.assertIn("supervisor.started", events)
        self.assertIn("supervisor.batch_queued", events)

    def test_run_forever_stops_when_event_set(self):
        stop = threading.Event()
        stop.set()
        self.service.run_forever(stop, poll_seconds=0.01)
        self.assertEqual(self.fake.calls, [])

    def test_run_forever_ticks_until_stopped(self):
        stop = threading.Event()

        class _StopAfterQueue(FakeWritingService):
            def continue_next(self, run_id, *, request_id, max_chapters=None, max_total_chapters=None):
                result = super().continue_next(
                    run_id,
                    request_id=request_id,
                    max_chapters=max_chapters,
                    max_total_chapters=max_total_chapters,
                )
                stop.set()
                return result

        fake = _StopAfterQueue()
        service = SupervisorService(self.store, fake, clock=self.clock)
        fake.add_run("run-1", status="approved", mode="drafting", book_id=self.book_id)
        service.start(self.book_id, request_id="req-1")
        service.run_forever(stop, poll_seconds=0.01)
        self.assertEqual(len(fake.calls), 1)


if __name__ == "__main__":
    unittest.main()
