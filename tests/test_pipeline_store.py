from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from pipeline.authorizations import ContinueAuthorizationService
from pipeline.errors import AuthorizationError, ConflictError, ValidationError
from pipeline.store import PipelineStore, now


class PipelineStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.store = PipelineStore(self.base / "pipeline.db")
        self.book_dir = self.base / "book"
        self.book_dir.mkdir()
        self.book = self.store.create_book(title="测试新书", directory=self.book_dir)

    def tearDown(self):
        self.tmp.cleanup()

    def test_schema_initializes_idempotently_and_is_separate_from_demo_db(self):
        self.assertEqual(self.store.schema_version(), 16)
        self.store.initialize()
        self.assertEqual(self.store.schema_version(), 16)
        with self.store.transaction() as db:
            names = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for name in (
            "books",
            "proposals",
            "events",
            "commands",
            "artifact_versions",
            "gate_results",
            "continue_authorizations",
            "review_decisions",
        ):
            self.assertIn(name, names)
        self.assertNotEqual(self.store.path.name, "ui-demo.db")
        self.assertEqual(self.store.get_book(self.book["id"])["platform_mode"], "complete")

    def test_book_and_event_are_persisted_with_payload(self):
        other = self.store.create_book(title="第二本", directory=self.base / "other")
        self.assertEqual(len(self.store.list_books()), 2)
        with self.assertRaises(ConflictError):
            self.store.create_book(title="重复路径", directory=self.book_dir)
        first = self.store.add_event("test.started", {"n": 1}, book_id=self.book["id"], actor="tester")
        second = self.store.add_event("test.finished", {"n": 2}, book_id=other["id"], actor="tester")
        self.assertGreater(second, first)
        events = self.store.list_events(book_id=self.book["id"], after_id=0)
        self.assertEqual(len(events), 2)  # created book event + test.started
        self.assertEqual(events[-1]["payload"], {"n": 1})
        self.assertEqual([e["kind"] for e in self.store.list_events(after_id=first)], ["test.finished"])

    def test_local_command_idempotency_and_payload_conflict(self):
        payload = {"book": "b", "x": 1}
        self.assertIsNone(self.store.run_command("req-1", "command", payload))
        self.store.save_command_result("req-1", "command", payload, {"ok": True})
        self.assertEqual(self.store.run_command("req-1", "command", payload), {"ok": True})
        with self.assertRaisesRegex(ConflictError, "载荷或命令类型不同"):
            self.store.run_command("req-1", "command", {"book": "b", "x": 2})

    def test_artifact_version_is_content_addressed(self):
        manifest = {"chapters": [1], "sha256": "a" * 64}
        one = self.store.create_artifact_version(self.book["id"], "writing_batch", manifest)
        again = self.store.create_artifact_version(self.book["id"], "writing_batch", manifest)
        self.assertEqual(one["id"], again["id"])
        with self.assertRaisesRegex(ConflictError, "不同 manifest"):
            self.store.create_artifact_version(
                self.book["id"], "writing_batch", {"chapters": [2]}, version_digest=one["version_digest"]
            )
        gate = self.store.record_gate_result(
            one["id"], gate_version="test-gate@1", verdict="pass", payload={"checks": []}
        )
        self.assertEqual(gate["verdict"], "pass")

    def test_validation_rejects_relative_directory_and_bad_platform_mode(self):
        with self.assertRaises(ValidationError):
            self.store.create_book(title="x", directory=Path("relative"))
        with self.assertRaises(ValidationError):
            self.store.create_book(title="x", directory=self.base / "x", platform_mode="unknown")


class ContinueAuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.store = PipelineStore(self.base / "pipeline.db")
        (self.base / "book").mkdir()
        self.book = self.store.create_book(title="授权测试", directory=self.base / "book")
        self.service = ContinueAuthorizationService(self.store)

    def tearDown(self):
        self.tmp.cleanup()

    def grant(self, request_id="grant-1", **kwargs):
        return self.service.grant(
            book_id=self.book["id"],
            granted_by="author",
            delegate="dev-agent",
            request_id=request_id,
            **kwargs,
        )

    def review(self, auth_id, start, end, next_pair, *, request_id=None, gate=True, authority="delegated", actor="dev-agent"):
        return self.service.record_review(
            auth_id,
            request_id=request_id or f"rev-{start}-{end}-{next_pair}",
            actor=actor,
            authority=authority,
            decision="approved_continue",
            batch_chapters=list(range(start, end + 1)),
            next_chapters=list(range(next_pair[0], next_pair[1] + 1)) if next_pair else [],
            gate_passed=gate,
        )

    def test_grant_is_bounded_and_idempotent(self):
        auth = self.grant()
        same = self.grant()
        self.assertEqual(auth["id"], same["id"])
        self.assertEqual(auth["max_total_chapters"], 10)
        self.assertEqual(auth["max_batch_chapters"], 3)
        self.assertFalse(auth["conditions"]["platform_actions_allowed"])
        self.assertEqual(auth["approved_count"], 0)
        self.assertFalse(auth["exhausted"])
        # 2026-12-25 起创作不设十章硬上限；授权上限只防误用，发布资料才检查前 10 章。
        self.assertEqual(self.grant("grant-large", max_total_chapters=1000)["max_total_chapters"], 1000)
        with self.assertRaises(ValidationError):
            self.grant("grant-too-many", max_total_chapters=1001)
        with self.assertRaises(ValidationError):
            self.service.grant(book_id=self.book["id"], granted_by="author", delegate="author", request_id="same")

    def test_three_chapter_batches_continue_to_ten_and_then_stop(self):
        auth = self.grant()
        auth_id = auth["id"]
        first = self.review(auth_id, 1, 3, (4, 6))
        self.assertEqual(first["approved_count"], 3)
        second = self.review(auth_id, 4, 6, (7, 9))
        self.assertEqual(second["approved_count"], 6)
        third = self.review(auth_id, 7, 9, (10, 10))
        self.assertEqual(third["approved_count"], 9)
        last = self.review(auth_id, 10, 10, None, request_id="rev-final")
        self.assertEqual(last["approved_count"], 10)
        self.assertTrue(last["exhausted"])
        self.assertEqual(last["remaining"], 0)
        with self.assertRaisesRegex(AuthorizationError, "累计批准超过"):
            self.review(auth_id, 11, 11, None, request_id="rev-eleven")
        self.assertEqual(last["decisions"][0]["authority"], "delegated")
        self.assertEqual(len(last["decisions"]), 4)

    def test_reaching_ten_cannot_request_another_batch(self):
        auth_id = self.grant()["id"]
        self.review(auth_id, 1, 3, (4, 6))
        self.review(auth_id, 4, 6, (7, 9))
        self.review(auth_id, 7, 9, (10, 10))
        # 最后一批恰好到 10 后又指定 11，应当整次拒绝且不留下第 5 次决定。
        with self.assertRaisesRegex(AuthorizationError, "不得再指定下一批"):
            self.review(auth_id, 10, 10, (11, 11), request_id="rev-too-many")
        state = self.service.get(auth_id)
        self.assertEqual(state["approved_count"], 9)
        self.assertEqual(len(state["decisions"]), 3)
        final = self.review(auth_id, 10, 10, None, request_id="rev-final")
        self.assertEqual(final["approved_count"], 10)
        with self.assertRaisesRegex(AuthorizationError, "累计批准超过"):
            self.review(auth_id, 11, 11, None, request_id="rev-eleven-bad-gap")

    def test_delegated_requires_gate_and_no_hard_issue_and_correct_actor(self):
        auth_id = self.grant()["id"]
        with self.assertRaisesRegex(AuthorizationError, "Gate 未通过"):
            self.review(auth_id, 1, 3, (4, 6), gate=False, request_id="gate-fail")
        with self.assertRaisesRegex(AuthorizationError, "不是授权人或已登记代理"):
            self.review(auth_id, 1, 3, (4, 6), actor="codex-writer", request_id="writer-self")
        with self.assertRaisesRegex(AuthorizationError, "只有已登记的代理"):
            self.service.record_review(
                auth_id,
                request_id="wrong-authority",
                actor="author",
                authority="delegated",
                decision="approved_continue",
                batch_chapters=[1, 2, 3],
                next_chapters=[4, 5, 6],
                gate_passed=True,
            )
        self.assertEqual(self.service.get(auth_id)["approved_count"], 0)

    def test_revoke_and_expiry_block_approval(self):
        auth_id = self.grant()["id"]
        revoked = self.service.revoke(auth_id, revoked_by="author", reason="暂停")
        self.assertIsNotNone(revoked["revoked_at"])
        with self.assertRaisesRegex(AuthorizationError, "已撤销"):
            self.review(auth_id, 1, 3, (4, 6), request_id="after-revoke")
        expired_at = (datetime.fromisoformat(now()) - timedelta(seconds=1)).isoformat(timespec="seconds")
        second = self.grant("grant-expired", expires_at=expired_at)
        with self.assertRaisesRegex(AuthorizationError, "已过期"):
            self.review(second["id"], 1, 3, (4, 6), request_id="after-expiry")

    def test_manual_author_can_pause_without_consuming_and_delegation_idempotent(self):
        auth_id = self.grant()["id"]
        paused = self.service.record_review(
            auth_id,
            request_id="manual-pause",
            actor="author",
            authority="manual",
            decision="approved_stop",
            batch_chapters=[1, 2, 3],
            gate_passed=True,
        )
        self.assertEqual(paused["approved_count"], 0)
        first = self.review(auth_id, 1, 3, (4, 6), request_id="same-request")
        again = self.review(auth_id, 1, 3, (4, 6), request_id="same-request")
        self.assertEqual(first["approved_count"], 3)
        self.assertEqual(first["decision_id"], again["decision_id"])
        self.assertEqual(len(again["decisions"]), 2)  # manual pause + one approved
        with self.assertRaisesRegex(ConflictError, "载荷或命令类型不同"):
            self.review(auth_id, 1, 3, (4, 5), request_id="same-request")

    def test_batch_must_be_contiguous_three_max_and_start_at_next(self):
        auth_id = self.grant()["id"]
        with self.assertRaisesRegex(ValidationError, "唯一且连续"):
            self.service.record_review(
                auth_id,
                request_id="bad-batch",
                actor="dev-agent",
                authority="delegated",
                decision="approved_continue",
                batch_chapters=[1, 3],
                next_chapters=[],
                gate_passed=True,
            )
        with self.assertRaisesRegex(AuthorizationError, "不能跳过或重复"):
            self.service.record_review(
                auth_id,
                request_id="wrong-start",
                actor="dev-agent",
                authority="delegated",
                decision="approved_continue",
                batch_chapters=[2, 3, 4],
                next_chapters=[],
                gate_passed=True,
            )
        self.review(auth_id, 1, 3, (4, 6))
        with self.assertRaisesRegex(AuthorizationError, "不能跳过或重复"):
            self.review(auth_id, 2, 4, (5, 7), request_id="overlap")


if __name__ == "__main__":
    unittest.main()
