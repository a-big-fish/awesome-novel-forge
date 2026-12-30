from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipeline.book_admin import BookAdminService
from pipeline.book_locks import BookLockService
from pipeline.errors import ConflictError, ValidationError
from pipeline.store import PipelineStore, canonical_json, now


class BookAdminServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.book_dir = self.base / "book"
        self.book_dir.mkdir()
        self.store = PipelineStore(self.base / "pipeline.db")
        self.book = self.store.create_book(title="旧书名", directory=self.book_dir)
        self.book_dir = Path(self.book["directory"])
        self.service = BookAdminService(self.store)

    def tearDown(self):
        self.tmp.cleanup()

    def _insert_writing_run(self, status="queued", run_id="run-1", proposal_id="prop-1"):
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "INSERT INTO proposals(id,book_id,version,status,payload_json,digest,created_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (proposal_id, self.book["id"], 1, "confirmed", "{}", "digest", now()),
            )
            db.execute(
                "INSERT INTO writing_runs(id,book_id,proposal_id,mode,status,created_at)"
                " VALUES(?,?,?,?,?,?)",
                (run_id, self.book["id"], proposal_id, "drafting", status, now()),
            )

    def _insert_global_review(self, status="queued"):
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "INSERT INTO global_review_runs(id,book_id,status,created_at) VALUES(?,?,?,?)",
                ("review-1", self.book["id"], status, now()),
            )

    def _insert_supervisor(self, status="active"):
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "INSERT INTO supervisor_sessions(id,book_id,status,max_batches,max_chapters,"
                "created_at,updated_at,request_id) VALUES(?,?,?,?,?,?,?,?)",
                ("sup-1", self.book["id"], status, 1, 3, now(), now(), "sup-req-1"),
            )

    def _insert_publisher_operation(
        self, state="RUNNING", request_json="{}", result_json=None, prepared_job=None
    ):
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "INSERT INTO publisher_operations(id,book_id,operation,idempotency_key,"
                "request_json,state,result_json,prepared_job,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    "op-1",
                    self.book["id"],
                    "publish_batch",
                    "idem-1",
                    request_json,
                    state,
                    result_json,
                    prepared_job,
                    now(),
                    now(),
                ),
            )

    def _insert_release_profile(self, file_path):
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "INSERT INTO release_profiles(id,book_id,version,status,file_path,raw_sha256,"
                "fields_json,cover_prompt,created_at,request_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    "profile-1",
                    self.book["id"],
                    1,
                    "draft",
                    str(file_path),
                    "sha",
                    "{}",
                    "cover",
                    now(),
                    "profile-req-1",
                ),
            )

    def _renamed_events(self):
        return [
            event
            for event in self.store.list_events(book_id=self.book["id"])
            if event["kind"] == "book.renamed"
        ]

    def test_title_only_rename_updates_local_title_and_keeps_platform_title(self):
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "UPDATE books SET platform_title=? WHERE id=?",
                ("平台书名", self.book["id"]),
            )
        result = self.service.rename(self.book["id"], title="新书名", request_id="rename-title")
        self.assertEqual(result["book"]["title"], "新书名")
        self.assertEqual(result["book"]["platform_title"], "平台书名")
        self.assertEqual(result["book"]["directory"], str(self.book_dir))
        self.assertTrue(result["renamed"]["title"])
        self.assertFalse(result["renamed"]["folder"])
        self.assertEqual(result["renamed"]["old_title"], "旧书名")
        self.assertEqual(result["renamed"]["old_directory"], str(self.book_dir))
        self.assertEqual(result["renamed"]["new_directory"], str(self.book_dir))
        self.assertTrue(self.book_dir.is_dir())
        events = self._renamed_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["payload"]["old_title"], "旧书名")
        self.assertEqual(events[0]["payload"]["new_title"], "新书名")
        self.assertEqual(events[0]["payload"]["old_directory"], str(self.book_dir))
        self.assertEqual(events[0]["payload"]["new_directory"], str(self.book_dir))

    def test_title_only_rename_allowed_with_active_lock_and_platform_book(self):
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "UPDATE books SET platform_book_id=? WHERE id=?",
                ("platform-1", self.book["id"]),
            )
        BookLockService(self.store).acquire(self.book["id"], "owner", "write")
        result = self.service.rename(
            self.book["id"], title="新书名", request_id="rename-title-locked"
        )
        self.assertEqual(result["book"]["title"], "新书名")
        self.assertTrue(result["renamed"]["title"])
        self.assertFalse(result["renamed"]["folder"])

    def test_title_only_rename_allowed_with_active_writing_run(self):
        self._insert_writing_run(status="running")
        result = self.service.rename(
            self.book["id"], title="新书名", request_id="rename-title-running"
        )
        self.assertEqual(result["book"]["title"], "新书名")

    def test_folder_rename_moves_directory_and_updates_paths(self):
        old_dir = self.book_dir
        new_dir = old_dir.parent / "new-book"
        self._insert_release_profile(old_dir / "发布资料-番茄小说.md")
        request = {
            "book_dir": str(old_dir),
            "nested": {"file": str(old_dir / "正文" / "第1章.md")},
            "sibling": str(old_dir) + "-other",
        }
        result_json = canonical_json({"result": {"path": str(old_dir / "job.json")}})
        prepared_job = canonical_json({"job_path": str(old_dir / "prepared.json")})
        self._insert_publisher_operation(
            state="SUCCEEDED",
            request_json=canonical_json(request),
            result_json=result_json,
            prepared_job=prepared_job,
        )
        snapshot_dir = str(self.base / "snapshots" / "snap-1")
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "INSERT INTO workspace_snapshots(id,book_id,reason,manifest_json,snapshot_dir,created_at)"
                " VALUES(?,?,?,?,?,?)",
                ("snap-1", self.book["id"], "test", "{}", snapshot_dir, now()),
            )
        result = self.service.rename(
            self.book["id"], folder_name="new-book", request_id="rename-folder"
        )
        self.assertFalse(old_dir.exists())
        self.assertTrue(new_dir.is_dir())
        self.assertEqual(result["book"]["directory"], str(new_dir))
        self.assertTrue(result["renamed"]["folder"])
        self.assertFalse(result["renamed"]["title"])
        self.assertEqual(result["renamed"]["old_directory"], str(old_dir))
        self.assertEqual(result["renamed"]["new_directory"], str(new_dir))
        with self.store.transaction() as db:
            profile = db.execute(
                "SELECT file_path FROM release_profiles WHERE id='profile-1'"
            ).fetchone()
            operation = db.execute(
                "SELECT request_json,result_json,prepared_job FROM publisher_operations WHERE id='op-1'"
            ).fetchone()
            snapshot = db.execute(
                "SELECT snapshot_dir FROM workspace_snapshots WHERE id='snap-1'"
            ).fetchone()
        self.assertEqual(profile["file_path"], str(new_dir / "发布资料-番茄小说.md"))
        request_after = json.loads(operation["request_json"])
        self.assertEqual(request_after["book_dir"], str(new_dir))
        self.assertEqual(request_after["nested"]["file"], str(new_dir / "正文" / "第1章.md"))
        self.assertEqual(request_after["sibling"], str(old_dir) + "-other")
        result_after = json.loads(operation["result_json"])
        self.assertEqual(result_after["result"]["path"], str(new_dir / "job.json"))
        prepared_after = json.loads(operation["prepared_job"])
        self.assertEqual(prepared_after["job_path"], str(new_dir / "prepared.json"))
        self.assertEqual(snapshot["snapshot_dir"], snapshot_dir)
        events = self._renamed_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["payload"]["old_directory"], str(old_dir))
        self.assertEqual(events[0]["payload"]["new_directory"], str(new_dir))

    def test_folder_rename_rejects_platform_book(self):
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "UPDATE books SET platform_book_id=? WHERE id=?",
                ("platform-1", self.book["id"]),
            )
        with self.assertRaises(ConflictError):
            self.service.rename(
                self.book["id"], folder_name="new-book", request_id="rename-platform"
            )
        self.assertTrue(self.book_dir.is_dir())
        self.assertFalse((self.book_dir.parent / "new-book").exists())

    def test_folder_rename_rejects_active_writing_runs(self):
        for index, status in enumerate(
            ("queued", "running", "awaiting_gate", "awaiting_author", "awaiting_review")
        ):
            with self.subTest(status=status):
                self._insert_writing_run(
                    status=status, run_id=f"run-{index}", proposal_id=f"prop-{index}"
                )
                with self.assertRaises(ConflictError):
                    self.service.rename(
                        self.book["id"],
                        folder_name="new-book",
                        request_id=f"rename-run-{index}",
                    )
                with self.store.transaction(immediate=True) as db:
                    db.execute("DELETE FROM writing_runs WHERE id=?", (f"run-{index}",))
                    db.execute("DELETE FROM proposals WHERE id=?", (f"prop-{index}",))

    def test_folder_rename_rejects_active_lock(self):
        BookLockService(self.store).acquire(self.book["id"], "owner", "write")
        with self.assertRaises(ConflictError):
            self.service.rename(
                self.book["id"], folder_name="new-book", request_id="rename-lock"
            )

    def test_folder_rename_rejects_active_publisher_operation(self):
        self._insert_publisher_operation(state="RUNNING")
        with self.assertRaises(ConflictError):
            self.service.rename(
                self.book["id"], folder_name="new-book", request_id="rename-op"
            )

    def test_folder_rename_rejects_active_global_review_and_supervisor(self):
        self._insert_global_review(status="running")
        with self.assertRaises(ConflictError):
            self.service.rename(
                self.book["id"], folder_name="new-book", request_id="rename-review"
            )
        with self.store.transaction(immediate=True) as db:
            db.execute("DELETE FROM global_review_runs WHERE id='review-1'")
        self._insert_supervisor(status="active")
        with self.assertRaises(ConflictError):
            self.service.rename(
                self.book["id"], folder_name="new-book", request_id="rename-supervisor"
            )

    def test_folder_rename_rejects_target_exists(self):
        (self.book_dir.parent / "new-book").mkdir()
        with self.assertRaises(ConflictError):
            self.service.rename(
                self.book["id"], folder_name="new-book", request_id="rename-exists"
            )

    def test_folder_rename_rejects_invalid_folder_name(self):
        for index, bad in enumerate(("", "  ", "bad/name", "..", "CON", "x" * 81)):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    self.service.rename(
                        self.book["id"],
                        folder_name=bad,
                        request_id=f"rename-bad-{index}",
                    )

    def test_folder_rename_rejects_missing_directory(self):
        self.book_dir.rmdir()
        with self.assertRaises(ConflictError):
            self.service.rename(
                self.book["id"], folder_name="new-book", request_id="rename-missing"
            )
        self.book_dir.mkdir()
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "UPDATE books SET status='directory_missing' WHERE id=?",
                (self.book["id"],),
            )
        with self.assertRaises(ConflictError):
            self.service.rename(
                self.book["id"],
                folder_name="new-book",
                request_id="rename-missing-status",
            )

    def test_folder_rename_rejects_symlink_old_directory(self):
        link = self.book_dir.parent / "book-link"
        try:
            link.symlink_to(self.book_dir, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("当前环境不支持创建符号链接")
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "UPDATE books SET directory=? WHERE id=?",
                (str(link), self.book["id"]),
            )
        with self.assertRaises(ConflictError):
            self.service.rename(
                self.book["id"], folder_name="new-book", request_id="rename-symlink-old"
            )

    def test_folder_rename_rejects_symlink_target(self):
        target = self.book_dir.parent / "new-book"
        try:
            target.symlink_to(self.book_dir, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("当前环境不支持创建符号链接")
        with self.assertRaises(ConflictError):
            self.service.rename(
                self.book["id"], folder_name="new-book", request_id="rename-symlink-target"
            )

    def test_db_failure_after_move_restores_directory(self):
        with mock.patch.object(
            BookAdminService, "_update_paths", side_effect=RuntimeError("boom")
        ):
            with self.assertRaises(RuntimeError):
                self.service.rename(
                    self.book["id"], folder_name="new-book", request_id="rename-rollback"
                )
        self.assertTrue(self.book_dir.is_dir())
        self.assertFalse((self.book_dir.parent / "new-book").exists())
        self.assertEqual(self.store.get_book(self.book["id"])["directory"], str(self.book_dir))

    def test_idempotent_replay(self):
        first = self.service.rename(
            self.book["id"],
            title="新书名",
            folder_name="new-book",
            request_id="rename-idem",
        )
        second = self.service.rename(
            self.book["id"],
            title="新书名",
            folder_name="new-book",
            request_id="rename-idem",
        )
        self.assertEqual(first, second)
        self.assertTrue((self.book_dir.parent / "new-book").is_dir())
        self.assertEqual(len(self._renamed_events()), 1)
        with self.assertRaises(ConflictError):
            self.service.rename(
                self.book["id"],
                title="另一个书名",
                folder_name="new-book",
                request_id="rename-idem",
            )

    def test_empty_title_rejected(self):
        for index, bad in enumerate(("", "   ", "x" * 81)):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    self.service.rename(
                        self.book["id"], title=bad, request_id=f"rename-empty-{index}"
                    )

    def test_no_change_returns_current_book(self):
        result = self.service.rename(
            self.book["id"], title="旧书名", request_id="rename-noop-title"
        )
        self.assertFalse(result["renamed"]["title"])
        self.assertFalse(result["renamed"]["folder"])
        self.assertEqual(result["book"]["title"], "旧书名")
        result = self.service.rename(
            self.book["id"], folder_name="book", request_id="rename-noop-folder"
        )
        self.assertFalse(result["renamed"]["title"])
        self.assertFalse(result["renamed"]["folder"])
        result = self.service.rename(self.book["id"], request_id="rename-noop-none")
        self.assertFalse(result["renamed"]["title"])
        self.assertFalse(result["renamed"]["folder"])
        self.assertEqual(result["renamed"]["old_directory"], str(self.book_dir))
        self.assertEqual(result["renamed"]["new_directory"], str(self.book_dir))


if __name__ == "__main__":
    unittest.main()
