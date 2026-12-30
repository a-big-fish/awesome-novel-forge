from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from pipeline.book_locks import BookLockService
from pipeline.codex_adapter import CodexRunOutcome
from pipeline.errors import ConflictError, ValidationError
from pipeline.global_review import GlobalReviewService, validate_review_result
from pipeline.proposals import FakeProposalGenerator, ProposalService
from pipeline.skills_pin import load_project_snapshot
from pipeline.store import PipelineStore, now


REVIEW_RESULT = {
    "summary": "整书主线清楚，但中段节奏偏慢。",
    "issues": [
        {
            "severity": "hard",
            "category": "pacing",
            "chapters": [2, 3],
            "evidence": "第 2 章连续三段解释设定，没有冲突推进。",
            "suggestion": "把设定拆进第 3 章的对抗场景，删掉重复说明。",
        },
        {
            "severity": "soft",
            "category": "consistency",
            "chapters": [9],
            "evidence": "第 9 章提到主角已知道钥匙位置，但前文没有交代。",
            "suggestion": "补一处发现钥匙的伏笔或改掉这句。",
        },
    ],
}


class FakeReviewAdapter:
    def __init__(self, last_message, state="succeeded", error=None):
        self.last_message = last_message
        self.state = state
        self.error = error
        self.requests = []

    def run(self, request, *, cancel_event=None):
        self.requests.append(request)
        return CodexRunOutcome(
            state=self.state,
            returncode=0 if self.state == "succeeded" else 7,
            session_id="thread-review-test",
            tokens=321,
            last_message_path=request.last_message_path,
            events_path=request.events_path,
            stderr_path=request.stderr_path,
            last_message=self.last_message,
            error=self.error,
            first_event_seconds=0.1,
            first_agent_message_seconds=0.2,
        )


class BlockingReviewAdapter:
    def __init__(self):
        self.started = threading.Event()
        self.requests = []

    def run(self, request, *, cancel_event=None):
        self.requests.append(request)
        self.started.set()
        cancel_event.wait(timeout=5)
        return CodexRunOutcome(
            state="cancelled",
            returncode=None,
            session_id="thread-review-cancel",
            tokens=0,
            last_message_path=request.last_message_path,
            events_path=request.events_path,
            stderr_path=request.stderr_path,
            last_message=None,
            error="用户/上层已取消",
        )


class FakeWritingService:
    def __init__(self):
        self.calls = []

    def request_revision(self, run_id, *, instructions, request_id):
        self.calls.append(
            {"run_id": run_id, "instructions": instructions, "request_id": request_id}
        )
        return {"id": "run-revision", "status": "queued", "parent_run_id": run_id}


class GlobalReviewServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.book_dir = self.base / "book"
        (self.book_dir / "正文").mkdir(parents=True)
        (self.book_dir / "正文" / "第1章.md").write_text("第一章正文", encoding="utf-8")
        self.store = PipelineStore(self.base / "pipeline.db")
        self.book = self.store.create_book(title="全局审稿测试", directory=self.book_dir)
        self.snapshot = load_project_snapshot()
        self.adapter = FakeReviewAdapter(json.dumps(REVIEW_RESULT, ensure_ascii=False))
        self.locks = BookLockService(self.store)
        self.service = GlobalReviewService(
            self.store,
            self.snapshot,
            artifact_root=self.base / "artifacts",
            codex_home=self.base / "codex-home",
            adapter=self.adapter,
            locks=self.locks,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def start(self, *, book_id=None, request_id="review-start-1", instructions=""):
        return self.service.start(
            book_id or self.book["id"], request_id=request_id, instructions=instructions
        )

    def _expire_lock(self, owner_id):
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "UPDATE book_locks SET expires_at=? WHERE owner_id=? AND released_at IS NULL",
                ("2000-01-01T00:00:00+00:00", owner_id),
            )

    def test_start_and_execute_success_with_issues(self):
        before = (self.book_dir / "正文" / "第1章.md").read_bytes()
        review = self.start(instructions="重点看中段节奏")
        self.assertEqual(review["status"], "queued")
        self.assertEqual(review["instructions"], "重点看中段节奏")
        lock = self.locks.get_active(self.book["id"])
        self.assertIsNotNone(lock)
        self.assertEqual(lock["kind"], "global_review")
        self.assertEqual(lock["owner_id"], review["id"])

        done = self.service.execute(review["id"])
        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(done["result"]["summary"], REVIEW_RESULT["summary"])
        self.assertEqual(len(done["result"]["issues"]), 2)
        self.assertEqual(done["session_id"], "thread-review-test")
        self.assertEqual(done["tokens"], 321)
        self.assertEqual(done["first_event_seconds"], 0.1)
        self.assertEqual(done["first_agent_message_seconds"], 0.2)
        self.assertIsNone(done["error"])
        self.assertTrue(done["events_path"].endswith("events.jsonl"))
        self.assertTrue(done["last_message_path"].endswith("last.json"))
        self.assertIsNone(self.locks.get_active(self.book["id"]))
        self.assertEqual((self.book_dir / "正文" / "第1章.md").read_bytes(), before)

        request = self.adapter.requests[0]
        self.assertEqual(request.sandbox, "read-only")
        self.assertFalse(request.network_access)
        self.assertEqual(request.output_schema_path.name, "global_review.schema.json")
        self.assertEqual(request.cwd, self.book_dir.resolve())
        self.assertIn(str(self.snapshot.skill_dir("story-review")), request.prompt)
        self.assertIn(str(self.book_dir.resolve()), request.prompt)
        self.assertIn("重点看中段节奏", request.prompt)
        self.assertIn("只读", request.prompt)
        self.assertEqual(request.env["CODEX_HOME"], str((self.base / "codex-home").resolve()))

        kinds = [event["kind"] for event in self.store.list_events(book_id=self.book["id"])]
        self.assertIn("global_review.queued", kinds)
        self.assertIn("global_review.finished", kinds)

    def test_invalid_json_marks_failed_and_releases_lock(self):
        self.adapter.last_message = "这不是 JSON"
        review = self.start()
        done = self.service.execute(review["id"])
        self.assertEqual(done["status"], "failed")
        self.assertIsNone(done["result"])
        self.assertIn("不符合约定", done["error"])
        self.assertIsNone(self.locks.get_active(self.book["id"]))

    def test_invalid_issue_shape_marks_failed(self):
        self.adapter.last_message = json.dumps(
            {
                "summary": "有问题",
                "issues": [
                    {
                        "severity": "critical",
                        "category": "pacing",
                        "chapters": [1],
                        "evidence": "证据",
                        "suggestion": "建议",
                    }
                ],
            },
            ensure_ascii=False,
        )
        review = self.start()
        done = self.service.execute(review["id"])
        self.assertEqual(done["status"], "failed")
        self.assertIn("severity", done["error"])

    def test_lock_conflict_with_existing_write_lock(self):
        self.locks.acquire(self.book["id"], "run-write", "write")
        with self.assertRaises(ConflictError):
            self.start()
        self.assertEqual(self.service.list_for_book(self.book["id"]), [])
        self.assertEqual(self.locks.get_active(self.book["id"])["kind"], "write")

    def test_cancel_queued_releases_lock(self):
        review = self.start()
        cancelled = self.service.cancel(review["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertIsNone(self.locks.get_active(self.book["id"]))
        kinds = [event["kind"] for event in self.store.list_events(book_id=self.book["id"])]
        self.assertIn("global_review.cancelled", kinds)

    def test_cancel_running_sets_event(self):
        blocking = BlockingReviewAdapter()
        self.service.adapter = blocking
        review = self.start()
        result: dict = {}

        def run():
            result["review"] = self.service.execute(review["id"])

        thread = threading.Thread(target=run)
        thread.start()
        self.assertTrue(blocking.started.wait(timeout=5))
        response = self.service.cancel(review["id"])
        self.assertTrue(response["cancel_requested"])
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result["review"]["status"], "cancelled")
        self.assertIsNone(self.locks.get_active(self.book["id"]))

    def test_different_books_can_start(self):
        other_dir = self.base / "book-2"
        other_dir.mkdir()
        other = self.store.create_book(title="另一本书", directory=other_dir)
        first = self.start(request_id="review-book-1")
        second = self.start(book_id=other["id"], request_id="review-book-2")
        self.assertEqual(first["status"], "queued")
        self.assertEqual(second["status"], "queued")
        self.assertEqual(self.locks.get_active(self.book["id"])["owner_id"], first["id"])
        self.assertEqual(self.locks.get_active(other["id"])["owner_id"], second["id"])

    def test_idempotent_start(self):
        first = self.start(request_id="same-request")
        again = self.start(request_id="same-request")
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(len(self.service.list_for_book(self.book["id"])), 1)
        with self.assertRaises(ConflictError):
            self.start(request_id="same-request", instructions="不同载荷")

    def test_execute_only_queued(self):
        review = self.start()
        self.service.execute(review["id"])
        with self.assertRaisesRegex(ConflictError, "只有 queued"):
            self.service.execute(review["id"])
        self.assertEqual(len(self.adapter.requests), 1)

    def test_execute_rejects_when_lock_owned_by_other_review(self):
        review_a = self.start(request_id="review-a")
        self._expire_lock(review_a["id"])
        review_b = self.start(request_id="review-b")
        self.assertEqual(self.locks.get_active(self.book["id"])["owner_id"], review_b["id"])

        with self.assertRaisesRegex(ConflictError, "全局审稿锁已失效或已被其他任务占用"):
            self.service.execute(review_a["id"])
        self.assertEqual(self.adapter.requests, [])
        self.assertEqual(self.service.get(review_a["id"])["status"], "queued")

        # B 的锁与执行不受 A 的失败影响。
        done_b = self.service.execute(review_b["id"])
        self.assertEqual(done_b["status"], "succeeded")
        self.assertEqual(len(self.adapter.requests), 1)
        self.assertIsNone(self.locks.get_active(self.book["id"]))

    def test_execute_reacquires_expired_lock_when_unowned(self):
        review = self.start()
        self._expire_lock(review["id"])
        self.assertIsNone(self.locks.get_active(self.book["id"]))

        done = self.service.execute(review["id"])
        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(len(self.adapter.requests), 1)
        self.assertIsNone(self.locks.get_active(self.book["id"]))

    def test_start_save_command_result_failure_leaves_no_unlocked_queued_run(self):
        with mock.patch.object(
            self.store, "save_command_result", side_effect=RuntimeError("save failed")
        ):
            with self.assertRaises(RuntimeError):
                self.start(request_id="review-save-fail")

        runs = self.service.list_for_book(self.book["id"])
        self.assertEqual(len(runs), 1)
        run = runs[0]
        lock = self.locks.get_active(self.book["id"])
        if run["status"] == "queued":
            self.assertIsNotNone(lock, "queued run 必须仍持有书级锁")
            self.assertEqual(lock["owner_id"], run["id"])
        else:
            self.assertIn(run["status"], {"failed", "cancelled"})
            self.assertIsNone(lock)

    def _approved_run(self, run_id, chapters, created_at, *, mode="drafting"):
        proposal = ProposalService(self.store, FakeProposalGenerator())
        draft = proposal.generate(self.book["id"], idea="一个主动重建生活的故事", request_id="p-" + run_id)
        confirmed = proposal.confirm(draft["id"], request_id="c-" + run_id, accept_recommended=True)
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "INSERT INTO writing_runs(id,book_id,proposal_id,mode,target_chapters_json,status,created_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (
                    run_id,
                    self.book["id"],
                    confirmed["id"],
                    mode,
                    json.dumps(chapters),
                    "approved",
                    created_at,
                ),
            )
        return run_id

    def test_to_revision_calls_fake_writing_service(self):
        self._approved_run("run-approved-1", [1, 2, 3], "2026-12-25T10:00:00+08:00")
        review = self.start()
        self.service.execute(review["id"])
        writing = FakeWritingService()
        result = self.service.to_revision(
            review["id"], 0, request_id="rev-1", writing_service=writing
        )
        self.assertEqual(result["status"], "queued")
        self.assertEqual(len(writing.calls), 1)
        call = writing.calls[0]
        self.assertEqual(call["run_id"], "run-approved-1")
        self.assertEqual(call["request_id"], "rev-1")
        self.assertIn("第 2 章连续三段解释设定", call["instructions"])
        self.assertIn("把设定拆进第 3 章的对抗场景", call["instructions"])

    def test_to_revision_picks_latest_overlapping_approved_run(self):
        self._approved_run("run-approved-1", [1, 2, 3], "2026-12-25T10:00:00+08:00")
        self._approved_run("run-approved-2", [2, 3, 4], "2026-12-25T11:00:00+08:00")
        review = self.start()
        self.service.execute(review["id"])
        writing = FakeWritingService()
        self.service.to_revision(review["id"], 0, request_id="rev-latest", writing_service=writing)
        self.assertEqual(writing.calls[0]["run_id"], "run-approved-2")

    def test_to_revision_rejects_uncovered_chapters_and_bad_index(self):
        self._approved_run("run-approved-1", [1, 2, 3], "2026-12-25T10:00:00+08:00")
        review = self.start()
        self.service.execute(review["id"])
        writing = FakeWritingService()
        with self.assertRaisesRegex(ValidationError, "没有覆盖"):
            self.service.to_revision(
                review["id"], 1, request_id="rev-uncovered", writing_service=writing
            )
        with self.assertRaisesRegex(ValidationError, "问题序号无效"):
            self.service.to_revision(
                review["id"], 9, request_id="rev-bad-index", writing_service=writing
            )
        self.assertEqual(writing.calls, [])

    def test_to_revision_requires_succeeded_review(self):
        review = self.start()
        with self.assertRaisesRegex(ValidationError, "成功的全局审稿"):
            self.service.to_revision(
                review["id"], 0, request_id="rev-queued", writing_service=FakeWritingService()
            )

    def test_validate_review_result_rejects_bad_chapters(self):
        with self.assertRaisesRegex(ValueError, "chapters"):
            validate_review_result(
                {
                    "summary": "摘要",
                    "issues": [
                        {
                            "severity": "hard",
                            "category": "pacing",
                            "chapters": ["2"],
                            "evidence": "证据",
                            "suggestion": "建议",
                        }
                    ],
                }
            )


if __name__ == "__main__":
    unittest.main()
