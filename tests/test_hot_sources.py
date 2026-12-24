# -*- coding: utf-8 -*-
"""市场风向服务侧采集器的离线测试：不访问网络，用假 opener 注入响应。"""
import json
import pathlib
import sys
import tempfile
import unittest
import urllib.error

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from market.collectors.hot_sources import (HotSource, build_digest, collect_hot_sources,
                                           write_digest)


class FakeResponse:
    def __init__(self, body: bytes, status: int = 200):
        self._body = body
        self.status = status

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class FakeOpener:
    """按 URL 返回预置响应；未登记的 URL 抛 404。"""

    def __init__(self, routes):
        self.routes = routes
        self.requested = []

    def open(self, request, timeout=None):
        url = request.full_url
        self.requested.append(url)
        entry = self.routes.get(url)
        if entry is None:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        if isinstance(entry, Exception):
            raise entry
        if callable(entry):
            return entry()
        return entry


DASHBOARD = {
    "success": True,
    "data": {
        "data_date": "2026-11-16",
        "hot_tags": [{"name": "穿越", "value": 139308573.0}, {"name": "系统", "value": 84710000.0}],
        "category_trends": [
            {"category": "悬疑脑洞", "rising_count": 26, "falling_count": 29,
             "book_count": 120, "avg_readers": 185850.0, "total_readers": 22302000.0},
            {"category": "宫斗宅斗", "rising_count": 8, "falling_count": 29,
             "book_count": 90, "avg_readers": 120000.0, "total_readers": 10800000.0},
        ],
        "dark_horses": [
            {"book_id": "1", "书名": "我的植物人老婆醒后，咋成病娇了", "作者": "三桂今天只想摆烂",
             "分类": "都市脑洞", "发布天数": 2, "当前在读": 180000, "排名": 10, "日均涨粉": 26500},
        ],
        "rising_books": [],
    },
}
RISING = {"success": True, "days": 7, "total": 1, "data": [
    {"book_id": "2", "days_range": 7, "上升名次": 21, "书名": "二婚的秘密", "作者": "田泡泡",
     "分类": "职场婚恋", "平台": "女频", "当前在读": 191000, "排名": 4, "字数": 55.2},
]}
TITLE_WORDS = {"success": True, "data": {
    "data_date": "2026-11-16", "from_cache": True, "total_books": 539, "total_words": 999,
    "words": [["开局", 19870000], ["系统", 8471000], ["求生", 1323000]],
}}
MARKET_SUMMARY = {"date": "2026-11-16", "prev_date": "2026-11-15", "periods": {
    "7": {"period": "7", "source": "fanqie", "summary": "现言与豪门总裁继续领跑",
          "hot_genres": [{"name": "现代言情", "score": 1249000, "new_count": 38, "dropped_count": 38,
                          "read_count": 84, "read_growth_total": 1249000.0}],
          "hot_types": [{"name": "现言脑洞", "score": 459000, "new_count": 8, "dropped_count": 8,
                         "read_count": 21}],
          "hot_themes": [{"name": "系统", "count": 25, "category_count": 13}]},
}}
LATEST_RANKS = {"date": "2026-11-16", "prev_date": "2026-11-15", "categories": [
    {"name": "古风世情", "trend": "up",
     "books": [{"title": "何不同舟渡", "author": "佚名", "reads": "19.1万"}]},
]}
DATES = {"dates": ["2026-11-14", "2026-11-15", "2026-11-16"]}

ROUTES = {
    "https://hub.test/dashboard": FakeResponse(json.dumps(DASHBOARD).encode()),
    "https://hub.test/rising": FakeResponse(json.dumps(RISING).encode()),
    "https://hub.test/words": FakeResponse(json.dumps(TITLE_WORDS).encode()),
    "https://rt.test/market_summary": FakeResponse(json.dumps(MARKET_SUMMARY).encode()),
    "https://rt.test/latest_ranks": FakeResponse(json.dumps(LATEST_RANKS).encode()),
    "https://rt.test/dates": FakeResponse(json.dumps(DATES).encode()),
    "https://rt.test/broken": FakeResponse(b"<html>not json</html>"),
    "https://hub.test/locked": urllib.error.HTTPError("https://hub.test/locked", 403, "Forbidden", {}, None),
}

