from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from pipeline.book_locks import BookLockService
from pipeline.errors import AuthorizationError, ConflictError, NotFoundError, ValidationError
from pipeline.store import PipelineStore


class FakeClock:
    """可推进的确定性时钟，返回带时区的 ISO 字符串。"""

    def __init__(self, start: str = "2026-01-01T00:00:00+08:00"):
        self.current = datetime.fromisoformat(start)

    def __call__(self) -> str:
        return self.current.isoformat(timespec="seconds")

    def advance(self, seconds: int) -> None:
        self.current += timedelta(seconds=seconds)


class BookLockServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.store = PipelineStore(self.base / "pipeline.db")
        self.clock = FakeClock()
        self.service = BookLockService(self.store, default_ttl_seconds=120, clock=self.clock)
        self.books = []
        for index in range(3):
            directory = self.base / f"book-{index}"
            directory.mkdir()
            self.books.append(self.store.create_book(title=f"锁测试{index}", directory=directory))
        self.book = self.books[0]["id"]
        self.other = self.books[1]["id"]
        self.third = self.books[2]["id"]

    def tearDown(self):
        self.tmp.cleanup()

    def event_kinds(self, book_id: str) -> list[str]:
        return [event["kind"] for event in self.store.list_events(book_id=book_id)]

    def test_acquire_and_release(self):
        lock = self.service.acquire(self.book, "run-1", "write")
        self.assertEqual(
            set(lock),
            {
                "id",
                "book_id",
                "owner_id",
                "kind",
                "acquired_at",
                "heartbeat_at",
                "expires_at",
                "released_at",
                "release_reason",
            },
        )
        self.assertEqual(lock["book_id"], self.book)
        self.assertEqual(lock["owner_id"], "run-1")
        self.assertEqual(lock["kind"], "write")
        self.assertEqual(lock["acquired_at"], "2026-01-01T00:00:00+08:00")
        self.assertEqual(lock["heartbeat_at"], lock["acquired_at"])
        self.assertEqual(lock["expires_at"], "2026-01-01T00:02:00+08:00")
        self.assertIsNone(lock["released_at"])
        self.assertIsNone(lock["release_reason"])
        self.assertEqual(self.service.get_active(self.book)["id"], lock["id"])
        self.assertFalse(self.service.is_available(self.book))

        released = self.service.release(lock["id"], owner_id="run-1")
        self.assertEqual(released["released_at"], "2026-01-01T00:00:00+08:00")
        self.assertEqual(released["release_reason"], "released")
        self.assertIsNone(self.service.get_active(self.book))
        self.assertTrue(self.service.is_available(self.book))
        kinds = self.event_kinds(self.book)
        self.assertIn("book_lock.acquired", kinds)
        self.assertIn("book_lock.released", kinds)

    def test_same_book_conflict_reports_kind_and_owner(self):
        self.service.acquire(self.book, "run-1", "write")
        with self.assertRaises(ConflictError) as caught:
            self.service.acquire(self.book, "run-2", "global_review")
        message = str(caught.exception)
        self.assertIn("write", message)
        self.assertIn("run-1", message)
        self.assertEqual(self.service.get_active(self.book)["owner_id"], "run-1")

    def test_different_books_can_be_locked_in_parallel(self):
        first = self.service.acquire(self.book, "run-1", "write")
        second = self.service.acquire(self.other, "run-2", "global_review")
        third = self.service.acquire(self.third, "run-3", "supervisor")
        self.assertEqual(self.service.get_active(self.book)["id"], first["id"])
        self.assertEqual(self.service.get_active(self.other)["id"], second["id"])
        self.assertEqual(self.service.get_active(self.third)["id"], third["id"])

    def test_expired_lock_is_recovered_on_get_active_and_acquire(self):
        first = self.service.acquire(self.book, "run-1", "write", ttl_seconds=60)
        self.clock.advance(61)
        self.assertIsNone(self.service.get_active(self.book))
        recovered = self.service.get(first["id"])
        self.assertEqual(recovered["release_reason"], "lease_expired")
        self.assertEqual(recovered["released_at"], self.clock())
        self.assertIn("book_lock.expired", self.event_kinds(self.book))

        second = self.service.acquire(self.book, "run-2", "write", ttl_seconds=60)
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual(self.service.get_active(self.book)["id"], second["id"])
        self.clock.advance(61)
        third = self.service.acquire(self.book, "run-3", "write")
        self.assertEqual(self.service.get(second["id"])["release_reason"], "lease_expired")
        self.assertEqual(self.service.get_active(self.book)["id"], third["id"])

    def test_heartbeat_extends_expiry_only_for_owner(self):
        lock = self.service.acquire(self.book, "run-1", "write", ttl_seconds=60)
        original_expires = lock["expires_at"]
        self.clock.advance(30)
        updated = self.service.heartbeat(lock["id"], "run-1", ttl_seconds=60)
        self.assertEqual(updated["heartbeat_at"], self.clock())
        self.assertEqual(updated["acquired_at"], lock["acquired_at"])
        self.assertGreater(updated["expires_at"], original_expires)
        self.clock.advance(40)  # 距获取 70 秒，已超过原 60 秒租约
        self.assertEqual(self.service.get_active(self.book)["id"], lock["id"])
        with self.assertRaises(AuthorizationError):
            self.service.heartbeat(lock["id"], "run-2")
        self.service.release(lock["id"], owner_id="run-1")
        with self.assertRaises(ConflictError):
            self.service.heartbeat(lock["id"], "run-1")

    def test_wrong_owner_release_is_rejected(self):
        lock = self.service.acquire(self.book, "run-1", "write")
        with self.assertRaises(AuthorizationError):
            self.service.release(lock["id"], owner_id="run-2")
        self.assertEqual(self.service.get_active(self.book)["id"], lock["id"])
        self.assertIsNone(self.service.get(lock["id"])["released_at"])

    def test_release_is_idempotent_and_admin_can_reclaim(self):
        lock = self.service.acquire(self.book, "run-1", "write")
        first = self.service.release(lock["id"], owner_id="run-1")
        second = self.service.release(lock["id"], owner_id="run-1")
        self.assertEqual(first["released_at"], second["released_at"])
        self.assertEqual(first["release_reason"], second["release_reason"])
        released_events = [
            event
            for event in self.store.list_events(book_id=self.book)
            if event["kind"] == "book_lock.released"
        ]
        self.assertEqual(len(released_events), 1)

        admin_lock = self.service.acquire(self.book, "run-2", "write")
        reclaimed = self.service.release(admin_lock["id"], reason="admin_reclaim")
        self.assertEqual(reclaimed["release_reason"], "admin_reclaim")
        self.assertIsNone(self.service.get_active(self.book))

    def test_release_owner_releases_all_active_locks_for_owner(self):
        first = self.service.acquire(self.book, "run-1", "write")
        second = self.service.acquire(self.other, "run-1", "global_review")
        other_owner = self.service.acquire(self.third, "run-2", "write")
        count = self.service.release_owner("run-1", reason="cancelled")
        self.assertEqual(count, 2)
        self.assertEqual(self.service.get(first["id"])["release_reason"], "cancelled")
        self.assertEqual(self.service.get(second["id"])["release_reason"], "cancelled")
        self.assertIsNone(self.service.get_active(self.book))
        self.assertIsNone(self.service.get_active(self.other))
        self.assertEqual(self.service.get_active(self.third)["id"], other_owner["id"])
        self.assertEqual(self.service.release_owner("run-1"), 0)

    def test_list_for_book_is_newest_first_and_limited(self):
        first = self.service.acquire(self.book, "run-1", "write")
        self.clock.advance(1)
        self.service.release(first["id"], owner_id="run-1")
        self.clock.advance(1)
        second = self.service.acquire(self.book, "run-2", "write")
        self.clock.advance(1)
        self.service.release(second["id"], owner_id="run-2")
        self.clock.advance(1)
        third = self.service.acquire(self.book, "run-3", "write")
        listed = self.service.list_for_book(self.book)
        self.assertEqual([item["id"] for item in listed], [third["id"], second["id"], first["id"]])
        self.assertEqual(
            [item["id"] for item in self.service.list_for_book(self.book, limit=2)],
            [third["id"], second["id"]],
        )
        with self.assertRaises(ValidationError):
            self.service.list_for_book(self.book, limit=0)

    def test_recover_expired_can_scope_to_one_book(self):
        first = self.service.acquire(self.book, "run-1", "write", ttl_seconds=10)
        second = self.service.acquire(self.other, "run-2", "write", ttl_seconds=100)
        self.clock.advance(11)
        self.assertEqual(self.service.recover_expired(self.book), 1)
        self.assertEqual(self.service.get(first["id"])["release_reason"], "lease_expired")
        self.assertIsNone(self.service.get(second["id"])["released_at"])
        self.clock.advance(100)
        self.assertEqual(self.service.recover_expired(), 1)
        self.assertEqual(self.service.get(second["id"])["release_reason"], "lease_expired")

    def test_validation_rejects_bad_kind_owner_ttl_and_missing_rows(self):
        with self.assertRaises(ValidationError):
            self.service.acquire(self.book, "run-1", "unknown")
        with self.assertRaises(ValidationError):
            self.service.acquire(self.book, "  ", "write")
        with self.assertRaises(ValidationError):
            self.service.acquire(self.book, "run-1", "write", ttl_seconds=0)
        with self.assertRaises(NotFoundError):
            self.service.acquire("book-missing", "run-1", "write")
        with self.assertRaises(NotFoundError):
            self.service.release("lock-missing")


if __name__ == "__main__":
    unittest.main()
