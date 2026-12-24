# -*- coding: utf-8 -*-
import os
import json
import gzip
import hashlib
import pathlib
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import orchestrator.server as server
from worker.market_runner import (
    MockMarketRunner,
    publish_report,
    user_log_path_for,
    validate_report,
    write_user_log,
)
from market.collectors.fanqie import (_decode_rank_title, _enrich_headed_snapshots, _fetch_text,
                                      _load_rank_font_map, collect_fanqie_facts)
from market.collectors.fanqie_reparse import reparse
from market.profiles import FANQIE_LONG, FANQIE_SHORT, get_profile


def font_map_table():
    """字体对照表随本机 oh-story skill 携带；未安装时跳过相关用例。"""

    from market.skill_source import SkillSourceError, font_map_path
    try:
        path = font_map_path()
    except SkillSourceError as exc:
        raise unittest.SkipTest(str(exc))
    return json.loads(path.read_text(encoding="utf-8"))


class MarketTests(unittest.TestCase):
    def test_female_rank_font_decodes_five_seeded_random_books(self):
        table = font_map_table()
        font_map = {chr(int(code, 16)): char for code, char in table["mapping"].items()}
        self.assertEqual(len(font_map), 362)
        # 从 360 个去重女频 bookId 中以 Random(20260930) 固定抽取。
        samples = {
            "7660824926907026456": ("\ue547\ue52a\ue41e唯\ue4de\ue4f3宋\ue542\ue542", "她不是唯一的宋太太"),
            "7654179746627980313": ("综影视：\ue4ff局抽\ue4a0\ue508纸\ue4c2", "综影视：开局抽到小纸人"),
            "7675675945826520088": ("沙\ue559：\ue53e\ue554\ue50f\ue4c3\ue460\ue460\ue421习啊", "沙海：高中生就好好学习啊"),
            "7613410424586767385": ("\ue4f0配\ue498\ue52c，罪妻\ue4ff荒养\ue404\ue405\ue522", "发配边关，罪妻开荒养出战神"),
            "7678605721591630910": ("\ue527\ue531\ue409\ue423\ue52a纯\ue51c：姐姐乖，\ue43f哥哥", "年下男大不纯情：姐姐乖，叫哥哥"),
        }
        for book_id, (encoded, expected) in samples.items():
            with self.subTest(book_id=book_id):
                self.assertEqual(_decode_rank_title(encoded, font_map), expected)
        # e467 来自女频作品详情明文，旧的字形匹配表未覆盖。
        self.assertEqual(_decode_rank_title("\ue439\ue52a\ue467舟渡", font_map), "何不同舟渡")
        self.assertEqual(_decode_rank_title("\ue000", font_map), "")

    def test_rank_font_map_rejects_changed_font(self):
        class ChangedFont:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, _size):
                return b"changed-font"

        page = '<style src="https://lf6-awef.bytetos.com/obj/awesome-font/c/dc027189e0ba4cd.otf">'
        with patch("market.collectors.fanqie.urlopen", return_value=ChangedFont()):
            with self.assertRaisesRegex(ValueError, "字体内容已变化"):
                _load_rank_font_map(page)

    def test_empty_http_response_is_an_error(self):
        class EmptyResponse:
            status = 200
            headers = {"Content-Type": "application/json"}

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, _size):
                return b""

        with patch("market.collectors.fanqie.urlopen", return_value=EmptyResponse()):
            with self.assertRaisesRegex(RuntimeError, "响应正文为空.*HTTP 200.*application/json"):
                _fetch_text("https://fanqienovel.com/page/123")

    def test_detail_failure_is_written_to_error_log_and_fact_file(self):
        state = {"rank": {"rankCategoryTypeList": {"female": [{"id": "1139", "name": "古风世情"}]},
                          "book_list": [{"bookId": "123", "read_count": "100"}]}}
        page = "<script>window.__INITIAL_STATE__=" + json.dumps(state) + ";</script>"
        profile = SimpleNamespace(key="fanqie-long", display_name="番茄长篇",
                                  collector_script=FANQIE_LONG.collector_script,
                                  collector_args=("--channel", "0", "--type", "2", "--top", "1"))

        def fake_fetch(url, timeout=25):
            if "/page/" in url:
                raise RuntimeError("响应正文为空 (HTTP 200, Content-Type: application/json)")
            return page

        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            with patch("market.collectors.fanqie._fetch_text", side_effect=fake_fetch):
                # 这条用例验证的是「详情页请求失败」路径本身，显式关闭快读
                result = collect_fanqie_facts(profile, root / "work", root / "logs", fast_http=False)
            error_log = (root / "logs" / "collector.stderr.log").read_text(encoding="utf-8")
            fact = pathlib.Path(result["fact_files"][0]).read_text(encoding="utf-8")
            self.assertIn("女频阅读榜/古风世情 详情采集失败 bookId=123", error_log)
            self.assertIn("响应正文为空", error_log)
            self.assertIn("详情请求失败：1", fact)
            self.assertIn("详情采集异常：", fact)

    def test_empty_detail_uses_verified_rank_title(self):
        encoded = "\ue547\ue52a\ue41e唯\ue4de\ue4f3宋\ue542\ue542"
        state = {"rank": {"rankCategoryTypeList": {"female": [{"id": "1139", "name": "古风世情"}]},
                          "book_list": [{"bookId": "7660824926907026456", "bookName": encoded,
                                         "author": "宋\ue542\ue542", "abstract": "\ue547\ue52a\ue41e"}]}}
        page = ('<link href="https://lf6-awef.bytetos.com/obj/awesome-font/c/dc027189e0ba4cd.otf">'
                '<script>window.__INITIAL_STATE__=' + json.dumps(state) + ';</script>')
        table = font_map_table()
        font_map = {chr(int(code, 16)): char for code, char in table["mapping"].items()}
        profile = SimpleNamespace(key="fanqie-long", display_name="番茄长篇",
                                  collector_script=FANQIE_LONG.collector_script,
                                  collector_args=("--channel", "0", "--type", "2", "--top", "1"))

        def fake_fetch(url, timeout=25):
            if "/page/" in url:
                raise RuntimeError("响应正文为空 (HTTP 200)")
            return page

        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            with patch("market.collectors.fanqie._fetch_text", side_effect=fake_fetch), \
                 patch("market.collectors.fanqie._load_rank_font_map", return_value=font_map):
                # 详情页空响应后的字体回退路径：显式关闭快读，先走详情再回退
                result = collect_fanqie_facts(profile, root / "work", root / "logs", fast_http=False)
            fact = pathlib.Path(result["fact_files"][0]).read_text(encoding="utf-8")
            self.assertIn("### #1 她不是唯一的宋太太", fact)
            self.assertIn("宋太太 · 古风世情", fact)
            self.assertIn("**简介**\n\n她不是", fact)
            self.assertIn("**标题来源：** 榜单字体对照表", fact)
            self.assertIn("**详情采集异常：** 响应正文为空", fact)
            self.assertIn("标题解析：成功 1 / 共 1", fact)

    def test_unresolved_title_snapshot_can_be_reparsed_offline(self):
        font_bytes = b"font-version-for-test"
        font_url = "https://lf6-awef.bytetos.com/obj/awesome-font/c/dc027189e0ba4cd.otf"
        state = {"rank": {"rankCategoryTypeList": {"female": [{"id": "1139", "name": "古风世情"}]},
                          "book_list": [{"bookId": "123", "bookName": "\ue547", "author": "\ue52a",
                                         "abstract": "\ue41e"}]}}
        page = f'<link href="{font_url}"><script>window.__INITIAL_STATE__=' + json.dumps(state) + ';</script>'
        profile = SimpleNamespace(key="fanqie-long", display_name="番茄长篇",
                                  collector_script=FANQIE_LONG.collector_script,
                                  collector_args=("--channel", "0", "--type", "2", "--top", "1"))

        class FontResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, _size):
                return font_bytes

        def fake_fetch(url, timeout=25):
            if "/page/" in url:
                raise RuntimeError("HTTP 200 空正文")
            return page

        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            work = root / "work"
            with patch("market.collectors.fanqie._fetch_text", side_effect=fake_fetch), \
                 patch("market.collectors.fanqie._load_rank_font_map", side_effect=ValueError("字体版本待建表")), \
                 patch("market.collectors.fanqie.urlopen", return_value=FontResponse()):
                manifest = collect_fanqie_facts(profile, work, root / "logs")
            self.assertEqual(len(manifest["diagnostic_files"]), 1)
            snapshot = json.loads(pathlib.Path(manifest["diagnostic_files"][0]).read_text(encoding="utf-8"))
            self.assertEqual(snapshot["rank_record"]["bookName"], "\ue547")
            self.assertEqual(snapshot["font_sha256"], hashlib.sha256(font_bytes).hexdigest())
            with gzip.open(snapshot["rank_page_file"], "rt", encoding="utf-8") as source:
                self.assertEqual(source.read(), page)
            fact_path = pathlib.Path(manifest["fact_files"][0])
            self.assertIn("（标题待解析）", fact_path.read_text(encoding="utf-8"))
            map_path = root / "new-font-map.json"
            map_path.write_text(json.dumps({"font_url": font_url, "sha256": snapshot["font_sha256"],
                                            "mapping": {"e547": "她", "e52a": "不", "e41e": "是"}}),
                                encoding="utf-8")
            result = reparse(work, map_path, apply=True)
            self.assertEqual(result["resolved"][0]["title"], "她")
            self.assertEqual(result["resolved"][0]["updated_headings"], 1)
            updated = fact_path.read_text(encoding="utf-8")
            self.assertIn("### #1 她", updated)
            self.assertIn("标题解析：成功 1 / 共 1", updated)
            self.assertIn("标题待处理快照：0", updated)
            self.assertTrue(fact_path.with_suffix(".md.before-reparse.bak").exists())
            snapshot["font_file"] = ""
            snapshot["font_verified"] = True
            pathlib.Path(manifest["diagnostic_files"][0]).write_text(
                json.dumps(snapshot, ensure_ascii=False), encoding="utf-8"
            )
            self.assertEqual(reparse(work, map_path)["resolved"][0]["title"], "她")

    def test_profiles_resolve_against_installed_oh_story_skill(self):
        """规范与采集脚本必须来自本项目的 skills/ 联接，而不是仓库内副本（热更换契约）。"""
        from market import skill_source
        try:
            root = skill_source.skills_root()
        except skill_source.SkillSourceError as exc:
            self.skipTest(str(exc))
        # skills 根必须落在本项目内（skills/oh-story 联接或 skills/ 直连）
        self.assertEqual(root.parent.parent if root.name != "skills" else root,
                         skill_source.PROJECT_ROOT)
        self.assertTrue((root / "story-long-scan" / "SKILL.md").is_file())
        for profile in (FANQIE_LONG, FANQIE_SHORT):
            with self.subTest(profile=profile.key):
                self.assertTrue(profile.skill_path.is_file())
                self.assertTrue(profile.collector_script.is_file())
                for path in profile.reference_paths:
                    self.assertTrue(path.is_file(), path)
                origin = profile.origin()
                self.assertEqual(origin["skill"], profile.skill_name)
                self.assertTrue(origin["resolved_path"])
        # 项目自有口径留在仓库内，oh-story 规范指向联接目标
        self.assertIn("prompt", FANQIE_LONG.project_reference_paths[0].parts)
        self.assertIn("story-long-scan", FANQIE_LONG.skill_reference_paths[0].parts)
        # 短篇借长篇的番茄采集器（oh-story 把番茄短篇当手动输入平台）
        self.assertEqual(FANQIE_SHORT.collector_skill_name, "story-long-scan")
        self.assertEqual(FANQIE_LONG.collector_skill_name, "")

    def test_font_map_lives_in_project_not_upstream_skill(self):
        """字体表是本项目自己的参考文件，必须落在仓库 skills/references 下。"""
        from market import skill_source
        try:
            path = skill_source.font_map_path()
        except skill_source.SkillSourceError as exc:
            self.skipTest(str(exc))
        self.assertEqual(path, skill_source.PROJECT_FONT_MAP)
        self.assertTrue(path.is_file())
        self.assertEqual(path.parent, skill_source.PROJECT_ROOT / "skills" / "references")
        table = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(len(table["mapping"]), 362)

    def test_skill_paths_are_resolved_on_access_not_at_import(self):
        """路径必须是属性而非存储字段，否则换 skill 后仍指向旧文件。"""
        import dataclasses
        fields = {field.name for field in dataclasses.fields(FANQIE_LONG)}
        self.assertNotIn("skill_path", fields)
        self.assertNotIn("reference_paths", fields)
        self.assertNotIn("collector_script", fields)
        self.assertIn("skill_name", fields)
        self.assertIn("skill_reference_relpaths", fields)

    def test_headed_snapshot_keeps_new_font_for_later_mapping(self):
        font_bytes = b"next-font-version"
        class FontResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, _size):
                return font_bytes

        with tempfile.TemporaryDirectory() as td:
            session = pathlib.Path(td)
            folder = session / "unresolved" / "female-read" / "0_2_1139"
            folder.mkdir(parents=True)
            paths = [folder / f"unresolved-{id}.json" for id in ("1", "2")]
            for path in paths:
                path.write_text(json.dumps({"book_id": path.stem.split("-")[-1],
                                            "font_url": "https://example.com/new.otf",
                                            "font_verified": False}), encoding="utf-8")
            with patch("market.collectors.fanqie.urlopen", return_value=FontResponse()) as opened:
                _enrich_headed_snapshots(session, "female-read", [])
            self.assertEqual(opened.call_count, 1)
            self.assertEqual((folder / "rank-font.otf").read_bytes(), font_bytes)
            for path in paths:
                saved = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(saved["font_sha256"], hashlib.sha256(font_bytes).hexdigest())
                self.assertFalse(saved["font_verified"])

    def test_recover_interrupted_job_allows_new_job(self):
        with tempfile.TemporaryDirectory() as td:
            db = pathlib.Path(td) / "market.db"
            old_db = server.DB
            server.DB = db
            try:
                con = server.state.connect(db)
                server.state.init_db(con)
                con.execute("INSERT INTO market_jobs(status, module, profile) VALUES('running', 'platform', 'fanqie-long')")
                con.commit()
                con.close()
                self.assertEqual(server.recover_interrupted_market_jobs(), 1)
                job = server.market_jobs("platform")[0]
                self.assertEqual(job["status"], "failed")
                self.assertIn("服务进程已中断", job["error"])
            finally:
                server.DB = old_db

    def test_native_collector_reports_category_progress(self):
        state = {"rank": {"rankCategoryTypeList": {"male": [{"id": "1141", "name": "西方奇幻"}]}, "book_list": [{"bookId": "123", "read_count": "100"}]}}
        page = "<script>window.__INITIAL_STATE__=" + json.dumps(state) + ";</script>"
        detail = '<script>{"bookName":"测试作品","author":"测试作者"}</script>'
        events = []
        boards = []
        with tempfile.TemporaryDirectory() as td:
            profile = SimpleNamespace(key="fanqie-long", display_name="番茄长篇", collector_script=FANQIE_LONG.collector_script, collector_args=("--channel", "1", "--type", "2", "--top", "1"))
            with patch("market.collectors.fanqie._fetch_text", side_effect=lambda url, timeout=25: detail if "/page/" in url else page):
                result = collect_fanqie_facts(profile, pathlib.Path(td) / "work", pathlib.Path(td) / "logs", on_event=events.append,
                                               on_progress=lambda key, value: boards.append((key, value)))
        self.assertEqual(result["status"], "ok")
        self.assertTrue(any("1/1：西方奇幻" in event for event in events))
        self.assertEqual(boards[-1][0], "male-read")
        self.assertEqual(boards[-1][1]["status"], "done")
        self.assertEqual(boards[-2][1]["categories_done"], 1)

    def test_two_rank_groups_collect_concurrently(self):
        active = 0
        peak = 0
        lock = threading.Lock()

        def fake_fetch(url, timeout=25):
            nonlocal active, peak
            if "/page/" in url:
                return '<script>{"bookName":"测试作品","author":"测试作者"}</script>'
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.03)
            with lock:
                active -= 1
            book_id = "102" if "1_2_" in url else "101"
            state = {"rank": {"rankCategoryTypeList": {"male": [{"id": "1141", "name": "西方奇幻"}]}, "book_list": [{"bookId": book_id}]}}
            return "<script>window.__INITIAL_STATE__=" + json.dumps(state) + ";</script>"

        profile = SimpleNamespace(key="fanqie-long", display_name="番茄长篇", collector_script=FANQIE_LONG.collector_script,
                                  collector_args=("--channel", "1", "--type", "all", "--top", "1"))
        with tempfile.TemporaryDirectory() as td:
            with patch.dict(os.environ, {"MARKET_RANK_WORKERS": "2"}), patch("market.collectors.fanqie._fetch_text", side_effect=fake_fetch):
                result = collect_fanqie_facts(profile, pathlib.Path(td) / "work", pathlib.Path(td) / "logs")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(result["fact_files"]), 2)
        self.assertGreaterEqual(peak, 2)

    def test_headed_collector_uses_browser_path(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            fact = root / "visible-browser-fact.md"
            fact.write_text("# 浏览器采集事实", encoding="utf-8")
            with patch("market.collectors.fanqie._headed_collect", return_value=[str(fact)]) as headed:
                result = collect_fanqie_facts(FANQIE_LONG, root / "work", root / "logs",
                                               collector_mode="headed")
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["collector"], "fanqie-cdp-headed")
            headed.assert_called_once()

    def test_mock_runner_writes_valid_report(self):
        with tempfile.TemporaryDirectory() as td:
            out_dir = pathlib.Path(td)
            result = MockMarketRunner(report_dir=out_dir).run({"date": "2026-08"})
            self.assertEqual(result["exit_code"], 0)
            self.assertTrue(pathlib.Path(result["report_path"]).exists())
            validate_report(result["report_path"])

    def test_reports_scan_legacy_and_new_dirs_and_sort_desc(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            legacy = root / "番茄小说热点风向报告_2026-08.md"
            current = root / "风向报告" / "番茄小说热点风向报告_2026-09.md"
            current.parent.mkdir()
            legacy.write_text("# 旧报告", encoding="utf-8")
            current.write_text("# 新报告", encoding="utf-8")
            old_root, old_dir = server.NOVELS_ROOT, server.MARKET_REPORT_DIR
            server.NOVELS_ROOT = root
            server.MARKET_REPORT_DIR = root / "风向报告"
            try:
                reports = server.market_reports()
            finally:
                server.NOVELS_ROOT = old_root
                server.MARKET_REPORT_DIR = old_dir
            self.assertEqual([r["date"] for r in reports], ["2026-09", "2026-08"])

    def test_reports_keep_long_and_short_for_same_period(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            report_dir = root / "风向报告"
            report_dir.mkdir()
            (report_dir / "番茄长篇市场风向报告_2026-09.md").write_text("# 长篇", encoding="utf-8")
            (report_dir / "番茄短篇市场风向报告_2026-09.md").write_text("# 短篇", encoding="utf-8")
            old_root, old_market_dir, old_platform_dir = server.NOVELS_ROOT, server.MARKET_REPORT_DIR, server.PLATFORM_REPORT_DIR
            server.NOVELS_ROOT, server.MARKET_REPORT_DIR, server.PLATFORM_REPORT_DIR = root, report_dir, report_dir
            try:
                reports = server.platform_reports()
            finally:
                server.NOVELS_ROOT, server.MARKET_REPORT_DIR, server.PLATFORM_REPORT_DIR = old_root, old_market_dir, old_platform_dir
            self.assertEqual({item["profile"] for item in reports}, {"fanqie-long", "fanqie-short"})

    def test_report_exposes_bound_user_log(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            report_dir = root / "风向报告"
            report_dir.mkdir()
            report = report_dir / "番茄小说热点风向报告_2026-09.md"
            report.write_text("# 新报告", encoding="utf-8")
            log = user_log_path_for(report)
            log.parent.mkdir()
            log.write_text("# 生成记录\n\n- 执行结果：成功\n", encoding="utf-8")
            old_root, old_dir = server.NOVELS_ROOT, server.MARKET_REPORT_DIR
            server.NOVELS_ROOT = root
            server.MARKET_REPORT_DIR = report_dir
            try:
                item = server.market_reports()[0]
            finally:
                server.NOVELS_ROOT = old_root
                server.MARKET_REPORT_DIR = old_dir
            self.assertEqual(item["log_path"], str(log))
            self.assertIn("执行结果：成功", item["log_content"])

    def test_user_log_is_overwritten_and_contains_only_summary_fields(self):
        with tempfile.TemporaryDirectory() as td:
            report = pathlib.Path(td) / "番茄小说热点风向报告_2026-09.md"
            report.write_text("# 报告", encoding="utf-8")
            tz = timezone(timedelta(hours=8))
            start = datetime(2026, 9, 23, 10, 16, 2, tzinfo=tz)
            finish = datetime(2026, 9, 23, 10, 25, 41, tzinfo=tz)
            log = write_user_log(
                report_path=report,
                period="2026-09",
                started_at=start,
                finished_at=finish,
                result="成功",
            )
            first = log.read_text(encoding="utf-8")
            self.assertIn("- 任务开始：2026-09-23 10:16:02 +08:00", first)
            self.assertIn("- 执行耗时：9分39秒", first)
            self.assertIn("- 对应报告：番茄小说热点风向报告_2026-09.md", first)
            write_user_log(
                report_path=report,
                period="2026-09",
                started_at=start,
                finished_at=start + timedelta(seconds=3),
                result="成功",
            )
            second = log.read_text(encoding="utf-8")
            self.assertEqual(second.count("# 生成记录"), 1)
            self.assertIn("- 执行耗时：3秒", second)
            self.assertNotIn("9分39秒", second)

    def test_invalid_rerun_keeps_previous_report(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            report = root / "番茄小说热点风向报告_2026-09.md"
            staged = root / "staged.md"
            report.write_text("上一份有效报告", encoding="utf-8")
            staged.write_text("无效的新报告", encoding="utf-8")
            with self.assertRaises(ValueError):
                publish_report(staged, report)
            self.assertEqual(report.read_text(encoding="utf-8"), "上一份有效报告")

    def test_generate_job_transitions_to_done(self):
        with tempfile.TemporaryDirectory() as td:
            db = pathlib.Path(td) / "market.db"
            old_db, old_dir, old_env = server.DB, server.MARKET_REPORT_DIR, os.environ.get("MARKET_RUNNER")
            server.DB = db
            server.MARKET_REPORT_DIR = pathlib.Path(td) / "reports"
            os.environ["MARKET_RUNNER"] = "mock"
            try:
                job_id = server.create_market_job("2026-08")
                for _ in range(100):
                    con = server.state.connect(db); con.row_factory = server.sqlite3.Row
                    job = dict(con.execute("SELECT * FROM market_jobs WHERE id=?", (job_id,)).fetchone())
                    con.close()
                    if job["status"] in ("done", "failed"):
                        break
                    time.sleep(0.02)
                self.assertEqual(job["status"], "done")
                self.assertEqual(job["phase"], "done")
                self.assertTrue(pathlib.Path(job["report_path"]).exists())
                self.assertTrue(pathlib.Path(job["user_log_path"]).exists())
                full_log_dir = pathlib.Path(job["full_log_dir"])
                self.assertEqual(full_log_dir.parent.name, datetime.now().strftime("%Y-%m-%d"))
                self.assertTrue((full_log_dir / "run.json").exists())
                self.assertTrue((full_log_dir / "codex.jsonl").exists())
                self.assertTrue((full_log_dir / "stderr.log").exists())
            finally:
                server.DB = old_db
                server.MARKET_REPORT_DIR = old_dir
                if old_env is None:
                    os.environ.pop("MARKET_RUNNER", None)
                else:
                    os.environ["MARKET_RUNNER"] = old_env

    def test_platform_job_records_headed_mode(self):
        with tempfile.TemporaryDirectory() as td:
            db = pathlib.Path(td) / "market.db"
            old_db, old_dir = server.DB, server.PLATFORM_REPORT_DIR
            server.DB = db
            server.PLATFORM_REPORT_DIR = pathlib.Path(td) / "reports"
            try:
                with patch.dict(os.environ, {"MARKET_RUNNER": "mock"}):
                    job_id = server.create_market_job("2026-09", "fanqie-long", module="platform",
                                                      collector_mode="headed")
                    for _ in range(100):
                        job = server.market_jobs("platform")[0]
                        if job["status"] in {"done", "failed"}:
                            break
                        time.sleep(0.02)
                self.assertEqual(job["id"], job_id)
                self.assertEqual(job["status"], "done")
                self.assertEqual(job["collector_mode"], "headed")
                self.assertEqual(job["board_progress"], {})
                log_dir = pathlib.Path(job["full_log_dir"])
                self.assertTrue((log_dir / "resource-samples.jsonl").exists())
                summary = json.loads((log_dir / "resource-summary.json").read_text(encoding="utf-8"))
                self.assertEqual(summary["rank_workers"], 2)
                self.assertEqual(summary["status"], "done")
            finally:
                server.DB, server.PLATFORM_REPORT_DIR = old_db, old_dir


    def test_original_market_prompt_reads_facts_and_never_urls(self):
        """市场风向已改为服务侧采集：提示词只能给事实文件，不能再要求模型访问网址。"""
        from worker.original_market_runner import (PROMPT_FILE as ORIGINAL_PROMPT,
                                                   SOURCES as ORIGINAL_SOURCES,
                                                   build_original_prompt)
        from worker.market_runner import PROMPT_FILE, build_task_prompt
        self.assertTrue(ORIGINAL_PROMPT.exists())
        manifest = {
            "status": "partial", "ok_count": 2, "total_count": 3,
            "fact_files": ["/facts/dashboard.json", "/facts/ranks.json"],
            "gaps": [{"source_id": "fanqiehub.dashboard.d7", "status": "failed", "error": "TLS"}],
        }
        original = build_original_prompt(ORIGINAL_PROMPT, "2026-09", pathlib.Path("report.md"),
                                         manifest=manifest, digest_path=pathlib.Path("digest.md"))
        for source in ORIGINAL_SOURCES:
            self.assertNotIn(source, original)
        self.assertNotIn("http", original.lower())
        self.assertIn("/facts/dashboard.json", original)
        self.assertIn("digest.md", original)
        self.assertIn("fanqiehub.dashboard.d7", original)
        self.assertIn("不加载平台雷达", original)
        self.assertNotIn("story-long-scan", original)

        platform = build_task_prompt(PROMPT_FILE, "2026-09", pathlib.Path("platform.md"), profile_key="fanqie-long")
        self.assertIn("story-long-scan", platform)
        self.assertIn("不要访问任何网址", platform)
        self.assertIn("Phase 4", platform)
        self.assertIn("L2/L3", platform)
        self.assertNotIn("必须访问的热点源", platform)
        self.assertNotIn("fanqiehub.com", platform)
        self.assertNotIn("FanqieRankTracker", platform)

    def test_long_and_short_profiles_use_distinct_story_references(self):
        self.assertEqual(get_profile("fanqie-long"), FANQIE_LONG)
        self.assertEqual(get_profile("fanqie-short"), FANQIE_SHORT)
        long_skill_refs = {path.name for path in FANQIE_LONG.skill_reference_paths}
        short_skill_refs = {path.name for path in FANQIE_SHORT.skill_reference_paths}
        self.assertIn("platform-fanqie.md", long_skill_refs)
        self.assertIn("real-market-data.md", short_skill_refs)
        self.assertFalse(long_skill_refs & short_skill_refs)
        # 项目自有口径必须落在仓库内，不能混进 skill 目录
        for profile in (FANQIE_LONG, FANQIE_SHORT):
            for path in profile.project_reference_paths:
                self.assertEqual(path.parent.name, "profiles")
                self.assertEqual(path.parent.parent.name, "prompt")
        self.assertEqual(FANQIE_LONG.collector_script, FANQIE_SHORT.collector_script)

    def test_short_prompt_separates_facts_from_completion_inference(self):
        from worker.market_runner import PROMPT_FILE, build_task_prompt
        with tempfile.TemporaryDirectory() as td:
            fact = pathlib.Path(td) / "番茄榜单.md"
            fact.write_text("# facts", encoding="utf-8")
            prompt = build_task_prompt(
                PROMPT_FILE,
                "2026-09",
                pathlib.Path(td) / "report.md",
                pathlib.Path(td),
                "fanqie-short",
                {"status": "ok", "fact_files": [str(fact)], "error": ""},
            )
        self.assertIn("story-short-scan", prompt)
        self.assertIn(str(fact), prompt)
        self.assertIn("不得伪造完读率", prompt)
        self.assertIn("情绪排行", prompt)

    def test_collector_writes_manifest_and_only_archives_facts(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)

            def fake_run(command, **kwargs):
                outdir = pathlib.Path(command[command.index("--outdir") + 1])
                outdir.mkdir(parents=True, exist_ok=True)
                (outdir / "番茄男频阅读榜_全题材_20260924.md").write_text("# 原始事实", encoding="utf-8")
                return SimpleNamespace(returncode=0, stdout="ok", stderr="")

            manifest = collect_fanqie_facts(FANQIE_LONG, root / "work", root / "logs", run_command=fake_run)
            self.assertEqual(manifest["status"], "ok")
            # 清单必须记录本次实际使用的 skill 来源（热更换可回溯），不再写死版本号
            self.assertEqual(manifest["upstream_strategy_version"], FANQIE_LONG.skill_name)
            self.assertTrue(manifest["skill_origin"].get("resolved_path"))
            self.assertEqual(len(manifest["fact_files"]), 1)
            self.assertTrue((root / "work" / "raw" / "collection-manifest.json").exists())
            self.assertTrue((root / "logs" / "collector.stdout.log").exists())

    def test_mock_runner_supports_short_profile(self):
        with tempfile.TemporaryDirectory() as td:
            result = MockMarketRunner(report_dir=td).run({"date": "2026-08", "profile": "fanqie-short"})
            validate_report(result["report_path"], "fanqie-short")
            self.assertIn("番茄短篇市场风向报告", pathlib.Path(result["report_path"]).name)

    def test_codex_activity_parses_jsonl_events(self):
        from worker.market_runner import codex_activity
        self.assertEqual(codex_activity({"type": "thread.started", "thread_id": "abc"}), "会话已建立:abc")
        self.assertEqual(codex_activity({"type": "item.started", "item": {"type": "web_search"}}), "正在执行:web_search")
        self.assertEqual(codex_activity({"type": "turn.completed", "usage": {"total_tokens": 42}}), "回合完成,tokens:42")


    def test_total_tokens_from_log_falls_back_to_input_plus_output(self):
        """codex 的 turn.completed 只给 input/output tokens,缺回退会让成本统计恒为 0。"""
        from worker.market_runner import total_tokens_from_log
        with tempfile.TemporaryDirectory() as td:
            log = pathlib.Path(td) / "codex.jsonl"
            log.write_text("\n".join([
                json.dumps({"type": "thread.started", "thread_id": "abc"}),
                "not-json",
                json.dumps({"type": "turn.completed",
                            "usage": {"input_tokens": 3640331, "cached_input_tokens": 3450112,
                                      "output_tokens": 22774}}),
            ]), encoding="utf-8")
            self.assertEqual(total_tokens_from_log(log), 3663105)

            explicit = pathlib.Path(td) / "explicit.jsonl"
            explicit.write_text(json.dumps(
                {"type": "turn.completed", "usage": {"total_tokens": 42}}), encoding="utf-8")
            self.assertEqual(total_tokens_from_log(explicit), 42)

    def test_total_tokens_from_log_handles_missing_file(self):
        from worker.market_runner import total_tokens_from_log
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(total_tokens_from_log(pathlib.Path(td) / "absent.jsonl"), 0)

    def test_mock_runner_emits_activity_and_log_path(self):
        with tempfile.TemporaryDirectory() as td:
            out_dir = pathlib.Path(td)
            events = []
            result = MockMarketRunner(report_dir=out_dir).run(
                {"date": "2026-08", "log_path": out_dir / "job.jsonl"},
                on_event=events.append,
            )
            self.assertTrue(events)
            self.assertTrue(pathlib.Path(result["log_path"]).exists())


if __name__ == "__main__":
    unittest.main()
