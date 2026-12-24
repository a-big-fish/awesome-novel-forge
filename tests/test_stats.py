# -*- coding: utf-8 -*-
"""L1 确定性统计 CSV 的离线测试。"""
import csv
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from market.stats import build_l1_stats

READ_BOARD = """# 番茄 · 男频阅读榜 · 全 2 题材

- 频道参数：channel=1，type=2

## 都市高武 — 2 本

### #1 书一
*作者一 · 都市高武 · 连载中 · 10万 在读 · 20万字*
**标签：** 系统、无敌
**bookId：** 1

**简介**

一段简介

### #2 书二
*作者二 · 都市高武 · 已完结 · 30万 在读 · 100万字*
**标签：** 系统
**bookId：** 2

## 悬疑脑洞 — 1 本

### #1 书三
*作者三 · 悬疑脑洞 · 连载中 · 20万 在读 · 50万字*
**bookId：** 3
"""

NEW_BOARD = """# 番茄 · 男频新书榜 · 全 2 题材

- 频道参数：channel=1，type=1

## 都市高武 — 2 本

### #1 书四
*作者四 · 都市高武 · 连载中 · 40万 在读 · 10万字*
**标签：** 词条
**bookId：** 4

### #2 书五
*作者五 · 都市高武 · 连载中 · 15万 在读 · 25万字*
**bookId：** 5
"""


def rows(path):
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


class StatsTests(unittest.TestCase):
    def _build(self, td):
        root = pathlib.Path(td)
        a = root / "番茄男频阅读榜_全题材_20261221.md"
        b = root / "番茄男频新书榜_全题材_20261221.md"
        a.write_text(READ_BOARD, encoding="utf-8")
        b.write_text(NEW_BOARD, encoding="utf-8")
        return build_l1_stats([a, b], root / "out")

    def test_summary_and_category_values(self):
        with tempfile.TemporaryDirectory() as td:
            res = self._build(td)
            self.assertEqual(res["books"], 5)
            summary = {r["scope"]: r for r in rows(pathlib.Path(res["dir"]) / "summary.csv")}
            self.assertEqual(summary["全部"]["n"], "5")
            self.assertEqual(summary["全部"]["reads_median_wan"], "20.0")
            self.assertEqual(summary["全部"]["reads_p75_wan"], "30.0")
            self.assertEqual(summary["男频阅读榜"]["n"], "3")
            self.assertEqual(summary["男频阅读榜"]["reads_median_wan"], "20.0")
            self.assertEqual(summary["男频新书榜"]["n"], "2")
            self.assertEqual(summary["男频新书榜"]["reads_median_wan"], "27.5")
            self.assertEqual(summary["全部"]["tag_missing"], "2")
            self.assertEqual(summary["全部"]["serial"], "4")
            self.assertEqual(summary["全部"]["completed"], "1")
            self.assertEqual(summary["全部"]["reads_ge_30w"], "2")

            pivot = {r["category"]: r for r in rows(pathlib.Path(res["dir"]) / "category_pivot.csv")}
            self.assertEqual(pivot["都市高武"]["n_all"], "4")
            self.assertEqual(pivot["都市高武"]["reads_median_all_wan"], "22.5")
            self.assertEqual(pivot["都市高武"]["reads_median_read_wan"], "20.0")
            self.assertEqual(pivot["都市高武"]["reads_median_new_wan"], "27.5")
            self.assertEqual(pivot["都市高武"]["n_read"], "2")
            self.assertEqual(pivot["都市高武"]["n_new"], "2")
            self.assertEqual(pivot["悬疑脑洞"]["reads_median_new_wan"], "")

            stats = rows(pathlib.Path(res["dir"]) / "category_stats.csv")
            one = [r for r in stats if r["group"] == "男频阅读榜" and r["category"] == "都市高武"][0]
            self.assertEqual(one["reads_median_wan"], "20.0")
            all_row = [r for r in stats if r["group"] == "全样本" and r["category"] == "都市高武"][0]
            self.assertEqual(all_row["reads_median_wan"], "22.5")
            self.assertEqual(all_row["top1_title"], "书四")

    def test_quality_buckets_tags_and_top_books(self):
        with tempfile.TemporaryDirectory() as td:
            res = self._build(td)
            quality = {r["scope"]: r for r in rows(pathlib.Path(res["dir"]) / "data_quality.csv")}
            self.assertEqual(quality["全部"]["title_ok"], "5")
            self.assertEqual(quality["全部"]["tag_missing"], "2")
            self.assertEqual(quality["全部"]["intro_present"], "1")

            buckets = rows(pathlib.Path(res["dir"]) / "word_buckets.csv")
            b = {(r["scope"], r["bucket"]): int(r["n"]) for r in buckets}
            self.assertEqual(b[("全部", "30万字以下")], 3)
            self.assertEqual(b[("全部", "50-100万字")], 1)
            self.assertEqual(b[("全部", "100-200万字")], 1)

            tags = {(r["scope"], r["tag"]): int(r["count"]) for r in rows(pathlib.Path(res["dir"]) / "tag_frequency.csv")}
            self.assertEqual(tags[("全部", "系统")], 2)
            self.assertEqual(tags[("全部", "无敌")], 1)
            self.assertEqual(tags[("全部", "词条")], 1)

            top = [r for r in rows(pathlib.Path(res["dir"]) / "category_top_books.csv")
                   if r["group"] == "全样本" and r["category"] == "都市高武"]
            self.assertEqual(top[0]["title"], "书四")
            self.assertEqual(top[0]["reads_wan"], "40.0")
            self.assertEqual(top[-1]["title"], "书一")

            self.assertTrue((pathlib.Path(res["dir"]) / "README.md").is_file())


if __name__ == "__main__":
    unittest.main()
