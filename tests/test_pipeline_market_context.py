from __future__ import annotations

import tempfile
import unittest
import os
from pathlib import Path

from unittest.mock import patch

from pipeline.market_context import ReportMarketContextProvider, market_report_library


class MarketContextProviderTests(unittest.TestCase):
    def test_reads_latest_long_report_conclusion_with_source_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = root / "番茄长篇市场风向报告_2026-11.md"
            old.write_text("# 旧报告\n\n## 扫榜结论：番茄\n旧结论", encoding="utf-8")
            older_but_lexically_later = root / "番茄长篇市场风向报告_oh-story_2026-12-21.md"
            older_but_lexically_later.write_text("# 更早的 oh-story 报告\n\n## 扫榜结论：番茄\n旧版本", encoding="utf-8")
            os.utime(older_but_lexically_later, (1_700_000_001, 1_700_000_001))
            new = root / "番茄长篇市场风向报告_2026-12.md"
            new.write_text("# 番茄长篇十二月报告\n\n## 扫榜结论：番茄\n本期只能陈述现状，不能宣称上涨。\n\n## 附录\n不应混入", encoding="utf-8")
            os.utime(new, (1_800_000_000, 1_800_000_000))
            ref = ReportMarketContextProvider(root).latest()
        self.assertEqual(ref["title"], "番茄长篇十二月报告")
        self.assertEqual(ref["report_period"], "2026-12")
        self.assertIn("本期只能陈述现状", ref["excerpt"])
        self.assertNotIn("不应混入", ref["excerpt"])
        self.assertEqual(len(ref["sha256"]), 64)
        self.assertEqual(ref["section"], "现状结论")
        self.assertIn("不得改写", ref["usage"])

    def test_truncates_huge_conclusion_and_missing_directory_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "番茄长篇市场风向报告_2026-12.md").write_text(
                "# 标题\n\n## 扫榜结论：番茄\n" + "结论内容。" * 3000, encoding="utf-8"
            )
            ref = ReportMarketContextProvider(root, max_chars=1000).latest()
            self.assertTrue(ref["excerpt_truncated"])
            self.assertLessEqual(len(ref["excerpt"]), 1100)
            self.assertIsNone(ReportMarketContextProvider(root / "missing").latest())

    def test_report_library_reads_only_matching_markdown_with_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "番茄小说热点风向报告_2026-10.md").write_text("# 市场风向十月\n正文", encoding="utf-8")
            (root / "番茄长篇市场风向报告_2026-12.md").write_text("# 平台雷达十二月\n正文", encoding="utf-8")
            (root / "诊断.md").write_text("# 不应展示", encoding="utf-8")
            with patch.dict(os.environ, {"PLATFORM_REPORT_DIR": str(root)}):
                reports = market_report_library()
        self.assertEqual(len(reports), 2)
        kinds = {item["kind"] for item in reports}
        self.assertEqual(kinds, {"市场风向", "平台雷达"})
        for item in reports:
            self.assertEqual(len(item["sha256"]), 64)
            self.assertIn("content", item)
            self.assertNotIn("诊断", item["name"])


if __name__ == "__main__":
    unittest.main()
