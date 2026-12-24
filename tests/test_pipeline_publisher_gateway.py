from __future__ import annotations

import unittest

from pipeline.publisher import (
    InMemoryPublisherGateway,
    PublisherBusy,
    PublisherConflict,
    PublisherGateway,
    PublisherNotFound,
)


class FakePublisherGatewayTests(unittest.TestCase):
    def setUp(self):
        self.gateway = InMemoryPublisherGateway()

    def test_contract_requires_explicit_key_and_records_replay(self):
        self.assertIsInstance(self.gateway, PublisherGateway)
        with self.assertRaises(ValueError):
            self.gateway.submit("plan", {"x": 1}, idempotency_key="")
        first = self.gateway.submit("plan", {"x": 1}, idempotency_key="key-1")
        self.assertFalse(first.replayed)
        again = self.gateway.submit("plan", {"x": 1}, idempotency_key="key-1")
        self.assertTrue(again.replayed)
        self.assertEqual(first.job_id, again.job_id)
        self.assertEqual(len(self.gateway.calls), 2)
        self.assertEqual(self.gateway.find_by_request("key-1")["id"], first.job_id)
        self.assertIsNone(self.gateway.find_by_request("missing"))

    def test_changed_payload_or_operation_same_key_conflicts(self):
        first = self.gateway.submit("plan", {"x": 1}, idempotency_key="key-2")
        with self.assertRaises(PublisherConflict):
            self.gateway.submit("plan", {"x": 2}, idempotency_key="key-2")
        with self.assertRaises(PublisherConflict):
            self.gateway.submit("execute_batch", {"x": 1}, idempotency_key="key-2")
        self.assertEqual(self.gateway.get_job(first.job_id)["state"], "RUNNING")

    def test_second_different_key_is_busy_then_allowed_after_terminal(self):
        first = self.gateway.submit("plan", {"x": 1}, idempotency_key="key-3")
        with self.assertRaises(PublisherBusy):
            self.gateway.submit("plan", {"x": 2}, idempotency_key="key-4")
        # 同键重放仍返回原任务，而不是 busy。
        self.assertTrue(self.gateway.submit("plan", {"x": 1}, idempotency_key="key-3").replayed)
        self.gateway.finish(first.job_id, result={"ok": True})
        second = self.gateway.submit("plan", {"x": 2}, idempotency_key="key-4")
        self.assertNotEqual(second.job_id, first.job_id)
        self.assertEqual(self.gateway.find_by_request("key-3")["state"], "SUCCEEDED")

    def test_unknown_job_is_not_silently_success(self):
        with self.assertRaises(PublisherNotFound):
            self.gateway.get_job("missing")

    def test_capability_does_not_claim_real_publisher(self):
        caps = self.gateway.capabilities()
        self.assertEqual(caps.name, "in-memory-fake-publisher")
        self.assertIn("仅供测试", caps.note)
        self.assertTrue(caps.platform_auto_cover)


if __name__ == "__main__":
    unittest.main()
