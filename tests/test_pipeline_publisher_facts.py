from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pipeline.gates import PublisherFactsReader, TrackingFactsChecker
from pipeline.skills_pin import load_project_snapshot

ROOT = Path(__file__).resolve().parents[1]
PUBLISHER = ROOT.parent / "fanqie-auto-publish"
PYTHON = PUBLISHER / ".venv" / "Scripts" / "python.exe"
HELPER = ROOT / "scripts" / "publisher_parser_facts.py"


@unittest.skipUnless(PYTHON.is_file(), "需要相邻发布器的已有虚拟环境")
class PublisherFactsBridgeTests(unittest.TestCase):
    def test_real_publisher_parser_is_used_for_chapter_fact(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = Path(tmp) / "book"
            (book / "正文").mkdir(parents=True)
            (book / "正文" / "第001章_开始.md").write_text("# 第1章 开始\n\n" + "第一段正文内容。" * 30, encoding="utf-8")
            facts = PublisherFactsReader(PYTHON, PUBLISHER, HELPER).read(book)
        self.assertTrue(facts["ok"])
        self.assertEqual(len(facts["chapters"]), 1)
        chapter = facts["chapters"][0]
        self.assertEqual(chapter["number"], 1)
        self.assertEqual(chapter["title"], "开始")
        self.assertEqual(len(chapter["digest"]), 64)
        self.assertGreater(chapter["paragraph_count"], 0)

    def test_uninitialized_tracking_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = Path(tmp) / "book"
            (book / "正文").mkdir(parents=True)
            (book / "正文" / "第001章_开始.md").write_text("# 第1章 开始\n\n正文内容。", encoding="utf-8")
            checker = TrackingFactsChecker("node", load_project_snapshot())
            with self.assertRaisesRegex(ValueError, "追踪检查阻断"):
                checker.check(book)


if __name__ == "__main__":
    unittest.main()
