from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from pipeline.book_locks import BookLockService
from pipeline.codex_adapter import CodexRunOutcome
from pipeline.documents import DocumentService
from pipeline.errors import ConflictError
from pipeline.global_review import GlobalReviewService
from pipeline.observability import PerformanceRecorder, StructuredLogger
from pipeline.proposals import FakeProposalGenerator, ProposalService
from pipeline.publishing import PublishingBridge
from pipeline.server import create_server
from pipeline.skills_pin import load_project_snapshot
from pipeline.store import PipelineStore
from pipeline.supervisor import SupervisorService
from pipeline.writing import WritingRunService

CHECKPOINT = json.dumps(
    {
        "outcome": "checkpoint",
        "summary": "集成测试模拟完成，等待 Gate",
        "questions": [],
        "requested_transition": "none",
    },
    ensure_ascii=False,
)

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

MODEL_SECRET = "sk-integration-model-secret-123456"
PUBLISHER_SECRET = "sk-integration-publisher-secret-123456"

_SNAPSHOT = None


def _snapshot():
    global _SNAPSHOT
    if _SNAPSHOT is None:
        _SNAPSHOT = load_project_snapshot()
    return _SNAPSHOT


class FakeWritingAdapter:
    def __init__(self):
        self.calls = []

    def run(self, request, *, cancel_event=None):
        self.calls.append(request)
        return CodexRunOutcome(
            state="succeeded",
            returncode=0,
            session_id="thread-integration-writing",
            tokens=42,
            last_message_path=request.last_message_path,
            events_path=request.events_path,
            stderr_path=request.stderr_path,
            last_message=CHECKPOINT,
            error=None,
            first_event_seconds=0.01,
            first_agent_message_seconds=0.02,
        )


class FakeReviewAdapter:
    def __init__(self, last_message=None):
        self.last_message = last_message or json.dumps(REVIEW_RESULT, ensure_ascii=False)
        self.requests = []

    def run(self, request, *, cancel_event=None):
        self.requests.append(request)
        return CodexRunOutcome(
            state="succeeded",
            returncode=0,
            session_id="thread-integration-review",
            tokens=321,
            last_message_path=request.last_message_path,
            events_path=request.events_path,
            stderr_path=request.stderr_path,
            last_message=self.last_message,
            error=None,
            first_event_seconds=0.1,
            first_agent_message_seconds=0.2,
        )


class FakeGate:
    """只模拟 Gate 通过后的状态与 artifact，不执行真实文件/追踪检查。"""

    def __init__(self, store):
        self.store = store
        self.calls = []

    def evaluate(self, run_id):
        self.calls.append(run_id)
        with self.store.transaction() as db:
            row = db.execute(
                "SELECT book_id,mode FROM writing_runs WHERE id=?", (run_id,)
            ).fetchone()
        if row is None:
            raise AssertionError(f"unknown run {run_id}")
        kind = "planning_bundle" if row["mode"] == "planning" else "writing_batch"
        artifact = self.store.create_artifact_version(
            row["book_id"], kind, {"run_id": run_id, "fake_gate": True}
        )
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "UPDATE writing_runs SET status='awaiting_review', artifact_version_id=?, error=NULL"
                " WHERE id=?",
                (artifact["id"], run_id),
            )
        return {"verdict": "pass", "artifact_version_id": artifact["id"]}


class FakeClock:
    def __init__(self, value="2026-01-01T00:00:00+08:00"):
        self.value = value

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value = (
            datetime.fromisoformat(self.value) + timedelta(seconds=seconds)
        ).isoformat()


class FakePublisherGateway:
    def __init__(self, *, books=None, secret=PUBLISHER_SECRET):
        self.books = books or []
        self.secret = secret

    def connection(self):
        return {
            "connected": True,
            "account_name": "integration-account",
            "books": self.books,
            "api_key": self.secret,
            "cookie": "session=" + self.secret,
            "token": self.secret,
        }

    def capabilities(self):
        return SimpleNamespace(
            platform_auto_cover=True, persistent_idempotency=True, version="0.4.0"
        )

    def submit(self, operation, payload, *, idempotency_key):
        raise AssertionError("integration test must not submit publisher operations")

    def find_by_request(self, key):
        return None

    def get_job(self, job_id):
        raise AssertionError("integration test must not query publisher jobs")


def _all_keys(value):
    keys = set()
    if isinstance(value, dict):
        for key, item in value.items():
            keys.add(str(key))
            keys.update(_all_keys(item))
    elif isinstance(value, list):
        for item in value:
            keys.update(_all_keys(item))
    return keys


