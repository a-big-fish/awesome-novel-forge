from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pipeline.errors import ValidationError
from pipeline.workspaces import create_workspace, pick_local_directory, validate_folder_name


class WorkspaceTests(unittest.TestCase):
    def test_creates_custom_child_work_directory_before_cli_and_reuses_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            first = create_workspace(str(parent), "我的新书·卷一")
            target = parent / "我的新书·卷一"
            self.assertEqual(Path(first["directory"]), target.resolve())
            self.assertTrue(first["created"])
            self.assertTrue(target.is_dir())
            second = create_workspace(str(parent), "我的新书·卷一")
            self.assertFalse(second["created"])
            self.assertEqual(first["directory"], second["directory"])

    def test_nonempty_existing_folder_is_never_adopted_or_cleared(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            target = parent / "已有书稿"
            target.mkdir()
            sentinel = target / "正文.md"
            sentinel.write_text("不能覆盖或混入", encoding="utf-8")
            with self.assertRaisesRegex(ValidationError, "非空"):
                create_workspace(str(parent), target.name)
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "不能覆盖或混入")
            self.assertEqual(sorted(target.iterdir()), [sentinel])

    def test_path_separators_traversal_reserved_and_bad_parent_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            for bad in ("..", ".", "folder/child", r"folder\child", "C:bad", "a:b", "CON", "NUL.txt", "尾点."):
                with self.subTest(bad=bad):
                    with self.assertRaises(ValidationError):
                        create_workspace(str(parent), bad)
            with self.assertRaisesRegex(ValidationError, "绝对路径"):
                create_workspace("relative", "book")
            with self.assertRaisesRegex(ValidationError, "必须已存在"):
                create_workspace(str(parent / "missing-parent"), "book")
            self.assertEqual(list(parent.iterdir()), [])

    def test_existing_file_with_same_name_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            (parent / "同名文件").write_text("x", encoding="utf-8")
            with self.assertRaisesRegex(ValidationError, "不是文件夹"):
                create_workspace(str(parent), "同名文件")

    def test_name_must_be_nonempty_and_bounded(self):
        self.assertEqual(validate_folder_name("  书名  "), "书名")
        with self.assertRaises(ValidationError):
            validate_folder_name("")
        with self.assertRaises(ValidationError):
            validate_folder_name("x" * 81)

    def test_native_directory_picker_result_is_validated_and_cancel_is_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("pipeline.workspaces.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=tmp + "\n")):
                picked = pick_local_directory()
            self.assertFalse(picked["cancelled"])
            self.assertEqual(picked["directory"], str(Path(tmp).resolve()))
            with patch("pipeline.workspaces.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="")):
                self.assertTrue(pick_local_directory()["cancelled"])
            with patch("pipeline.workspaces.subprocess.run", return_value=SimpleNamespace(returncode=1, stdout="")):
                with self.assertRaisesRegex(ValidationError, "未正常打开"):
                    pick_local_directory()


if __name__ == "__main__":
    unittest.main()
