from __future__ import annotations

import tempfile
import unittest
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from pipeline.codex_adapter import CodexRunOutcome
from pipeline.authorizations import ContinueAuthorizationService
from pipeline.book_locks import BookLockService
from pipeline.documents import DocumentService
from pipeline.errors import ConflictError, ValidationError
from pipeline.proposals import FakeProposalGenerator, ProposalService
from pipeline.skills_pin import load_project_snapshot
from pipeline.store import PipelineStore, now
from pipeline.writing import WritingRunService


class FakeWritingAdapter:
    def __init__(self, envelope, state="succeeded"):
        self.envelope = envelope
        self.state = state
        self.requests = []

    def run(self, request, *, cancel_event=None):
        self.requests.append(request)
        return CodexRunOutcome(
            state=self.state,
            returncode=0 if self.state == "succeeded" else 7,
            session_id="thread-writing-test",
            tokens=123,
            last_message_path=request.last_message_path,
            events_path=request.events_path,
            stderr_path=request.stderr_path,
            last_message=self.envelope,
            error=None if self.state == "succeeded" else "模拟失败",
        )


CHECKPOINT = '{"outcome":"checkpoint","summary":"本批写完，待核验","questions":[],"requested_transition":"none"}'


class WritingRunServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.book_dir = self.base / "book"
        (self.book_dir / "正文").mkdir(parents=True)
        self.store = PipelineStore(self.base / "pipeline.db")
        self.book = self.store.create_book(title="写作测试", directory=self.book_dir)
        self.snapshot = load_project_snapshot()
        self.proposals = ProposalService(self.store, FakeProposalGenerator())
        draft = self.proposals.generate(self.book["id"], idea="一个主动重建生活的故事", request_id="p1")
        self.proposal = self.proposals.confirm(draft["id"], request_id="confirm", accept_recommended=True)
        self.adapter = FakeWritingAdapter(CHECKPOINT)
        self.service = WritingRunService(
            self.store,
            self.snapshot,
            artifact_root=self.base / "artifacts",
            codex_home=self.base / "codex-home",
            adapter=self.adapter,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def submit(self, *, mode="drafting", chapters=(1, 2, 3), request_id="run-submit-1", **kwargs):
        return self.service.submit(
            self.book["id"], self.proposal["id"], mode=mode, target_chapters=list(chapters),
            request_id=request_id, **kwargs,
        )

    def test_submit_requires_confirmed_proposal_and_is_idempotent(self):
        first = self.submit()
        again = self.submit()
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(first["status"], "queued")
        self.assertEqual(len(self.service.list_for_book(self.book["id"])), 1)
        draft = self.proposals.generate(self.book["id"], idea="另一想法", request_id="p1-new")
        with self.assertRaisesRegex(ValidationError, "已确认的开书简报"):
            self.service.submit(
                self.book["id"], draft["id"], mode="planning", target_chapters=[], request_id="wrong-proposal"
            )

    def test_batch_scope_is_bounded_to_three_and_contiguous(self):
        with self.assertRaisesRegex(ValidationError, "1–3 章"):
            self.submit(chapters=(1, 2, 3, 4), request_id="too-large")
        with self.assertRaisesRegex(ValidationError, "连续章号"):
            self.submit(chapters=(1, 3), request_id="not-contiguous")
        with self.assertRaisesRegex(ValidationError, "规划任务不指定正文"):
            self.submit(mode="planning", chapters=(1,), request_id="plan-bad")
        with self.assertRaisesRegex(ValidationError, "超出需要单独授权"):
            self.service.submit(self.book["id"], self.proposal["id"], mode="drafting", target_chapters=[11], request_id="eleven")
        planning = self.submit(mode="planning", chapters=(), request_id="planning-ok")
        self.assertEqual(planning["target_chapters"], [])

    def test_package_mentions_pinned_personal_skill_and_no_market_input(self):
        run = self.submit()
        package = self.service.build_package(
            run["id"], book=self.book, proposal=self.proposal, mode="drafting", target=[1, 2, 3]
        )
        self.assertIn(str(self.snapshot.skill_dir("story-long-write")), package.prompt)
        self.assertIn("个人定制基线", package.prompt)
        self.assertIn("禁止读取或调用全局 skills", package.prompt)
        self.assertIn("market_intel_ref", package.prompt)
        self.assertIn('"market_intel_ref": null', package.prompt)
        self.assertIn("不要发布", package.prompt)
        self.assertEqual(package.codex_home, (self.base / "codex-home").resolve())

    def test_execute_checkpoint_only_reaches_awaiting_gate_not_review_approved(self):
        run = self.submit()
        result = self.service.execute(run["id"])
        self.assertEqual(result["status"], "awaiting_gate")
        self.assertEqual(result["exit_state"], "succeeded")
        self.assertEqual(result["session_id"], "thread-writing-test")
        self.assertEqual(result["tokens"], 123)
        request = self.adapter.requests[0]
        self.assertEqual(request.env["CODEX_HOME"], str((self.base / "codex-home").resolve()))
        self.assertFalse(request.network_access)
        self.assertEqual(request.sandbox, "workspace-write")
        self.assertEqual(request.output_schema_path.name, "task_envelope.schema.json")
        self.assertIn("--add-dir", request.extra_args)
        self.assertIn(str(self.snapshot.skills_root), request.extra_args)
        self.assertFalse(request.prompt.strip().startswith("{"))

    def test_execute_needs_author_and_blocked_are_distinct(self):
        other = FakeProposalGenerator()
        # Use separate runs because execute is one-shot.
        self.adapter.envelope = '{"outcome":"needs_author","summary":"需要选择写法","questions":[{"id":"q1","text":"第几人称？"}],"requested_transition":"none"}'
        one = self.submit(request_id="author-needed")
        self.assertEqual(self.service.execute(one["id"])["status"], "awaiting_author")
        self.adapter.envelope = '{"outcome":"blocked","summary":"缺细纲","questions":[],"requested_transition":"none"}'
        two = self.submit(request_id="blocked-run")
        self.assertEqual(self.service.execute(two["id"])["status"], "blocked")
        self.adapter.envelope = '{"not":"an envelope"}'
        three = self.submit(request_id="bad-envelope")
        self.assertEqual(self.service.execute(three["id"])["status"], "check_failed")
        self.adapter.state = "timed_out"
        four = self.submit(request_id="timed-out")
        self.assertEqual(self.service.execute(four["id"])["status"], "interrupted")

    def test_finished_run_cannot_be_reexecuted(self):
        run = self.submit()
        self.service.execute(run["id"])
        with self.assertRaisesRegex(ConflictError, "只有 queued"):
            self.service.execute(run["id"])
        self.assertEqual(len(self.adapter.requests), 1)

    def test_execute_early_failure_marks_run_failed_and_releases_lock(self):
        run = self.submit(request_id="early-failure")
        original = self.service.build_package
        self.service.build_package = lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError("模拟任务包构建失败")
        )
        try:
            with self.assertRaisesRegex(RuntimeError, "模拟任务包构建失败"):
                self.service.execute(run["id"])
        finally:
            self.service.build_package = original
        record = self.service.get(run["id"])
        self.assertEqual(record["status"], "failed")
        self.assertIn("模拟任务包构建失败", record["error"])
        self.assertIsNotNone(record["finished_at"])
        self.assertIsNone(BookLockService(self.store).get_active(self.book["id"]))

    def test_execute_book_lookup_failure_marks_failed_and_releases_lock(self):
        run = self.submit(request_id="book-lookup-failure")
        original = self.store.get_book
        self.store.get_book = lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError("模拟书查询失败")
        )
        try:
            with self.assertRaisesRegex(RuntimeError, "模拟书查询失败"):
                self.service.execute(run["id"])
        finally:
            self.store.get_book = original
        record = self.service.get(run["id"])
        self.assertEqual(record["status"], "failed")
        self.assertIn("模拟书查询失败", record["error"])
        self.assertIsNotNone(record["finished_at"])
        self.assertIsNone(BookLockService(self.store).get_active(self.book["id"]))

    def test_execute_adapter_exception_marks_failed_and_releases_lock(self):
        run = self.submit(request_id="adapter-exception")

        class RaisingAdapter:
            def run(self, request, *, cancel_event=None):
                raise RuntimeError("模拟执行器崩溃")

        self.service.adapter = RaisingAdapter()
        with self.assertRaisesRegex(RuntimeError, "模拟执行器崩溃"):
            self.service.execute(run["id"])
        record = self.service.get(run["id"])
        self.assertEqual(record["status"], "failed")
        self.assertIn("模拟执行器崩溃", record["error"])
        self.assertIsNotNone(record["finished_at"])
        self.assertIsNone(BookLockService(self.store).get_active(self.book["id"]))

    def test_execute_final_update_failure_marks_failed_and_releases_lock(self):
        run = self.submit(request_id="final-update-failure")
        original = self.store.transaction

        class FailingConnection:
            def __init__(self, connection):
                self._connection = connection

            def execute(self, sql, *args, **kwargs):
                if sql.lstrip().startswith("UPDATE writing_runs SET status=?,session_id=?"):
                    raise RuntimeError("模拟最终状态写入失败")
                return self._connection.execute(sql, *args, **kwargs)

            def __getattr__(self, name):
                return getattr(self._connection, name)

        @contextmanager
        def failing_transaction(*, immediate=False):
            with original(immediate=immediate) as db:
                yield FailingConnection(db)

        self.store.transaction = failing_transaction
        try:
            with self.assertRaisesRegex(RuntimeError, "模拟最终状态写入失败"):
                self.service.execute(run["id"])
        finally:
            self.store.transaction = original
        record = self.service.get(run["id"])
        self.assertEqual(record["status"], "failed")
        self.assertIn("模拟最终状态写入失败", record["error"])
        self.assertIsNotNone(record["finished_at"])
        self.assertIsNone(BookLockService(self.store).get_active(self.book["id"]))

    def test_author_reply_creates_linked_followup_and_resumes_explicit_session(self):
        self.adapter.envelope = '{"outcome":"needs_author","summary":"确认规划","questions":[{"id":"confirm","text":"确认？"}],"requested_transition":"none"}'
        parent = self.submit(request_id="needs-confirm")
        parent = self.service.execute(parent["id"])
        self.assertEqual(parent["status"], "awaiting_author")
        child = self.service.followup(parent["id"], reply="确认规划，请继续完成剩余细纲；暂不写正文。", request_id="reply-1")
        self.assertEqual(child["status"], "queued")
        self.assertEqual(child["parent_run_id"], parent["id"])
        self.assertEqual(child["input"]["resume_session_id"], "thread-writing-test")
        self.assertEqual(self.service.get(parent["id"])["status"], "changes_requested")
        self.adapter.envelope = CHECKPOINT
        done = self.service.execute(child["id"])
        self.assertEqual(done["status"], "awaiting_gate")
        resumed = self.adapter.requests[-1]
        self.assertEqual(resumed.resume_session_id, "thread-writing-test")
        self.assertIn("确认规划，请继续完成剩余细纲", resumed.prompt)
        self.assertIn("保留已完成产物", resumed.prompt)
        self.assertNotIn("--add-dir", resumed.extra_args)
        replay = self.service.followup(parent["id"], reply="确认规划，请继续完成剩余细纲；暂不写正文。", request_id="reply-1")
        self.assertEqual(replay["id"], child["id"])

    def _ready_for_review(self, run_id, target):
        artifact = self.store.create_artifact_version(
            self.book["id"], "test_batch", {"run_id": run_id, "target": target}
        )
        with self.store.transaction() as db:
            db.execute("UPDATE writing_runs SET status='awaiting_review',artifact_version_id=?,session_id=COALESCE(session_id,'thread-writing-test') WHERE id=?",
                       (artifact["id"], run_id))

    def test_plan_review_then_explicit_first_batch_authorization(self):
        plan = self.submit(mode="planning", chapters=(), request_id="plan")
        self.service.execute(plan["id"])
        with self.assertRaisesRegex(ConflictError, "必须先由作者确认规划"):
            self.service.start_drafting(plan["id"], target_chapters=[1, 2, 3], request_id="too-early")
        self._ready_for_review(plan["id"], [])
        reviewed = self.service.review(plan["id"], request_id="review-plan", decision="approved")
        self.assertEqual(reviewed["status"], "approved")
        first = self.service.start_drafting(plan["id"], target_chapters=[1, 2, 3], request_id="first-draft")
        self.assertEqual(first["status"], "queued")
        self.assertEqual(first["parent_run_id"], plan["id"])
        self.assertEqual(first["mode"], "drafting")
        self.assertEqual(self.service.start_drafting(plan["id"], target_chapters=[1, 2, 3], request_id="first-draft")["id"], first["id"])

    def test_delegated_continue_requires_authorization_and_creates_next_run(self):
        run = self.submit(request_id="batch-1")
        self._ready_for_review(run["id"], [1, 2, 3])
        with self.assertRaisesRegex(ValidationError, "ContinueAuthorization"):
            self.service.review(run["id"], request_id="no-auth", decision="approved", next_chapters=[4, 5, 6])
        auth = ContinueAuthorizationService(self.store).grant(
            book_id=self.book["id"], granted_by="author", delegate="dev-agent", request_id="grant"
        )
        result = self.service.review(
            run["id"], request_id="continue-1", decision="approved", authority="delegated",
            authorization_id=auth["id"], next_chapters=[4, 5, 6],
        )
        self.assertEqual(result["status"], "approved")
        self.assertIn("next_run_id", result)
        child = result["next_run"]
        self.assertEqual(child["status"], "queued")
        self.assertEqual(child["target_chapters"], [4, 5, 6])
        self.assertEqual(child["authorization_id"], auth["id"])
        self.assertEqual(child["parent_run_id"], run["id"])
        auth_state = ContinueAuthorizationService(self.store).get(auth["id"])
        self.assertEqual(auth_state["approved_count"], 3)
        replay = self.service.review(
            run["id"], request_id="continue-1", decision="approved", authority="delegated",
            authorization_id=auth["id"], next_chapters=[4, 5, 6],
        )
        self.assertEqual(replay["next_run_id"], child["id"])
        self.assertEqual(len(self.service.list_for_book(self.book["id"])), 2)

    def test_planning_review_cannot_jump_to_next_body_batch(self):
        plan = self.submit(mode="planning", chapters=(), request_id="plan-next-guard")
        self._ready_for_review(plan["id"], [])
        auth = ContinueAuthorizationService(self.store).grant(
            book_id=self.book["id"], granted_by="author", delegate="dev-agent", request_id="grant-plan"
        )
        with self.assertRaisesRegex(ValidationError, "start_drafting"):
            self.service.review(plan["id"], request_id="bad-plan-next", decision="approved", authorization_id=auth["id"], next_chapters=[1,2,3])

    def test_final_delegated_batch_exhausts_authorization_and_blocks_eleven(self):
        cs = ContinueAuthorizationService(self.store)
        auth = cs.grant(book_id=self.book["id"], granted_by="author", delegate="dev-agent", request_id="final-grant")
        # 模拟累计已到 9：先签认一个从 1 开始的授权上限为 10；最终批次 10 无下一批也必须记入授权。
        run = self.submit(chapters=(10,), request_id="final-batch")
        self._ready_for_review(run["id"], [10])
        # 记录前 9 章需要连续历史，本例用独立授权 max_total=1？grant 要求 max>=batch，改走直接构造到 10 的完整真实场景过长；
        # 改授权累计为 6 已在前一测试覆盖。用另一个 10 章连续授权逐批签认到 10，验证最后不续批也耗尽。
        auth2 = cs.grant(book_id=self.book["id"], granted_by="author", delegate="dev-agent", request_id="ten-grant")
        for batch, nxt in [((1,2,3),(4,5,6)),((4,5,6),(7,8,9)),((7,8,9),(10,))]:
            rid = "manual-scope-" + str(batch[0])
            # ContinueAuthorizationService 只检验授权计数与范围，不要求真实 run 存在。
            cs.record_review(auth2["id"], request_id="seed-"+str(batch[0]), actor="dev-agent", authority="delegated",
                             decision="approved_continue", batch_chapters=list(batch), next_chapters=list(nxt), gate_passed=True)
        # 最终 run 的 target 需为10；当前 run 是10且 target [10] 但批前已批9，直接调用审阅。
        result = self.service.review(run["id"], request_id="approve-final-no-next", decision="approved",
                                     authority="delegated", authorization_id=auth2["id"], next_chapters=[])
        self.assertEqual(result["status"], "approved")
        self.assertNotIn("next_run_id", result)
        state = cs.get(auth2["id"])
        self.assertEqual(state["approved_count"], 10)
        self.assertTrue(state["exhausted"])
        with self.assertRaisesRegex(Exception, "累计批准超过|不得再指定下一批"):
            cs.record_review(auth2["id"], request_id="eleven-attempt", actor="dev-agent", authority="delegated",
                             decision="approved_continue", batch_chapters=[11], next_chapters=[], gate_passed=True)

    def test_changes_requested_can_resume_with_author_revision_reply(self):
        run = self.submit(request_id="draft-for-rejection")
        self._ready_for_review(run["id"], [1, 2, 3])
        rejected = self.service.review(run["id"], request_id="reject-1", decision="changes_requested", reason="第2章冲突应更具体")
        self.assertEqual(rejected["status"], "changes_requested")
        child = self.service.followup(run["id"], reply="按作者退回意见改稿：第2章冲突应更具体", request_id="revise-1")
        self.assertEqual(child["status"], "queued")
        self.assertEqual(child["parent_run_id"], run["id"])
        self.assertEqual(self.service.get(run["id"])["status"], "changes_requested")

    def test_missing_project_gateway_refuses_launch_before_codex_starts(self):
        previous = os.environ.get("PEN_PIPELINE_MODEL_CONFIG")
        os.environ["PEN_PIPELINE_MODEL_CONFIG"] = str(self.base / "missing-model-config.json")
        try:
            run = self.submit(request_id="refused-runtime")
            result = self.service.execute(run["id"])
        finally:
            if previous is None:
                os.environ.pop("PEN_PIPELINE_MODEL_CONFIG", None)
            else:
                os.environ["PEN_PIPELINE_MODEL_CONFIG"] = previous
        self.assertEqual(result["status"], "failed")
        self.assertIn("不会回退官方 ChatGPT 账号", result["error"])
        self.assertEqual(self.adapter.requests, [])

    def test_same_book_cannot_queue_two_codex_writes_and_cancel_queued_is_safe(self):
        first = self.submit(request_id="single-active-1")
        with self.assertRaisesRegex(ConflictError, "已有写作任务"):
            self.submit(request_id="single-active-2")
        cancelled = self.service.cancel(first["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        with self.assertRaisesRegex(ConflictError, "只有 queued"):
            self.service.execute(first["id"])
        self.assertEqual(self.adapter.requests, [])

    def test_running_writer_receives_real_cancel_event_and_records_cancelled(self):
        entered = threading.Event()

        class BlockingAdapter:
            def run(self, request, *, cancel_event=None):
                entered.set()
                for _ in range(1000):
                    if cancel_event is not None and cancel_event.is_set():
                        return CodexRunOutcome(
                            state="cancelled", returncode=1, session_id=None, tokens=0,
                            last_message_path=request.last_message_path, events_path=request.events_path,
                            stderr_path=request.stderr_path, error="用户取消", resumed=False,
                        )
                    time.sleep(0.005)
                raise AssertionError("cancel_event 未送达适配器")

        self.service.adapter = BlockingAdapter()
        run = self.submit(request_id="cancel-running")
        worker = threading.Thread(target=lambda: results.append(self.service.execute(run["id"])))
        results = []
        worker.start()
        self.assertTrue(entered.wait(5))
        requested = self.service.cancel(run["id"])
        self.assertTrue(requested["cancel_requested"])
        worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(results[0]["status"], "cancelled")
        self.assertEqual(results[0]["exit_state"], "cancelled")

    def test_approved_batch_can_be_revised_and_parent_is_superseded_after_approval(self):
        parent = self.submit(request_id="approved-for-revision")
        self._ready_for_review(parent["id"], [1, 2, 3])
        self.service.review(parent["id"], request_id="approve-parent", decision="approved")
        revision = self.service.request_revision(
            parent["id"], instructions="第2章冲突更具体，保留第1、3章", request_id="revise-approved"
        )
        self.assertEqual(revision["mode"], "revision")
        self.assertEqual(revision["status"], "queued")
        self.assertEqual(revision["parent_run_id"], parent["id"])
        self.assertEqual(revision["target_chapters"], [1, 2, 3])
        self.assertIn("第2章冲突更具体", revision["input"]["revision_instructions"])
        self.assertEqual(self.service.get(parent["id"])["status"], "approved")
        replay = self.service.request_revision(
            parent["id"], instructions="第2章冲突更具体，保留第1、3章", request_id="revise-approved"
        )
        self.assertEqual(replay["id"], revision["id"])
        self.service.execute(revision["id"])
        self._ready_for_review(revision["id"], [1, 2, 3])
        with self.assertRaisesRegex(ValidationError, "返修批次"):
            self.service.review(
                revision["id"], request_id="revision-no-next", decision="approved", next_chapters=[4, 5, 6]
            )
        approved = self.service.review(revision["id"], request_id="approve-revision", decision="approved")
        self.assertEqual(approved["status"], "approved")
        self.assertEqual(self.service.get(parent["id"])["superseded_by_run_id"], revision["id"])

    def test_revision_requires_approved_batch_and_rejects_active_lock(self):
        run = self.submit(request_id="not-approved-yet")
        with self.assertRaisesRegex(ConflictError, "已批准"):
            self.service.request_revision(run["id"], instructions="改一下", request_id="too-early-revision")
        self.service.cancel(run["id"])
        approved = self.submit(request_id="approved-lock-test")
        self._ready_for_review(approved["id"], [1, 2, 3])
        self.service.review(approved["id"], request_id="approve-lock-test", decision="approved")
        lock = BookLockService(self.store).acquire(self.book["id"], "global-review-test", "global_review")
        try:
            with self.assertRaisesRegex(ConflictError, "活动锁"):
                self.service.request_revision(approved["id"], instructions="改一下", request_id="locked-revision")
        finally:
            BookLockService(self.store).release(lock["id"], owner_id="global-review-test")

    def test_document_change_after_run_invalidates_review(self):
        (self.book_dir / "设定").mkdir()
        (self.book_dir / "设定" / "人物卡.md").write_text("# 人物卡\n- 姓名：乔宁\n", encoding="utf-8")
        run = self.submit(mode="planning", chapters=(), request_id="plan-doc-binding")
        self.service.execute(run["id"])
        self._ready_for_review(run["id"], [])
        DocumentService(self.store).save(
            self.book["id"], "设定/人物卡.md", "# 人物卡\n- 姓名：乔宁\n- 目标：重新入局\n",
            request_id="edit-after-run", expected_sha256=DocumentService(self.store).get_document(
                self.book["id"], "设定/人物卡.md"
            )["sha256"],
        )
        with self.assertRaisesRegex(ConflictError, "旧审阅失效"):
            self.service.review(run["id"], request_id="stale-review", decision="approved")

    def test_executed_run_without_output_digest_cannot_be_reviewed(self):
        run = self.submit(mode="planning", chapters=(), request_id="plan-missing-output-digest")
        original = self.service.documents.capture_changes
        self.service.documents.capture_changes = lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError("模拟捕获失败")
        )
        try:
            executed = self.service.execute(run["id"])
        finally:
            self.service.documents.capture_changes = original
        self.assertEqual(executed["status"], "awaiting_gate")
        self.assertIsNone(executed["output_document_bundle_digest"])
        self.assertIsNotNone(executed["started_at"])
        self._ready_for_review(run["id"], [])
        with self.assertRaisesRegex(ConflictError, "缺少本轮输出文档摘要"):
            self.service.review(run["id"], request_id="review-missing-output-digest", decision="approved")

    def test_review_child_lock_released_when_bundle_digest_fails(self):
        run = self.submit(request_id="review-child-lock-submit")
        self._ready_for_review(run["id"], [1, 2, 3])
        auth = ContinueAuthorizationService(self.store).grant(
            book_id=self.book["id"], granted_by="author", delegate="dev-agent", request_id="grant-child-lock"
        )
        original = self.service.documents.bundle_digest
        self.service.documents.bundle_digest = lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError("模拟摘要失败")
        )
        try:
            with self.assertRaisesRegex(RuntimeError, "模拟摘要失败"):
                self.service.review(
                    run["id"], request_id="review-child-lock", decision="approved",
                    authority="delegated", authorization_id=auth["id"], next_chapters=[4, 5, 6],
                )
        finally:
            self.service.documents.bundle_digest = original
        self.assertIsNone(BookLockService(self.store).get_active(self.book["id"]))

    def test_review_child_lock_released_when_approval_transaction_fails(self):
        run = self.submit(request_id="review-child-tx-submit")
        self._ready_for_review(run["id"], [1, 2, 3])
        auth = ContinueAuthorizationService(self.store).grant(
            book_id=self.book["id"], granted_by="author", delegate="dev-agent", request_id="grant-child-tx"
        )
        original = self.store.transaction

        class FailingConnection:
            def __init__(self, connection):
                self._connection = connection

            def execute(self, sql, *args, **kwargs):
                if sql.lstrip().startswith("UPDATE writing_runs SET status='approved'"):
                    raise RuntimeError("模拟审阅写入失败")
                return self._connection.execute(sql, *args, **kwargs)

            def __getattr__(self, name):
                return getattr(self._connection, name)

        @contextmanager
        def failing_transaction(*, immediate=False):
            with original(immediate=immediate) as db:
                yield FailingConnection(db)

        self.store.transaction = failing_transaction
        try:
            with self.assertRaisesRegex(RuntimeError, "模拟审阅写入失败"):
                self.service.review(
                    run["id"], request_id="review-child-tx", decision="approved",
                    authority="delegated", authorization_id=auth["id"], next_chapters=[4, 5, 6],
                )
        finally:
            self.store.transaction = original
        self.assertIsNone(BookLockService(self.store).get_active(self.book["id"]))

    def test_superseded_batch_cannot_be_revised_again(self):
        parent = self.submit(request_id="supersede-parent")
        self._ready_for_review(parent["id"], [1, 2, 3])
        self.service.review(parent["id"], request_id="approve-supersede-parent", decision="approved")
        revision = self.service.request_revision(
            parent["id"], instructions="第一次返修", request_id="revise-first"
        )
        self.service.execute(revision["id"])
        self._ready_for_review(revision["id"], [1, 2, 3])
        self.service.review(revision["id"], request_id="approve-first-revision", decision="approved")
        self.assertEqual(self.service.get(parent["id"])["superseded_by_run_id"], revision["id"])
        with self.assertRaisesRegex(ConflictError, "已被返修批次替代"):
            self.service.request_revision(
                parent["id"], instructions="第二次返修", request_id="revise-second"
            )

    def test_second_revision_cannot_overwrite_superseded_parent(self):
        parent = self.submit(request_id="supersede-guard-parent")
        self._ready_for_review(parent["id"], [1, 2, 3])
        self.service.review(parent["id"], request_id="approve-guard-parent", decision="approved")
        first = self.service.request_revision(
            parent["id"], instructions="第一次返修", request_id="guard-revise-first"
        )
        self.service.execute(first["id"])
        self._ready_for_review(first["id"], [1, 2, 3])
        self.service.review(first["id"], request_id="approve-guard-first", decision="approved")
        second_id = "run-second-revision"
        artifact = self.store.create_artifact_version(
            self.book["id"], "test_batch", {"run_id": second_id, "target": [1, 2, 3]}
        )
        with self.store.transaction() as db:
            db.execute(
                "INSERT INTO writing_runs(id,book_id,proposal_id,mode,target_chapters_json,status,"
                "parent_run_id,created_at,artifact_version_id) VALUES(?,?,?,?,?,?,?,?,?)",
                (second_id, self.book["id"], self.proposal["id"], "revision", "[1,2,3]",
                 "awaiting_review", parent["id"], now(), artifact["id"]),
            )
        with self.assertRaisesRegex(ConflictError, "已被其他返修替代"):
            self.service.review(second_id, request_id="approve-second-revision", decision="approved")
        self.assertEqual(self.service.get(parent["id"])["superseded_by_run_id"], first["id"])
        self.assertEqual(self.service.get(second_id)["status"], "awaiting_review")

    def test_continue_next_can_be_bounded_to_one_chapter_for_supervisor(self):
        parent = self.submit(request_id="continue-bounded-parent")
        self._ready_for_review(parent["id"], [1, 2, 3])
        self.service.review(parent["id"], request_id="approve-bounded-parent", decision="approved")
        child = self.service.continue_next(
            parent["id"], request_id="continue-one", max_chapters=1, max_total_chapters=1
        )
        self.assertEqual(child["target_chapters"], [4])
        auth = ContinueAuthorizationService(self.store).get(child["authorization_id"])
        self.assertEqual(auth["max_total_chapters"], 1)
        self.assertEqual(auth["max_batch_chapters"], 1)


if __name__ == "__main__":
    unittest.main()