class _LocalIntegrationBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.book_dir = self.root / "book"
        (self.book_dir / "设定").mkdir(parents=True)
        (self.book_dir / "大纲").mkdir()
        (self.book_dir / "正文").mkdir()
        (self.book_dir / "设定" / "人物卡.md").write_text(
            "# 人物卡：林舟\n\n姓名：林舟\n别名：小舟\n年龄：二十\n", encoding="utf-8"
        )
        (self.book_dir / "大纲" / "细纲_第001章.md").write_text(
            "# 第1章 细纲\n\n第1章：林舟登场。\n", encoding="utf-8"
        )
        (self.book_dir / "正文" / "第001章_测试.md").write_text(
            "# 第1章 测试\n\n林舟来到小镇。\n", encoding="utf-8"
        )
        self._old_model_config = os.environ.get("PEN_PIPELINE_MODEL_CONFIG")
        model_config = self.root / "model-config.json"
        model_config.write_text(
            json.dumps(
                {
                    "USE_LOCAL_CODEX": False,
                    "MODELS": [{"name": "integration-model"}],
                    "BASEURL": "http://127.0.0.1:9/v1",
                    "APIKEY": MODEL_SECRET,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        os.environ["PEN_PIPELINE_MODEL_CONFIG"] = str(model_config)

        self.store = PipelineStore(self.root / "pipeline.db")
        self.snapshot = _snapshot()
        self.logger = StructuredLogger(self.root / "logs" / "pipeline.jsonl")
        self.perf = PerformanceRecorder(self.store)
        self.locks = BookLockService(self.store)
        self.documents = DocumentService(self.store)
        self.adapter = FakeWritingAdapter()
        self.writing = WritingRunService(
            self.store,
            self.snapshot,
            artifact_root=self.root / "artifacts",
            codex_home=self.root / "codex-home",
            adapter=self.adapter,
            locks=self.locks,
            documents=self.documents,
            perf=self.perf,
            logger=self.logger,
        )
        self.gate = FakeGate(self.store)
        self.proposals = ProposalService(self.store, FakeProposalGenerator())
        self.book = self.store.create_book(title="集成测试书", directory=self.book_dir)
        self.book_id = self.book["id"]
        draft = self.proposals.generate(
            self.book_id,
            idea="一个关于主动选择与重建生活的故事",
            request_id="integration-proposal",
        )
        self.proposal = self.proposals.confirm(
            draft["id"], request_id="integration-confirm", accept_recommended=True
        )

    def tearDown(self):
        if self._old_model_config is None:
            os.environ.pop("PEN_PIPELINE_MODEL_CONFIG", None)
        else:
            os.environ["PEN_PIPELINE_MODEL_CONFIG"] = self._old_model_config
        self.tmp.cleanup()

    def _submit_and_execute(self, mode, target, request_id):
        run = self.writing.submit(
            self.book_id,
            self.proposal["id"],
            mode=mode,
            target_chapters=target,
            request_id=request_id,
        )
        self.assertEqual(run["status"], "queued")
        executed = self.writing.execute(run["id"])
        self.assertEqual(executed["status"], "awaiting_gate", executed)
        verdict = self.gate.evaluate(run["id"])
        self.assertEqual(verdict["verdict"], "pass")
        current = self.writing.get(run["id"])
        self.assertEqual(current["status"], "awaiting_review", current)
        self.assertTrue(current["artifact_version_id"])
        return current

    def _approve(self, run_id, request_id):
        result = self.writing.review(run_id, request_id=request_id, decision="approved")
        self.assertEqual(result["status"], "approved", result)
        self.assertEqual(result["review_result"], "approved")
        return result

    def _approved_drafting_run(self, request_id="run-drafting"):
        run = self._submit_and_execute("drafting", [1, 2, 3], request_id)
        self._approve(run["id"], request_id + "-review")
        return self.writing.get(run["id"])

    def _log_text(self):
        return (
            self.logger.path.read_text(encoding="utf-8")
            if self.logger.path.exists()
            else ""
        )

    def _assert_no_secret(self, *secrets):
        log_text = self._log_text()
        perf_text = json.dumps(self.perf.recent(limit=1000), ensure_ascii=False)
        for secret in secrets:
            self.assertNotIn(secret, log_text)
            self.assertNotIn(secret, perf_text)


class LocalPipelineIntegrationTests(_LocalIntegrationBase):
    def test_planning_drafting_revision_flow_and_supersede(self):
        plan = self._submit_and_execute("planning", [], "run-plan")
        self._approve(plan["id"], "review-plan")

        drafting = self.writing.start_drafting(
            plan["id"], target_chapters=[1, 2, 3], request_id="start-drafting"
        )
        self.assertEqual(drafting["status"], "queued")
        self.assertEqual(drafting["mode"], "drafting")
        self.assertEqual(drafting["parent_run_id"], plan["id"])
        executed = self.writing.execute(drafting["id"])
        self.assertEqual(executed["status"], "awaiting_gate")
        self.gate.evaluate(drafting["id"])
        self.assertEqual(self.writing.get(drafting["id"])["status"], "awaiting_review")
        self._approve(drafting["id"], "review-drafting")

        revision = self.writing.request_revision(
            drafting["id"],
            instructions="把第2章的冲突提前",
            request_id="request-revision",
        )
        self.assertEqual(revision["status"], "queued")
        self.assertEqual(revision["mode"], "revision")
        self.assertEqual(revision["parent_run_id"], drafting["id"])
        self.assertEqual(revision["target_chapters"], [1, 2, 3])
        executed_revision = self.writing.execute(revision["id"])
        self.assertEqual(executed_revision["status"], "awaiting_gate")
        self.gate.evaluate(revision["id"])
        self.assertEqual(self.writing.get(revision["id"])["status"], "awaiting_review")
        self._approve(revision["id"], "review-revision")

        parent = self.writing.get(drafting["id"])
        self.assertEqual(parent["superseded_by_run_id"], revision["id"])
        with self.store.transaction() as db:
            rows = db.execute(
                "SELECT id FROM writing_runs WHERE book_id=? AND status='approved'"
                " AND artifact_version_id IS NOT NULL AND superseded_by_run_id IS NULL"
                " AND mode IN ('drafting','revision')",
                (self.book_id,),
            ).fetchall()
        self.assertEqual([row["id"] for row in rows], [revision["id"]])

        bridge = PublishingBridge(self.store, FakePublisherGateway())
        share = bridge.current_book_share(self.book_id)
        self.assertEqual(share["gate"]["approved_chapters"], [1, 2, 3])
        self.assertEqual(share["gate"]["pending"], [])

        self.assertEqual(len(self.adapter.calls), 3)
        self.assertEqual(self.gate.calls, [plan["id"], drafting["id"], revision["id"]])
        summary = {row["name"]: row for row in self.perf.summary()}
        self.assertIn("writing.run.execute", summary)
        self.assertEqual(summary["writing.run.execute"]["count"], 3)
        self.assertIn("writing.run.finished", self._log_text())
        self._assert_no_secret(MODEL_SECRET)

    def test_document_edit_invalidates_review_and_restore_creates_version(self):
        run = self._submit_and_execute("drafting", [1, 2, 3], "run-doc-edit")
        document = self.documents.get_document(self.book_id, "设定/人物卡.md")
        self.assertEqual(document["version"], 1)
        saved = self.documents.save(
            self.book_id,
            "设定/人物卡.md",
            "# 人物卡：林舟\n\n姓名：林舟\n年龄：二十一\n",
            request_id="doc-edit-1",
            expected_sha256=document["sha256"],
            note="改年龄",
        )
        self.assertEqual(saved["version"], 2)
        self.assertEqual(saved["source"], "manual")
        with self.assertRaisesRegex(ConflictError, "旧审阅失效"):
            self.writing.review(
                run["id"], request_id="review-after-edit", decision="approved"
            )
        self.assertEqual(self.writing.get(run["id"])["status"], "awaiting_review")

        history = self.documents.history(self.book_id, "设定/人物卡.md")
        initial_id = history[-1]["id"]
        restored = self.documents.restore(
            self.book_id,
            "设定/人物卡.md",
            initial_id,
            request_id="doc-restore-1",
            note="恢复初始",
        )
        self.assertEqual(restored["version"], 3)
        self.assertEqual(restored["source"], "restore")
        self.assertEqual(restored["restored_from_id"], initial_id)
        history = self.documents.history(self.book_id, "设定/人物卡.md")
        self.assertEqual([item["version"] for item in history], [3, 2, 1])
        self.assertEqual(
            [item["source"] for item in history], ["restore", "manual", "initial"]
        )

    def test_global_review_lock_and_to_revision(self):
        approved = self._approved_drafting_run("run-global-review")
        review_adapter = FakeReviewAdapter()
        review_service = GlobalReviewService(
            self.store,
            self.snapshot,
            artifact_root=self.root / "artifacts",
            codex_home=self.root / "codex-home",
            adapter=review_adapter,
            locks=self.locks,
            perf=self.perf,
            logger=self.logger,
        )
        review = review_service.start(
            self.book_id, request_id="global-start", instructions="重点看中段节奏"
        )
        self.assertEqual(review["status"], "queued")
        lock = self.locks.get_active(self.book_id)
        self.assertIsNotNone(lock)
        self.assertEqual(lock["kind"], "global_review")
        self.assertEqual(lock["owner_id"], review["id"])

        before = len(self.writing.list_for_book(self.book_id))
        with self.assertRaises(ConflictError):
            self.writing.submit(
                self.book_id,
                self.proposal["id"],
                mode="drafting",
                target_chapters=[4, 5, 6],
                request_id="blocked-by-global-review",
            )
        self.assertEqual(len(self.writing.list_for_book(self.book_id)), before)

        done = review_service.execute(review["id"])
        self.assertEqual(done["status"], "succeeded", done)
        self.assertEqual(done["result"]["summary"], REVIEW_RESULT["summary"])
        self.assertEqual(len(done["result"]["issues"]), 2)
        self.assertIsNone(self.locks.get_active(self.book_id))
        request = review_adapter.requests[0]
        self.assertEqual(request.sandbox, "read-only")
        self.assertFalse(request.network_access)
        self.assertEqual(request.output_schema_path.name, "global_review.schema.json")

        revision = review_service.to_revision(
            review["id"],
            0,
            request_id="global-to-revision",
            writing_service=self.writing,
        )
        self.assertEqual(revision["status"], "queued")
        self.assertEqual(revision["mode"], "revision")
        self.assertEqual(revision["parent_run_id"], approved["id"])
        self.assertEqual(revision["target_chapters"], [1, 2, 3])
        stored = self.writing.get(revision["id"])
        self.assertIn("第 2 章", stored["input"]["revision_instructions"])
        self.assertIn("把设定拆进第 3 章", stored["input"]["revision_instructions"])
        summary = {row["name"]: row for row in self.perf.summary()}
        self.assertIn("global_review.execute", summary)
        self.assertIn("writing.run.execute", summary)

    def test_supervisor_budget_and_no_auto_approval(self):
        approved = self._approved_drafting_run("run-supervisor-base")
        clock = FakeClock()
        supervisor = SupervisorService(
            self.store, self.writing, clock=clock, perf=self.perf, logger=self.logger
        )
        session = supervisor.start(
            self.book_id,
            request_id="supervisor-start",
            max_batches=2,
            max_chapters=6,
            interval_seconds=5,
            backoff_seconds=30,
        )
        self.assertEqual(session["status"], "active")

        first = supervisor.tick()
        self.assertEqual(len(first["started"]), 1, first)
        run1_id = first["started"][0]["run_id"]
        self.assertEqual(first["started"][0]["chapters"], 3)
        run1 = self.writing.get(run1_id)
        self.assertEqual(run1["status"], "queued")
        self.assertEqual(run1["mode"], "drafting")
        self.assertEqual(run1["target_chapters"], [4, 5, 6])
        self.assertEqual(run1["parent_run_id"], approved["id"])
        self.assertEqual(self.writing.get(approved["id"])["status"], "approved")

        executed1 = self.writing.execute(run1_id)
        self.assertEqual(executed1["status"], "awaiting_gate")
        self.gate.evaluate(run1_id)
        self.assertEqual(self.writing.get(run1_id)["status"], "awaiting_review")
        self._approve(run1_id, "review-supervisor-1")

        clock.advance(10)
        second = supervisor.tick()
        self.assertEqual(len(second["started"]), 1, second)
        run2_id = second["started"][0]["run_id"]
        self.assertEqual(second["started"][0]["chapters"], 3)
        run2 = self.writing.get(run2_id)
        self.assertEqual(run2["status"], "queued")
        self.assertEqual(run2["target_chapters"], [7, 8, 9])
        self.assertEqual(run2["parent_run_id"], run1_id)

        executed2 = self.writing.execute(run2_id)
        self.assertEqual(executed2["status"], "awaiting_gate")
        self.gate.evaluate(run2_id)
        self.assertEqual(self.writing.get(run2_id)["status"], "awaiting_review")
        self._approve(run2_id, "review-supervisor-2")

        clock.advance(10)
        third = supervisor.tick()
        self.assertEqual(third["started"], [])
        self.assertEqual(len(third["completed"]), 1, third)
        self.assertEqual(third["completed"][0]["session_id"], session["id"])
        final = supervisor.get(session["id"])
        self.assertEqual(final["status"], "completed")
        self.assertEqual(final["batches_started"], 2)
        self.assertEqual(final["chapters_started"], 6)
        self.assertIsNone(final["next_run_at"])

        kinds = [
            event["kind"]
            for event in self.store.list_events(book_id=self.book_id, limit=1000)
        ]
        self.assertEqual(kinds.count("supervisor.batch_queued"), 2)
        self.assertEqual(kinds.count("supervisor.completed"), 1)
        summary = {row["name"]: row for row in self.perf.summary()}
        self.assertIn("supervisor.tick", summary)
        self.assertGreaterEqual(summary["supervisor.tick"]["count"], 3)

    def test_publisher_share_excludes_other_book_and_secrets(self):
        other_dir = self.root / "book-b"
        other_dir.mkdir()
        other = self.store.create_book(title="另一本书B", directory=other_dir)
        gateway = FakePublisherGateway(
            books=[{"id": other["id"], "title": other["title"]}],
            secret=PUBLISHER_SECRET,
        )
        bridge = PublishingBridge(self.store, gateway)
        share = bridge.current_book_share(self.book_id)
        self.assertEqual(share["book"]["id"], self.book_id)
        self.assertEqual(share["book"]["title"], self.book["title"])
        self.assertEqual(
            share["excluded"],
            ["other_books", "model_config", "api_keys", "cookies", "raw_logs"],
        )
        serialized = json.dumps(share, ensure_ascii=False)
        self.assertNotIn(other["id"], serialized)
        self.assertNotIn(other["title"], serialized)
        self.assertNotIn(PUBLISHER_SECRET, serialized)
        keys = _all_keys(share)
        for forbidden in (
            "api_key",
            "cookie",
            "token",
            "secret",
            "password",
            "authorization",
        ):
            self.assertNotIn(forbidden, keys)

        self.logger.log(
            "INFO",
            "integration.secret_probe",
            api_key=PUBLISHER_SECRET,
            cookie=PUBLISHER_SECRET,
            note="prefix " + PUBLISHER_SECRET + " suffix",
        )
        self.perf.record(
            "integration.secret_probe",
            1.0,
            metadata={
                "token": PUBLISHER_SECRET,
                "note": "prefix " + PUBLISHER_SECRET + " suffix",
            },
        )
        self._assert_no_secret(PUBLISHER_SECRET, MODEL_SECRET)
        probe = self.logger.tail(event="integration.secret_probe")["items"][-1]
        self.assertEqual(probe["api_key"], "[REDACTED]")
        self.assertEqual(probe["cookie"], "[REDACTED]")
        self.assertNotIn(PUBLISHER_SECRET, probe["note"])
        self.assertIn("[REDACTED]", probe["note"])
        perf_probe = next(
            row
            for row in self.perf.recent(limit=100)
            if row["name"] == "integration.secret_probe"
        )
        self.assertEqual(perf_probe["metadata"]["token"], "[REDACTED]")
        self.assertNotIn(PUBLISHER_SECRET, perf_probe["metadata"]["note"])
        self.assertIn("[REDACTED]", perf_probe["metadata"]["note"])
        summary = {row["name"]: row for row in self.perf.summary()}
        self.assertIn("integration.secret_probe", summary)


class ServerPipelineIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.book_dir = self.root / "book"
        (self.book_dir / "设定").mkdir(parents=True)
        (self.book_dir / "设定" / "人物卡.md").write_text(
            "# 人物卡：林舟\n\n姓名：林舟\n别名：小舟\n", encoding="utf-8"
        )
        self._old_model_config = os.environ.get("PEN_PIPELINE_MODEL_CONFIG")
        model_config = self.root / "model-config.json"
        model_config.write_text(
            json.dumps(
                {
                    "USE_LOCAL_CODEX": False,
                    "MODELS": [{"name": "integration-model"}],
                    "BASEURL": "http://127.0.0.1:9/v1",
                    "APIKEY": MODEL_SECRET,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        os.environ["PEN_PIPELINE_MODEL_CONFIG"] = str(model_config)

        self.store = PipelineStore(self.root / "pipeline.db")
        self.snapshot = _snapshot()
        self.logger = StructuredLogger(self.root / "logs" / "pipeline.jsonl")
        self.perf = PerformanceRecorder(self.store)
        self.locks = BookLockService(self.store)
        self.documents = DocumentService(self.store)
        self.adapter = FakeWritingAdapter()
        self.writing = WritingRunService(
            self.store,
            self.snapshot,
            artifact_root=self.root / "artifacts",
            codex_home=self.root / "codex-home",
            adapter=self.adapter,
            locks=self.locks,
            documents=self.documents,
            perf=self.perf,
            logger=self.logger,
        )
        self.gate = FakeGate(self.store)
        self.review_adapter = FakeReviewAdapter()
        self.global_review = GlobalReviewService(
            self.store,
            self.snapshot,
            artifact_root=self.root / "artifacts",
            codex_home=self.root / "codex-home",
            adapter=self.review_adapter,
            locks=self.locks,
            perf=self.perf,
            logger=self.logger,
        )
        self.supervisor = SupervisorService(
            self.store, self.writing, perf=self.perf, logger=self.logger
        )
        self.book = self.store.create_book(title="服务端集成测试书", directory=self.book_dir)
        self.book_id = self.book["id"]
        self.initial_document = self.documents.get_document(
            self.book_id, "设定/人物卡.md"
        )
        self.server = create_server(
            port=0,
            db_path=self.root / "pipeline.db",
            quiet=True,
            proposal_generator=FakeProposalGenerator(),
            writing_service=self.writing,
            writing_gate=self.gate,
            document_service=self.documents,
            global_review_service=self.global_review,
            supervisor_service=self.supervisor,
            book_lock_service=self.locks,
            publication_bridge=PublishingBridge(self.store, FakePublisherGateway()),
            logger=self.logger,
            perf=self.perf,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        with urllib.request.urlopen(
            self.base + "/api/pipeline/bootstrap", timeout=10
        ) as response:
            self.session = json.loads(response.read().decode("utf-8"))["session"]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        if self._old_model_config is None:
            os.environ.pop("PEN_PIPELINE_MODEL_CONFIG", None)
        else:
            os.environ["PEN_PIPELINE_MODEL_CONFIG"] = self._old_model_config
        self.tmp.cleanup()

    def _get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as response:
            return (
                response.status,
                json.loads(response.read().decode("utf-8")),
                response.headers,
            )

    def _post(self, path, body, key):
        request = urllib.request.Request(
            self.base + path,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Pipeline-Session": self.session,
                "Idempotency-Key": key,
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            return (
                response.status,
                json.loads(response.read().decode("utf-8")),
                response.headers,
            )

    def test_server_health_documents_logs_metrics(self):
        status, health, headers = self._get("/api/pipeline/health?secret=abc")
        self.assertEqual(status, 200)
        self.assertTrue(health["ok"])
        request_id = headers.get("X-Request-ID")
        self.assertTrue(request_id)
        self.assertEqual(len(request_id), 16)

        status, saved, headers = self._post(
            f"/api/pipeline/books/{self.book_id}/documents/save",
            {
                "path": "设定/人物卡.md",
                "content": "# 人物卡：林舟\n\n姓名：林舟\n年龄：二十一\n",
                "expected_sha256": self.initial_document["sha256"],
                "note": "服务端保存",
            },
            "server-doc-save-1",
        )
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved["version"], 2)
        self.assertEqual(saved["source"], "manual")
        self.assertTrue(headers.get("X-Request-ID"))

        status, logs, headers = self._get(
            "/api/pipeline/logs?event=http.request&limit=50"
        )
        self.assertEqual(status, 200)
        self.assertTrue(logs["items"])
        self.assertTrue(all(item["event"] == "http.request" for item in logs["items"]))
        self.assertTrue(
            any(item["route"] == "/api/pipeline/health" for item in logs["items"])
        )
        self.assertNotIn("secret=abc", json.dumps(logs, ensure_ascii=False))
        self.assertTrue(headers.get("X-Request-ID"))

        status, metrics, headers = self._get("/api/pipeline/metrics")
        self.assertEqual(status, 200)
        self.assertTrue(headers.get("X-Request-ID"))
        for key in ("performance", "setup", "global_reviews", "supervisor"):
            self.assertIn(key, metrics)
        names = {row["name"] for row in metrics["performance"]}
        self.assertIn("http.request", names)
        self.assertIn("documents.save", names)
        self.assertNotIn(MODEL_SECRET, json.dumps(metrics, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
