from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pipeline.store import PipelineStore
from pipeline.workspace_integrity import WorkspaceIntegrity


class WorkspaceIntegrityTests(unittest.TestCase):
    def test_hash_detection_keep_restore_and_deleted_directory_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); book_dir = root / "book"; (book_dir / "正文").mkdir(parents=True)
            (book_dir / "正文" / "第001章.md").write_text("原始正文", encoding="utf-8")
            store = PipelineStore(root / "db.sqlite3")
            book = store.create_book(title="文件测试", directory=book_dir)
            integrity = WorkspaceIntegrity(store, snapshot_root=root / "snapshots")
            self.assertEqual(integrity.check(book["id"])["status"], "initialized")
            self.assertEqual(integrity.check(book["id"])["status"], "clean")
            (book_dir / "正文" / "第001章.md").write_text("手动修改", encoding="utf-8")
            (book_dir / "新增.md").write_text("new", encoding="utf-8")
            changed = integrity.check(book["id"])
            self.assertEqual(changed["status"], "changed")
            self.assertIn("正文/第001章.md", changed["modified"])
            self.assertIn("新增.md", changed["added"])
            restored = integrity.restore(book["id"], request_id="restore-1")
            self.assertEqual(restored["status"], "clean")
            self.assertEqual((book_dir / "正文" / "第001章.md").read_text(encoding="utf-8"), "原始正文")
            self.assertFalse((book_dir / "新增.md").exists())
            # 保持现状：把当前内容变成新基线，不再提示旧差异。
            (book_dir / "正文" / "第001章.md").write_text("作者保留的新正文", encoding="utf-8")
            kept = integrity.keep(book["id"], request_id="keep-1")
            self.assertEqual(kept["status"], "clean")
            self.assertEqual(integrity.check(book["id"])["status"], "clean")
            # 整目录删除后可恢复到最后基线。
            import shutil; shutil.rmtree(book_dir)
            missing = integrity.check(book["id"])
            self.assertEqual(missing["status"], "missing")
            self.assertTrue(missing["can_restore"])
            self.assertEqual(store.get_book(book["id"])["status"], "directory_missing")
            recovered = integrity.restore(book["id"], request_id="restore-2")
            self.assertEqual(recovered["status"], "clean")
            self.assertEqual((book_dir / "正文" / "第001章.md").read_text(encoding="utf-8"), "作者保留的新正文")
            self.assertEqual(store.get_book(book["id"])["status"], "open")


if __name__ == "__main__":
    unittest.main()