SOURCES = [
    HotSource("fanqiehub.dashboard.d7", "hub_api_dashboard_days7", "https://hub.test/dashboard",
              referer="https://hub.test/", family="fanqiehub"),
    HotSource("fanqiehub.trending.rising", "hub_api_trending_rising", "https://hub.test/rising",
              family="fanqiehub"),
    HotSource("fanqiehub.title_words.all", "hub_api_title_words_all", "https://hub.test/words",
              family="fanqiehub"),
    HotSource("ranktracker.market_summary", "rank_market_summary", "https://rt.test/market_summary",
              family="ranktracker"),
    HotSource("ranktracker.latest_ranks", "rank_latest_ranks", "https://rt.test/latest_ranks",
              family="ranktracker"),
    HotSource("ranktracker.dates", "rank_dates", "https://rt.test/dates", family="ranktracker"),
]


class HotSourcesTests(unittest.TestCase):
    def _collect(self, td, sources=None):
        opener = FakeOpener(ROUTES)
        return collect_hot_sources(td, sources=sources or SOURCES, opener=opener,
                                   sleep=lambda _s: None), opener

    def test_collects_raw_files_and_records_manifest(self):
        with tempfile.TemporaryDirectory() as td:
            collected, opener = self._collect(td)
            manifest = collected["manifest"]
            self.assertEqual(manifest["status"], "ok")
            self.assertEqual(manifest["ok_count"], 6)
            raw = pathlib.Path(td) / "raw"
            self.assertTrue((raw / "hot-sources-manifest.json").exists())
            for result in collected["results"]:
                self.assertEqual(result.status, "ok")
                self.assertTrue(pathlib.Path(result.file).exists())
                self.assertTrue(result.sha256)
            dashboard = next(r for r in collected["results"] if r.source_id == "fanqiehub.dashboard.d7")
            self.assertEqual(dashboard.data_date, "2026-11-16")
            self.assertEqual(dashboard.http_status, 200)
            self.assertEqual(len(opener.requested), 6)

    def test_forbidden_and_unparsable_are_gaps_not_failures(self):
        sources = SOURCES + [
            HotSource("fanqiehub.trending.dark-horse", "hub_api_trending_dark_horse",
                      "https://hub.test/locked", family="fanqiehub"),
            HotSource("ranktracker.trends.broken", "ranktracker_daily_broken",
                      "https://rt.test/broken", family="ranktracker"),
        ]
        with tempfile.TemporaryDirectory() as td:
            collected, _ = self._collect(td, sources)
            manifest = collected["manifest"]
            self.assertEqual(manifest["status"], "partial")
            by_id = {item["source_id"]: item for item in manifest["sources"]}
            self.assertEqual(by_id["fanqiehub.trending.dark-horse"]["status"], "forbidden")
            self.assertEqual(by_id["fanqiehub.trending.dark-horse"]["http_status"], 403)
            self.assertEqual(by_id["ranktracker.trends.broken"]["status"], "failed")
            self.assertIn("JSON", by_id["ranktracker.trends.broken"]["error"])
            gap_ids = {gap["source_id"] for gap in manifest["gaps"]}
            self.assertEqual(gap_ids, {"fanqiehub.trending.dark-horse", "ranktracker.trends.broken"})

    def test_all_sources_failing_raises(self):
        sources = [HotSource("ranktracker.trends.x", "x", "https://rt.test/missing", family="ranktracker")]
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaisesRegex(RuntimeError, "所有热点来源均采集失败"):
                collect_hot_sources(td, sources=sources, opener=FakeOpener(ROUTES),
                                    sleep=lambda _s: None)

    def test_digest_carries_facts_and_flags_cached_wordcloud(self):
        with tempfile.TemporaryDirectory() as td:
            collected, _ = self._collect(td)
            digest_path = write_digest(td, collected["payloads"], collected["manifest"])
            text = digest_path.read_text(encoding="utf-8")
            self.assertIn("我的植物人老婆醒后，咋成病娇了", text)
            self.assertIn("二婚的秘密", text)
            self.assertIn("宫斗宅斗", text)
            self.assertIn("数据日期：2026-11-16", text)
            # 词云 from_cache 必须显式标注，避免把缓存权重当真实热度
            self.assertIn("from_cache=true", text)
            # RankTracker 汇总与女频榜单要进摘要
            self.assertIn("现代言情", text)
            self.assertIn("何不同舟渡", text)
            self.assertIn("共 3 天", text)
            # 摘要不能出现外网地址以外的编造内容：这里只校验不含 URL 列表式罗列
            self.assertNotIn("https://hub.test", text)

    def test_result_is_json_serialisable(self):
        with tempfile.TemporaryDirectory() as td:
            collected, _ = self._collect(td)
            payload = json.dumps(collected["manifest"], ensure_ascii=False)
            self.assertIn("fanqiehub.dashboard.d7", payload)


if __name__ == "__main__":
    unittest.main()
