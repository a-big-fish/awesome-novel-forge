from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipeline.book_locks import BookLockService
from pipeline.documents import DocumentService
from pipeline.errors import ConflictError, NotFoundError, ValidationError
from pipeline.store import PipelineStore


class DocumentServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.book_dir = self.base / "book"
        (self.book_dir / "设定").mkdir(parents=True)
        (self.book_dir / "大纲").mkdir()
        (self.book_dir / "正文").mkdir()
        self.store = PipelineStore(self.base / "pipeline.db")
        self.book = self.store.create_book(title="文档测试", directory=self.book_dir)
        self.book_id = self.book["id"]
        self.service = DocumentService(self.store)
        self.character = self.book_dir / "设定" / "人物卡.md"
        self.character.write_text("# 人物卡：张三\n\n姓名：张三\n别名：小张\n年龄：二十\n", encoding="utf-8")
        self.outline = self.book_dir / "大纲" / "细纲_第001章.md"
        self.outline.write_text("# 第1章 细纲\n\n第1章：张三登场。\n", encoding="utf-8")
        self.body = self.book_dir / "正文" / "第001章.md"
        self.body.write_text("第1章 张三来到小镇。\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def version_count(self) -> int:
        with self.store.transaction() as db:
            return int(db.execute("SELECT COUNT(*) FROM document_versions").fetchone()[0])

    def test_initial_versions_are_lazy_and_listed(self):
        self.assertEqual(self.version_count(), 0)
        documents = self.service.list_documents(self.book_id)
        self.assertEqual([item["path"] for item in documents], ["大纲/细纲_第001章.md", "设定/人物卡.md"])
        self.assertEqual([item["version"] for item in documents], [1, 1])
        self.assertEqual(self.version_count(), 2)
        history = self.service.history(self.book_id, "设定/人物卡.md")
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["source"], "initial")
        self.assertEqual(history[0]["version"], 1)
        document = self.service.get_document(self.book_id, "设定/人物卡.md")
        self.assertEqual(document["version"], 1)
        self.assertIn("张三", document["content"])
        self.assertEqual(
            document["sha256"],
            hashlib.sha256(self.character.read_text(encoding="utf-8").encode("utf-8")).hexdigest(),
        )
        self.assertFalse(document["dirty"])

    def test_save_creates_version_and_diff(self):
        new_content = "# 人物卡：张三\n\n姓名：张三\n年龄：二十一\n新增：备注\n"
        saved = self.service.save(self.book_id, "设定/人物卡.md", new_content, request_id="save-1", note="改年龄")
        self.assertEqual(saved["version"], 2)
        self.assertEqual(saved["source"], "manual")
        self.assertEqual(saved["note"], "改年龄")
        self.assertEqual(self.character.read_text(encoding="utf-8"), new_content)
        rows = self.service.diff(self.book_id, "设定/人物卡.md", 1, 2)
        kinds = {row["kind"] for row in rows}
        self.assertEqual(kinds, {"same", "changed"})
        self.assertTrue(any(row["kind"] == "changed" and row["left"] == "年龄：二十" for row in rows))
        same = self.service.diff(self.book_id, "设定/人物卡.md", 2, 2)
        self.assertTrue(all(row["kind"] == "same" for row in same))
        extra = self.book_dir / "设定" / "测试.md"
        extra.write_text("a\nb\nc\n", encoding="utf-8")
        self.service.save(self.book_id, "设定/测试.md", "a\nc\n", request_id="diff-remove")
        removed = self.service.diff(self.book_id, "设定/测试.md", 1, 2)
        self.assertTrue(any(row["kind"] == "removed" and row["left"] == "b" for row in removed))
        self.service.save(self.book_id, "设定/测试.md", "a\nc\nd\n", request_id="diff-add")
        added = self.service.diff(self.book_id, "设定/测试.md", 2, 3)
        self.assertTrue(any(row["kind"] == "added" and row["right"] == "d" for row in added))

    def test_expected_sha256_mismatch_conflicts(self):
        document = self.service.get_document(self.book_id, "设定/人物卡.md")
        self.character.write_text("外部修改\n", encoding="utf-8")
        with self.assertRaises(ConflictError):
            self.service.save(
                self.book_id,
                "设定/人物卡.md",
                "新内容\n",
                request_id="conflict-1",
                expected_sha256=document["sha256"],
            )
        self.assertEqual(self.character.read_text(encoding="utf-8"), "外部修改\n")
        current = hashlib.sha256(self.character.read_text(encoding="utf-8").encode("utf-8")).hexdigest()
        saved = self.service.save(
            self.book_id,
            "设定/人物卡.md",
            "新内容\n",
            request_id="conflict-2",
            expected_sha256=current,
        )
        self.assertEqual(saved["version"], 2)
        with self.assertRaises(ConflictError):
            self.service.save(
                self.book_id,
                "设定/新文件.md",
                "内容\n",
                request_id="conflict-3",
                expected_sha256="0" * 64,
            )
        self.assertFalse((self.book_dir / "设定" / "新文件.md").exists())

    def test_rejects_unsafe_paths_and_non_markdown(self):
        bad_paths = [
            "../escape.md",
            "设定/../../escape.md",
            "/etc/passwd.md",
            "C:/Windows/x.md",
            "设定/人物卡.txt",
            "正文/第001章.md",
            "设定/人物卡.md/",
            "设定//人物卡.md",
            "设定/./人物卡.md",
            "设定/人物卡.md\x00",
            "设定/.md",
            "设定",
        ]
        for index, bad in enumerate(bad_paths):
            with self.subTest(path=bad):
                with self.assertRaises(ValidationError):
                    self.service.save(self.book_id, bad, "x", request_id=f"bad-{index}")
                with self.assertRaises(ValidationError):
                    self.service.get_document(self.book_id, bad)
        self.assertFalse((self.base / "escape.md").exists())

    def test_rejects_symlink_escape(self):
        outside = self.base / "outside.md"
        outside.write_text("outside", encoding="utf-8")
        link = self.book_dir / "设定" / "link.md"
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("当前环境不支持创建符号链接")
        with self.assertRaises(ValidationError):
            self.service.save(self.book_id, "设定/link.md", "x", request_id="symlink-save")
        with self.assertRaises(ValidationError):
            self.service.get_document(self.book_id, "设定/link.md")
        self.assertEqual(outside.read_text(encoding="utf-8"), "outside")

    def test_history_lists_versions_newest_first(self):
        self.service.save(self.book_id, "设定/人物卡.md", "v2\n", request_id="history-1")
        self.service.save(self.book_id, "设定/人物卡.md", "v3\n", request_id="history-2")
        history = self.service.history(self.book_id, "设定/人物卡.md")
        self.assertEqual([item["version"] for item in history], [3, 2, 1])
        self.assertEqual([item["source"] for item in history], ["manual", "manual", "initial"])
        self.assertNotIn("content", history[0])

    def test_restore_creates_new_version_and_keeps_old(self):
        self.service.save(self.book_id, "设定/人物卡.md", "v2\n", request_id="restore-save")
        history = self.service.history(self.book_id, "设定/人物卡.md")
        initial_id = history[-1]["id"]
        restored = self.service.restore(
            self.book_id, "设定/人物卡.md", initial_id, request_id="restore-1", note="回到初始"
        )
        self.assertEqual(restored["version"], 3)
        self.assertEqual(restored["source"], "restore")
        self.assertEqual(restored["restored_from_id"], initial_id)
        self.assertEqual(self.character.read_text(encoding="utf-8"), restored["content"])
        self.assertEqual(len(self.service.history(self.book_id, "设定/人物卡.md")), 3)

    def test_impact_reports_old_name_references(self):
        old = self.character.read_text(encoding="utf-8")
        new = old.replace("张三", "李四").replace("小张", "小李")
        result = self.service.impact(self.book_id, "设定/人物卡.md", old, new)
        paths = {item["path"] for item in result["affected"]}
        self.assertIn("大纲/细纲_第001章.md", paths)
        self.assertIn("正文/第001章.md", paths)
        self.assertNotIn("设定/人物卡.md", paths)
        self.assertTrue(any("张三" in item["reason"] for item in result["affected"]))
        self.assertTrue(any(item["kind"] == "name" for item in result["conflicts"]))
        self.assertIn("不自动改稿", result["note"])
        unchanged = self.service.impact(self.book_id, "设定/人物卡.md", old, old)
        self.assertEqual(unchanged["affected"], [])

    def test_impact_reports_old_chapter_references(self):
        old = self.outline.read_text(encoding="utf-8")
        new = old.replace("第1章", "第2章")
        result = self.service.impact(self.book_id, "大纲/细纲_第001章.md", old, new)
        paths = {item["path"] for item in result["affected"]}
        self.assertIn("正文/第001章.md", paths)
        self.assertTrue(any("第1章" in item["reason"] for item in result["affected"]))
        self.assertTrue(any(item["kind"] == "chapter" for item in result["conflicts"]))

    def test_bundle_digest_changes_with_content_and_version(self):
        first = self.service.bundle_digest(self.book_id)
        self.assertEqual(first, self.service.bundle_digest(self.book_id))
        self.assertTrue(self.service.check_bundle(self.book_id, first))
        self.service.save(self.book_id, "设定/人物卡.md", "新内容\n", request_id="bundle-1")
        second = self.service.bundle_digest(self.book_id)
        self.assertNotEqual(first, second)
        self.assertFalse(self.service.check_bundle(self.book_id, first))
        self.assertTrue(self.service.check_bundle(self.book_id, second))
        bundle = self.service.current_bundle(self.book_id)
        self.assertEqual(bundle["digest"], second)
        self.assertEqual([item["path"] for item in bundle["documents"]], ["大纲/细纲_第001章.md", "设定/人物卡.md"])
        self.character.write_text("外部再次修改\n", encoding="utf-8")
        third = self.service.bundle_digest(self.book_id)
        self.assertNotEqual(second, third)
        self.assertFalse(self.service.check_bundle(self.book_id, second))

    def test_capture_changes_creates_run_versions_for_changed_and_new_files(self):
        self.assertEqual(self.service.ensure_initial(self.book_id), 2)
        self.assertEqual(self.service.capture_changes(self.book_id, "run-1"), [])
        self.character.write_text("# 人物卡：张三\n\n姓名：张三\n别名：小张\n年龄：二十二\n", encoding="utf-8")
        new_file = self.book_dir / "大纲" / "细纲_第002章.md"
        new_file.write_text("# 第2章 细纲\n\n第2章：新章。\n", encoding="utf-8")
        created = self.service.capture_changes(self.book_id, "run-1")
        self.assertEqual({item["path"] for item in created}, {"设定/人物卡.md", "大纲/细纲_第002章.md"})
        self.assertTrue(all(item["source"] == "run" for item in created))
        history = self.service.history(self.book_id, "设定/人物卡.md")
        self.assertEqual(history[0]["source"], "run")
        self.assertEqual(history[0]["source_run_id"], "run-1")
        new_history = self.service.history(self.book_id, "大纲/细纲_第002章.md")
        self.assertEqual(new_history[0]["version"], 1)
        self.assertEqual(new_history[0]["source"], "run")
        self.assertEqual(self.service.capture_changes(self.book_id, "run-1"), [])
        with self.assertRaises(ValidationError):
            self.service.capture_changes(self.book_id, "  ")

    def test_save_and_restore_replay_are_idempotent(self):
        first = self.service.save(self.book_id, "设定/人物卡.md", "v2\n", request_id="same-request")
        second = self.service.save(self.book_id, "设定/人物卡.md", "v2\n", request_id="same-request")
        self.assertEqual(first, second)
        self.assertEqual(len(self.service.history(self.book_id, "设定/人物卡.md")), 2)
        with self.assertRaises(ConflictError):
            self.service.save(self.book_id, "设定/人物卡.md", "different\n", request_id="same-request")
        initial_id = self.service.history(self.book_id, "设定/人物卡.md")[-1]["id"]
        restored = self.service.restore(self.book_id, "设定/人物卡.md", initial_id, request_id="restore-request")
        again = self.service.restore(self.book_id, "设定/人物卡.md", initial_id, request_id="restore-request")
        self.assertEqual(restored, again)
        self.assertEqual(len(self.service.history(self.book_id, "设定/人物卡.md")), 3)
        with self.assertRaises(ConflictError):
            self.service.restore(
                self.book_id, "设定/人物卡.md", initial_id, request_id="restore-request", note="不同备注"
            )

    def test_missing_document_and_version_raise_not_found(self):
        with self.assertRaises(NotFoundError):
            self.service.get_document(self.book_id, "设定/不存在.md")
        with self.assertRaises(NotFoundError):
            self.service.history(self.book_id, "设定/不存在.md")
        self.service.ensure_initial(self.book_id)
        with self.assertRaises(NotFoundError):
            self.service.diff(self.book_id, "设定/人物卡.md", 1, 99)
        with self.assertRaises(NotFoundError):
            self.service.restore(self.book_id, "设定/人物卡.md", "doc-missing", request_id="missing-restore")
        with self.assertRaises(NotFoundError):
            self.service.save("book-missing", "设定/人物卡.md", "x", request_id="missing-book")

    def test_rejects_oversized_content(self):
        service = DocumentService(self.store, max_bytes=10)
        with self.assertRaises(ValidationError):
            service.save(self.book_id, "设定/人物卡.md", "x" * 11, request_id="too-big")
        with self.assertRaises(ValidationError):
            service.get_document(self.book_id, "设定/人物卡.md")
        with self.assertRaises(ValidationError):
            DocumentService(self.store, max_bytes=0)

    def test_oversized_file_is_rejected_before_reading(self):
        big = self.book_dir / "设定" / "大文件.md"
        big.write_text("x" * 64, encoding="utf-8")
        service = DocumentService(self.store, max_bytes=16)
        with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("不应读取超大文件")):
            with self.assertRaises(ValidationError):
                service.get_document(self.book_id, "设定/大文件.md")

    def test_junction_escape_is_ignored(self):
        if os.name != "nt":
            self.skipTest("NTFS junction 仅在 Windows 可用")
        outside = self.base / "outside"
        outside.mkdir()
        secret = outside / "secret.md"
        secret.write_text("# 秘密\n\n姓名：张三\n年龄：二十\n", encoding="utf-8")
        link = self.book_dir / "设定" / "外部"
        created = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if created.returncode != 0 or not link.exists():
            self.skipTest("当前环境无法创建 junction")
        try:
            documents = self.service.list_documents(self.book_id)
            self.assertNotIn("设定/外部/secret.md", [item["path"] for item in documents])
            self.assertEqual(self.version_count(), 2)
            secret.write_text("# 秘密\n\n姓名：张三\n年龄：二十一\n", encoding="utf-8")
            captured = self.service.capture_changes(self.book_id, "run-junction")
            self.assertNotIn("设定/外部/secret.md", [item["path"] for item in captured])
            old = self.character.read_text(encoding="utf-8")
            new = old.replace("张三", "李四").replace("小张", "小李")
            impact = self.service.impact(self.book_id, "设定/人物卡.md", old, new)
            self.assertNotIn("设定/外部/secret.md", {item["path"] for item in impact["affected"]})
            with self.assertRaises(ValidationError):
                self.service.get_document(self.book_id, "设定/外部/secret.md")
            with self.assertRaises(ValidationError):
                self.service.save(self.book_id, "设定/外部/secret.md", "x", request_id="junction-save")
        finally:
            try:
                link.rmdir()
            except OSError:
                pass

    def test_save_and_restore_respect_book_locks(self):
        locks = BookLockService(self.store)
        self.service.ensure_initial(self.book_id)
        for kind in ("write", "global_review"):
            with self.subTest(kind=kind):
                lock = locks.acquire(self.book_id, f"owner-{kind}", kind)
                try:
                    with self.assertRaises(ConflictError):
                        self.service.save(self.book_id, "设定/人物卡.md", "v2\n", request_id=f"lock-save-{kind}")
                    with self.assertRaises(ConflictError):
                        self.service.restore(
                            self.book_id, "设定/人物卡.md", "doc-missing", request_id=f"lock-restore-{kind}"
                        )
                    self.character.write_text(f"锁期间改动-{kind}\n", encoding="utf-8")
                    captured = self.service.capture_changes(self.book_id, f"run-{kind}")
                    self.assertEqual([item["path"] for item in captured], ["设定/人物卡.md"])
                finally:
                    locks.release(lock["id"], owner_id=f"owner-{kind}")
        saved = self.service.save(self.book_id, "设定/人物卡.md", "v2\n", request_id="lock-save-after")
        self.assertEqual(saved["source"], "manual")

    def test_save_identical_content_returns_current_version(self):
        self.service.ensure_initial(self.book_id)
        before_digest = self.service.bundle_digest(self.book_id)
        before_count = self.version_count()
        content = self.character.read_text(encoding="utf-8")
        saved = self.service.save(self.book_id, "设定/人物卡.md", content, request_id="noop-save")
        self.assertEqual(saved["version"], 1)
        self.assertEqual(saved["content"], content)
        self.assertEqual(self.version_count(), before_count)
        self.assertEqual(self.service.bundle_digest(self.book_id), before_digest)

    def test_save_after_external_edit_still_creates_version(self):
        self.service.ensure_initial(self.book_id)
        self.character.write_text("外部修改\n", encoding="utf-8")
        saved = self.service.save(self.book_id, "设定/人物卡.md", "外部修改\n", request_id="dirty-save")
        self.assertEqual(saved["version"], 2)
        self.assertEqual(saved["content"], "外部修改\n")

    def test_command_result_stores_metadata_only_and_replay_rehydrates(self):
        marker = "唯一正文标记-" + "x" * 200
        content = marker + "\n"
        saved = self.service.save(self.book_id, "设定/人物卡.md", content, request_id="meta-save")
        with self.store.transaction() as db:
            row = db.execute("SELECT result_json FROM commands WHERE request_id=?", ("meta-save",)).fetchone()
        stored = json.loads(row["result_json"])
        self.assertNotIn("content", stored)
        self.assertNotIn(marker, row["result_json"])
        self.assertEqual(stored["version_id"], saved["version_id"])
        replay = self.service.save(self.book_id, "设定/人物卡.md", content, request_id="meta-save")
        self.assertEqual(replay, saved)
        self.assertEqual(replay["content"], content)
        initial_id = self.service.history(self.book_id, "设定/人物卡.md")[-1]["id"]
        restored = self.service.restore(self.book_id, "设定/人物卡.md", initial_id, request_id="meta-restore")
        with self.store.transaction() as db:
            row = db.execute("SELECT result_json FROM commands WHERE request_id=?", ("meta-restore",)).fetchone()
        self.assertNotIn("content", json.loads(row["result_json"]))
        again = self.service.restore(self.book_id, "设定/人物卡.md", initial_id, request_id="meta-restore")
        self.assertEqual(again, restored)


if __name__ == "__main__":
    unittest.main()
