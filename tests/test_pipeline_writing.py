from __future__ import annotations

import tempfile
import unittest
import os
import threading
import time
from pathlib import Path

from pipeline.codex_adapter import CodexRunOutcome
from pipeline.authorizations import ContinueAuthorizationService
from pipeline.errors import ConflictError, ValidationError
from pipeline.proposals import FakeProposalGenerator, ProposalService
from pipeline.skills_pin import load_project_snapshot
from pipeline.store import PipelineStore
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


if __name__ == "__main__":
    unittest.main()
