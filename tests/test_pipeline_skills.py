from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipeline import skills_pin as pin


class PinnedSnapshotTests(unittest.TestCase):
    def test_project_snapshot_is_self_contained_and_labelled_as_personal_fork(self):
        snap = pin.load_project_snapshot()
        self.assertEqual(snap.snapshot_id, pin.SNAPSHOT_ID)
        self.assertEqual(snap.root, pin.VENDOR_DIR.resolve())
        self.assertFalse(snap.skills_root.is_symlink())
        self.assertEqual(snap.manifest["file_count"], 359)
        self.assertTrue(snap.manifest["personal_fork"])
        self.assertIn("非上游原版", snap.label())
        self.assertIn("含自定义改动", snap.label())
        self.assertIn("8b187a7", snap.label())
        self.assertTrue(snap.skill_file("story-long-write", "SKILL.md").is_file())
        self.assertTrue(snap.skill_file("story-publish", "SKILL.md").is_file())

    def test_snapshot_loader_ignores_external_skill_environment(self):
        with mock.patch.dict(os.environ, {"OH_STORY_SKILLS_DIR": r"Z:\does-not-exist"}):
            snap = pin.load_project_snapshot()
        self.assertEqual(snap.root, pin.VENDOR_DIR.resolve())
        self.assertTrue(snap.skills_root.is_dir())

    def test_child_environment_disables_bytecode_writes_in_snapshot(self):
        snap = pin.load_project_snapshot()
        env = snap.child_environment({"PATH": "x"})
        self.assertEqual(env["PYTHONDONTWRITEBYTECODE"], "1")
        self.assertEqual(env["PATH"], "x")

    def test_changed_file_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "snapshot"
            shutil.copytree(pin.VENDOR_DIR, copy)
            target = copy / "skills" / "story-long-write" / "SKILL.md"
            target.write_bytes(target.read_bytes() + b"\nchanged")
            with self.assertRaisesRegex(pin.SkillIntegrityError, "内容与清单不符"):
                pin.verify_snapshot(copy)

    def test_extra_cache_file_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "snapshot"
            shutil.copytree(pin.VENDOR_DIR, copy)
            cache = copy / "skills" / "story-long-write" / "__pycache__" / "x.pyc"
            cache.parent.mkdir()
            cache.write_bytes(b"cache")
            with self.assertRaisesRegex(pin.SkillIntegrityError, "文件集合不一致"):
                pin.verify_snapshot(copy)

    def test_missing_file_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "snapshot"
            shutil.copytree(pin.VENDOR_DIR, copy)
            (copy / "skills" / "story" / "VERSION").unlink()
            with self.assertRaisesRegex(pin.SkillIntegrityError, "文件集合不一致"):
                pin.verify_snapshot(copy)

    def test_manifest_replacement_is_rejected_before_content_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "snapshot"
            shutil.copytree(pin.VENDOR_DIR, copy)
            manifest = copy / pin.MANIFEST_NAME
            manifest.write_bytes(manifest.read_bytes() + b" ")
            with self.assertRaisesRegex(pin.SkillIntegrityError, "清单摘要"):
                pin.verify_snapshot(copy)


if __name__ == "__main__":
    unittest.main()
