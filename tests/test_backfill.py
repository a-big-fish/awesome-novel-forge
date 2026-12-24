# -*- coding: utf-8 -*-
"""扫榜结果回填的离线测试：不访问网络，全部用假数据。"""
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from market.collectors import fanqie_backfill

FACT_MD = """# 番茄 · 男频阅读榜 · 全 1 题材

- 频道参数：channel=1，type=2
- 抓取时间：2026-11-16T07:20:02.704Z
- 标题解析：成功 0 / 共 2
- 数据质量：[标题解析异常]

---

## 玄幻脑洞 — 2 本

### #1 已经解析的书
*作者甲 · 玄幻脑洞 · 连载中 · 10万 在读 · 20万字*
**bookId：** 111
[作品页](https://fanqienovel.com/page/111)

### #2 （标题待解析）
*未知 · 连载中 · 58.8万 在读 · 564.1万字*
**最新更新：** 第2738章 瓜分战利品
**bookId：** 222
[作品页](https://fanqienovel.com/page/222)
"""

RECORDS = {
    "111": {"rank_title": "无关", "rank_author": "无关", "rank_abstract": ""},
    "222": {"rank_title": "\ue3e8", "rank_author": "\ue3e9", "rank_abstract": "\ue3ea"},
}
FONT_MAP = {"\ue3e8": "系统赋我长生", "\ue3e9": "一只榴莲", "\ue3ea": "简介正文"}


class BackfillTests(unittest.TestCase):
    def _work(self, td):
        work = pathlib.Path(td)
        raw = work / "raw"
        raw.mkdir(parents=True)
        (raw / "番茄男频阅读榜_全题材_20261116.md").write_text(FACT_MD, encoding="utf-8")
        return work, raw

    def test_fills_title_author_and_header_and_keeps_backup(self):
        with tempfile.TemporaryDirectory() as td:
            work, raw = self._work(td)
            target = raw / "番茄男频阅读榜_全题材_20261116.md"
            with patch.object(fanqie_backfill, "_font_map", return_value=FONT_MAP), \
                 patch.object(fanqie_backfill, "_collect_rank_records", return_value=(RECORDS, True)):
                report = fanqie_backfill.backfill_missing_titles(work, apply=True)
            text = target.read_text(encoding="utf-8")
            self.assertEqual(report["filled_total"], 1)
            self.assertNotIn("（标题待解析）", text)
            self.assertIn("### #2 系统赋我长生", text)
            self.assertIn("*一只榴莲 · 玄幻脑洞 · 连载中", text)
            self.assertIn("**标题来源：** 榜单字体对照表回填", text)
            self.assertIn("**简介**", text)
            self.assertIn("- 标题解析：成功 2 / 共 2", text)
            self.assertIn("- 数据质量：[OK]", text)
            self.assertTrue(target.with_suffix(target.suffix + ".before-backfill.bak").exists())

    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            work, raw = self._work(td)
            target = raw / "番茄男频阅读榜_全题材_20261116.md"
            with patch.object(fanqie_backfill, "_font_map", return_value=FONT_MAP), \
                 patch.object(fanqie_backfill, "_collect_rank_records", return_value=(RECORDS, True)):
                report = fanqie_backfill.backfill_missing_titles(work, apply=False)
            self.assertEqual(report["filled_total"], 1)
            self.assertEqual(target.read_text(encoding="utf-8"), FACT_MD)
            self.assertFalse(target.with_suffix(target.suffix + ".before-backfill.bak").exists())

    def test_font_table_failure_is_reported_not_raised(self):
        with tempfile.TemporaryDirectory() as td:
            work, _raw = self._work(td)
            with patch.object(fanqie_backfill, "_font_map", side_effect=RuntimeError("找不到对照表")):
                report = fanqie_backfill.backfill_missing_titles(work, apply=False)
            self.assertEqual(report["filled_total"], 0)
            self.assertTrue(any("字体对照表不可用" in item for item in report["errors"]))

    def test_file_without_unresolved_entries_is_skipped(self):
        with tempfile.TemporaryDirectory() as td:
            work = pathlib.Path(td)
            raw = work / "raw"
            raw.mkdir(parents=True)
            (raw / "clean.md").write_text(FACT_MD.replace("（标题待解析）", "已解析"), encoding="utf-8")
            with patch.object(fanqie_backfill, "_font_map", return_value=FONT_MAP):
                report = fanqie_backfill.backfill_missing_titles(work, apply=False)
            self.assertEqual(report["files"][0]["skipped"], "无待解析条目")


if __name__ == "__main__":
    unittest.main()
