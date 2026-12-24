# -*- coding: utf-8 -*-
"""融合层（平台雷达 × oh-story）的离线测试。

覆盖：分析阶段禁网参数、按 skill 模板的通用报告校验、L1/L2/L3 提示词装配、
同日快照复用与聚合参数。全部不访问网络。
"""
import datetime
import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from market import snapshot_store
from market.aggregate import aggregate_args
from market.profiles import FANQIE_LONG, FANQIE_SHORT, get_profile
from worker.market_runner import (analysis_sandbox_args, build_task_prompt,
                                  validate_report, PROMPT_FILE)


def _long_report(body_extra=""):
    return ("---\n"
            "title: 番茄长篇扫榜 2026-12\n"
            "date: 2026-12-21\n"
            "profile: fanqie-long\n"
            "collection_status: ok\n"
            "sources:\n  - L1 番茄官网榜单\n"
            "snapshot_time: 2026-12-21T10:00:00+08:00\n"
            "---\n\n"
            "> **数据来源声明**：本报告 L1 事实来自平台官方榜单采集；L2/L3 数据来自第三方榜单/聚合，存在不可信风险、权重较低，仅用于补充解释与交叉验证，不参与 L1 结论。\n\n"
            "## 扫榜结论：番茄\n\n"
            "### 市场概况\n- 扫榜时间：2026-12-21\n- 核心发现：悬疑脑洞与都市高武领跑。\n\n"
            "### 题材热度排行\n| 排名 | 题材 | 本数 | 热度中位 | 代表作 |\n|---|---|---|---|---|\n"
            "| 1 | 悬疑脑洞 | 10 | 94.8万 | 《示例书》 |\n\n"
            "### 新题材信号\n- 规则怪谈持续出现。\n\n"
            "### 新元素提取\n- 新人物设定：求生者。\n\n"
            "### 关键数据洞察\n- 字数区间：150-250 万字。\n\n"
            "### 值得关注的方向\n1. 无限流 x 微惊悚。\n\n"
            "### 一句话\n本期分布支持悬疑脑洞继续被验证。\n\n"
            "## 大盘热度与趋势（L2/L3）\n"
            "- 【L2 全站聚合】穿越仍是全站标签首位（来源：fanqiehub，数据日期 2026-12-20）。\n"
            "- 【L3 外部趋势】女频新书榜逐日趋势覆盖不足，仅作观察。\n" + body_extra)


class FastHttpTests(unittest.TestCase):
    def test_fast_http_skips_detail_requests_and_decodes_rank_page(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from market.collectors import fanqie
        font_map = {"\ue547": "她", "\ue52a": "不", "\ue41e": "是"}
        state = {"rank": {"rankCategoryTypeList": {"female": [{"id": "1139", "name": "古风世情"}]},
                          "book_list": [{"bookId": "123", "bookName": "\ue547\ue52a\ue41e",
                                         "author": "\ue547", "abstract": "\ue547\ue52a\ue41e",
                                         "read_count": "100", "wordNumber": "20000"}]}}
        page = ('<link href="https://lf6-awef.bytetos.com/obj/awesome-font/c/dc027189e0ba4cd.otf">'
                '<script>window.__INITIAL_STATE__=' + json.dumps(state) + ';</script>')
        calls = {"page": 0, "rank": 0}

        def fake_fetch(url, timeout=25):
            if "/page/" in url:
                calls["page"] += 1
                raise AssertionError("fast_http 不应请求详情页")
            calls["rank"] += 1
            return page

        profile = SimpleNamespace(key="fanqie-long", display_name="番茄长篇",
                                  collector_script=FANQIE_LONG.collector_script,
                                  collector_args=("--channel", "0", "--type", "2", "--top", "1"))
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            with patch("market.collectors.fanqie._fetch_text", side_effect=fake_fetch), \
                 patch("market.collectors.fanqie._load_rank_font_map", return_value=font_map):
                result = fanqie.collect_fanqie_facts(profile, root / "work", root / "logs", fast_http=True)
            fact = pathlib.Path(result["fact_files"][0]).read_text(encoding="utf-8")
            self.assertEqual(calls["page"], 0)
            self.assertIn("### #1 她不是", fact)
            self.assertIn("快读模式", fact)
            self.assertIn("**标题来源：** 榜单字体对照表", fact)


class FusionTests(unittest.TestCase):
    def test_analysis_sandbox_hard_blocks_network(self):
        args = analysis_sandbox_args()
        self.assertIn("sandbox_workspace_write.network_access=false", args)
        self.assertNotIn("sandbox_workspace_write.network_access=true", args)
        self.assertIn("web_search=\"disabled\"", args)
        self.assertIn("workspace-write", args)
        # 两份 runner 源码不得再出现 network_access=true
        root = pathlib.Path(__file__).resolve().parents[1]
        for rel in ("worker/market_runner.py", "worker/original_market_runner.py"):
            src = (root / rel).read_text(encoding="utf-8")
            self.assertNotIn("network_access=true", src, rel)

    def test_validate_report_uses_generic_skill_template_shape(self):
        """不强制旧的六节 required_sections；按 skill Phase 4 模板写就通过。"""
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / "report.md"
            path.write_text(_long_report(), encoding="utf-8")
            # 旧六节里的「上升最快作品解析」「读者情绪」没有出现也应通过
            validate_report(path, "fanqie-long")
            validate_report(path)  # 兼容旧调用

    def test_validate_report_rejects_missing_front_matter_or_too_short(self):
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / "report.md"
            path.write_text("## 扫榜结论：番茄\n### 市场概况\n内容太少\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                validate_report(path, "fanqie-long")
            path.write_text(_long_report().split("---\n\n", 1)[1], encoding="utf-8")
            with self.assertRaises(ValueError):
                validate_report(path, "fanqie-long")

    def test_validate_report_requires_third_party_disclaimer_on_first_body_line(self):
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / "report.md"
            good = _long_report()
            path.write_text(good, encoding="utf-8")
            validate_report(path, "fanqie-long")  # 带声明通过
            disclaimer = ("> **数据来源声明**：本报告 L1 事实来自平台官方榜单采集；L2/L3 数据来自第三方榜单/聚合，"
                          "存在不可信风险、权重较低，仅用于补充解释与交叉验证，不参与 L1 结论。\n\n")
            # 声明不在首行（挪到末尾）→ 拒绝
            moved = good.replace(disclaimer, "") + "\n" + disclaimer
            path.write_text(moved, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "第三方"):
                validate_report(path, "fanqie-long")
            # 声明缺失 → 拒绝
            path.write_text(good.replace(disclaimer, ""), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "第三方"):
                validate_report(path, "fanqie-long")

    def test_prompt_carries_l1_aggregate_l2l3_and_snapshot_time(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            fact = root / "番茄男频阅读榜.md"
            fact.write_text("# 番茄 · 男频阅读榜\n## 悬疑脑洞 — 10 本\n", encoding="utf-8")
            agg = root / "扫榜聚合.md"
            agg.write_text("# 扫榜聚合\n", encoding="utf-8")
            digest = root / "hot-sources.md"
            digest.write_text("# 市场风向外部来源事实摘要\n", encoding="utf-8")
            manifest = {
                "status": "ok", "fact_files": [str(fact)], "reused": True,
                "snapshot_collected_at": "2026-12-21T09:00:00+08:00",
                "profile": "fanqie-long", "error": "",
            }
            support = {"digest_path": str(digest), "status": "partial", "ok_count": 23,
                       "total_count": 27,
                       "gaps": [{"source_id": "fanqiehub.trending.dark-horse", "status": "forbidden"}]}
            stats_files = {"summary": str(root / "stats" / "summary.csv"),
                           "category_pivot": str(root / "stats" / "category_pivot.csv")}
            prompt = build_task_prompt(PROMPT_FILE, "2026-12", root / "report.md", root,
                                       "fanqie-long", manifest, aggregate_path=agg, support=support,
                                       stats={"dir": str(root / "stats"), "files": stats_files})
            for needle in (str(fact), str(agg), str(digest), "L2/L3", "snapshot_time",
                           "forbidden", "Phase 4", "大盘热度与趋势", "复用当日快照",
                           stats_files["summary"], stats_files["category_pivot"],
                           "确定性统计 CSV", "不得心算", "数据来源声明", "第三方", "篇幅不设上限"):
                self.assertIn(needle, prompt)
            self.assertNotIn("必须访问的热点源", prompt)
            self.assertNotIn("fanqiehub.com", prompt)
            # 报告结构照 skill 模板：不再列我们旧六节为必需章节
            self.assertNotIn("必需章节：核心结论", prompt)

    def test_prompt_without_support_notes_gap(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            prompt = build_task_prompt(PROMPT_FILE, "2026-12", root / "report.md", root,
                                       "fanqie-short", {"status": "ok", "fact_files": [], "error": ""},
                                       support={"digest_path": "", "status": "unavailable",
                                                "error": "TLS 失败"})
            self.assertIn("L2/L3", prompt)
            self.assertIn("TLS 失败", prompt)

    def test_aggregate_args_by_scope(self):
        self.assertEqual(aggregate_args(FANQIE_LONG), [])
        self.assertEqual(aggregate_args(FANQIE_SHORT), ["--sparse", "10", "--scale", "short"])

    def test_snapshot_l1_roundtrip_and_invalid_not_reused(self):
        with tempfile.TemporaryDirectory() as td:
            report_dir = pathlib.Path(td)
            raw = report_dir / "work" / "raw"
            raw.mkdir(parents=True)
            fact = raw / "番茄男频阅读榜_全题材_20261221.md"
            fact.write_text("# 番茄 · 男频阅读榜\n", encoding="utf-8")
            manifest = {"profile": "fanqie-long", "status": "ok", "fact_files": [str(fact)],
                        "finished_at": "2026-12-21T10:00:00+08:00"}
            when = datetime.datetime(2026, 12, 21)
            snapshot_store.save_l1_snapshot(report_dir, manifest, at=when)
            loaded = snapshot_store.load_l1_snapshot(report_dir, "fanqie-long", at=when)
            self.assertIsNotNone(loaded)
            self.assertEqual(len(loaded["fact_files"]), 1)
            self.assertTrue(pathlib.Path(loaded["fact_files"][0]).is_file())
            # 其它 profile 不命中
            self.assertIsNone(snapshot_store.load_l1_snapshot(report_dir, "fanqie-short", at=when))
            # 换一天不复用
            self.assertIsNone(snapshot_store.load_l1_snapshot(
                report_dir, "fanqie-long", at=datetime.datetime(2026, 12, 22)))
            # 还原进新任务的 raw 目录
            restored = snapshot_store.restore_l1_snapshot(loaded, report_dir / "again" / "raw")
            self.assertTrue(restored["reused"])
            self.assertTrue(pathlib.Path(restored["fact_files"][0]).is_file())
            # 坏快照不算有效
            bad = snapshot_store.day_dir(report_dir, at=when) / snapshot_store.L1_MANIFEST
            data = json.loads(bad.read_text(encoding="utf-8"))
            data["status"] = "failed"
            bad.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            self.assertIsNone(snapshot_store.load_l1_snapshot(report_dir, "fanqie-long", at=when))

    def test_support_snapshot_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            report_dir = pathlib.Path(td)
            work = report_dir / "work"
            (work / "raw").mkdir(parents=True)
            (work / "digests").mkdir(parents=True)
            (work / "raw" / "hub.json").write_text("{}", encoding="utf-8")
            digest = work / "digests" / "hot-sources.md"
            digest.write_text("# 摘要\n", encoding="utf-8")
            manifest = {"schema_version": 1, "status": "partial", "ok_count": 1, "total_count": 2,
                        "digest_file": str(digest), "gaps": [{"source_id": "x", "status": "forbidden"}],
                        "sources": [{"source_id": "hub", "status": "ok", "file": str(work / "raw" / "hub.json")}]}
            (work / "raw" / snapshot_store.SUPPORT_MANIFEST).write_text(
                json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            when = datetime.datetime(2026, 12, 21)
            snapshot_store.save_support_snapshot(report_dir, work, at=when)
            support = snapshot_store.load_support_snapshot(report_dir, at=when)
            self.assertIsNotNone(support)
            self.assertEqual(support["status"], "partial")
            self.assertTrue(pathlib.Path(support["digest_path"]).is_file())
            self.assertIn("摘要", pathlib.Path(support["digest_path"]).read_text(encoding="utf-8"))


class FanoutPromptTests(unittest.TestCase):
    def test_build_shard_prompts_three_regions_and_isolation(self):
        from worker import market_runner as mr
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            male = root / "raw" / "番茄男频阅读榜_全题材_20261222.md"
            female = root / "raw" / "番茄女频阅读榜_全题材_20261222.md"
            male.parent.mkdir(parents=True)
            male.write_text("# 番茄 · 男频阅读榜\n", encoding="utf-8")
            female.write_text("# 番茄 · 女频阅读榜\n", encoding="utf-8")
            stats = {"dir": str(root / "stats"), "files": {
                "summary": str(root / "stats" / "summary.csv"),
                "category_pivot": str(root / "stats" / "category_pivot.csv"),
            }}
            support = {"digest_path": str(root / "hot-sources.md"), "status": "partial",
                       "ok_count": 22, "total_count": 27,
                       "gaps": [{"source_id": "fanqiehub.x", "status": "forbidden"}]}
            manifest = {"status": "ok", "fact_files": [str(male), str(female)], "error": ""}
            shards = mr.build_shard_prompts(
                mr.SHARD_PROMPT_FILE, "2026-12", root, "fanqie-long", manifest,
                aggregate_path=root / "扫榜聚合.md", stats=stats, support=support)
            self.assertEqual([s["name"] for s in shards], ["male", "female", "external"])
            self.assertEqual([s["title"] for s in shards], ["男频", "女频", "外部 L2/L3"])
            male_p = shards[0]["prompt"]
            female_p = shards[1]["prompt"]
            ext_p = shards[2]["prompt"]
            self.assertIn(str(male), male_p)
            self.assertNotIn(str(female), male_p)
            self.assertIn(str(female), female_p)
            self.assertNotIn(str(male), female_p)
            self.assertIn("分区分析稿", male_p)
            self.assertIn("深度优先", male_p)
            self.assertIn("值得关注的方向", male_p)
            self.assertIn("category_pivot.csv", male_p)
            self.assertIn("L2 全站聚合", ext_p)
            self.assertIn("第三方", ext_p)
            self.assertIn("22/27", ext_p)
            self.assertIn("forbidden", ext_p)
            self.assertIn("hot-sources.md", ext_p)
            self.assertNotIn("hot-sources.md", male_p)
            for s in shards:
                self.assertIn(str(root / "analysis" / f"shard_{s['name']}.md"), s["prompt"])

    def test_run_analysis_shards_collects_parallel_outputs(self):
        import io
        from unittest.mock import patch
        from worker import market_runner as mr

        class P:
            pid = 4242
            returncode = 0

            def __init__(self):
                self.stdin = io.StringIO()
                self.stdout = io.StringIO("")
                self.stderr = io.StringIO("")

            def poll(self):
                return 0

        calls = []

        def fake_popen(cmd, **kwargs):
            calls.append(cmd)
            last = cmd[cmd.index("--output-last-message") + 1]
            out = pathlib.Path(last.replace(".last.txt", ".md"))
            out.write_text("# 分区稿\n" + "证据 " * 80, encoding="utf-8")
            return P()

        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            shards = [{
                "name": name, "title": name, "prompt": "x",
                "out_path": str(root / f"{name}.md"), "last_path": str(root / f"{name}.last.txt"),
                "log_path": str(root / f"{name}.jsonl"), "stderr_path": str(root / f"{name}.stderr.log"),
            } for name in ("a", "b", "c")]
            with patch.object(mr.subprocess, "Popen", side_effect=fake_popen):
                res = mr.run_analysis_shards(shards, codex_bin="codex", work_dir=root, report_dir=root,
                                             provider_args=["-m", "m"], env={}, timeout=5)
            self.assertEqual(len(calls), 3)
            self.assertEqual(len(res["files"]), 3)
            self.assertEqual(res["tokens"], 0)
            for out in res["files"]:
                self.assertTrue(pathlib.Path(out).is_file())

    def test_depth_mode_prompt_restores_full_depth(self):
        from worker import market_runner as mr
        stats = {"dir": ".", "files": {"analysis_brief": "analysis_brief.md"}}
        common = [mr.PROMPT_FILE, "2026-12", pathlib.Path("report.md"), pathlib.Path("."),
                  "fanqie-long", {"status": "ok", "fact_files": [], "error": ""}]
        fast = mr.build_task_prompt(*common, stats=stats, depth="fast")
        deep = mr.build_task_prompt(*common, stats=stats, depth="deep")
        self.assertIn("不超过 25–30 次", fast)
        self.assertIn("请**先整读 analysis_brief.md**", fast)
        self.assertNotIn("不超过 25–30 次", deep)
        for needle in ("深度模式", "词云", "4 万字", "120 次", "不得合并省略", "L1 与 L2/L3 冲突对照"):
            self.assertIn(needle, deep)

    def test_main_prompt_with_shards_requires_integration(self):
        from worker import market_runner as mr
        prompt = mr.build_task_prompt(
            mr.PROMPT_FILE, "2026-12", pathlib.Path("report.md"), pathlib.Path("."), "fanqie-long",
            {"status": "ok", "fact_files": [], "error": ""},
            shard_files=[{"title": "男频", "path": "shard_male.md"},
                         {"title": "外部 L2/L3", "path": "shard_external.md"}])
        for needle in ("分区分析稿", "shard_male.md", "shard_external.md", "总编整合", "不超过 30 次"):
            self.assertIn(needle, prompt)
        # 无分区稿时不出现 30 次工具预算
        plain = mr.build_task_prompt(mr.PROMPT_FILE, "2026-12", pathlib.Path("report.md"),
                                     pathlib.Path("."), "fanqie-long",
                                     {"status": "ok", "fact_files": [], "error": ""})
        self.assertNotIn("不超过 30 次", plain)


class RunnerIntegrationTests(unittest.TestCase):
    def test_runner_reuses_same_day_snapshot_on_second_run(self):
        import io
        from unittest.mock import patch
        from worker import market_runner as mr

        calls = {"collect": 0, "aggregate": 0, "support": 0}
        captured_prompts = []

        class Sink:
            def __init__(self):
                self.value = ""

            def write(self, text):
                self.value += text

            def flush(self):
                pass

            def close(self):
                pass

        class FakeProc:
            def __init__(self):
                self.stdin = Sink()
                self.stdout = io.StringIO("")
                self.stderr = io.StringIO("")
                self.returncode = 0

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

        def fake_collect(profile, work_dir, log_dir, on_event=None, on_progress=None,
                         collector_mode="http", rank_workers=None, cancel_event=None, fast_http=None):
            calls["collect"] += 1
            raw = pathlib.Path(work_dir) / "raw"
            raw.mkdir(parents=True, exist_ok=True)
            fact = raw / "番茄男频阅读榜_全题材_20261221.md"
            fact.write_text("# 番茄 · 男频阅读榜\n\n- 频道参数：channel=1，type=2\n\n## 悬疑脑洞 — 1 本\n\n"
                            "### #1 示例书\n*作者甲 · 悬疑脑洞 · 连载中 · 12万 在读 · 30万字*\n**bookId：** 1\n",
                            encoding="utf-8")
            manifest = {"schema_version": 3, "profile": profile.key, "status": "ok", "error": "",
                        "fact_files": [str(fact)], "finished_at": "2026-12-21T10:00:00+08:00"}
            (raw / "collection-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            return manifest

        def fake_aggregate(profile, fact_files, out_path, **kwargs):
            calls["aggregate"] += 1
            out = pathlib.Path(out_path)
            out.write_text("# 扫榜聚合\n\n- 番茄 10 本\n", encoding="utf-8")
            return out

        def fake_hot_collect(work_dir, on_event=None, cancel_event=None):
            calls["support"] += 1
            manifest = {"schema_version": 1, "status": "partial", "ok_count": 23, "total_count": 27,
                        "gaps": [{"source_id": "fanqiehub.trending.dark-horse", "status": "forbidden"}],
                        "sources": [], "fact_files": []}
            raw = pathlib.Path(work_dir) / "raw"
            raw.mkdir(parents=True, exist_ok=True)
            (raw / snapshot_store.SUPPORT_MANIFEST).write_text(
                json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            return {"manifest": manifest, "payloads": {}, "results": []}

        def fake_digest(work_dir, payloads, manifest):
            path = pathlib.Path(work_dir) / "digests" / "hot-sources.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# 市场风向外部来源事实摘要\n", encoding="utf-8")
            manifest["digest_file"] = str(path)
            # 真实 write_digest 会把 digest_file 回写清单
            (pathlib.Path(work_dir) / "raw" / snapshot_store.SUPPORT_MANIFEST).write_text(
                json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            return path

        def fake_popen(cmd, **kwargs):
            workdir = pathlib.Path(cmd[cmd.index("-C") + 1])
            date_text = workdir.parent.name
            profile_key = workdir.name
            report_dir = workdir.parents[2]
            staged = workdir / "output" / f"{get_profile(profile_key).report_prefix}_{date_text}.md"
            staged.parent.mkdir(parents=True, exist_ok=True)
            staged.write_text(_long_report(), encoding="utf-8")
            proc = FakeProc()
            captured_prompts.append(proc.stdin)  # 写入在线程里，稍后读取
            return proc

        model_config = {"BASEURL": "https://example.invalid/v1", "APIKEY": "test-key",
                        "MODELNAME": "test-model", "MODELS": [{"name": "test-model"}],
                        "USE_LOCAL_CODEX": False}
        with tempfile.TemporaryDirectory() as td:
            report_dir = pathlib.Path(td)
            runner = mr.MarketRunner(report_dir=report_dir)
            with patch.dict("os.environ", {"MARKET_ANALYSIS_FANOUT": "0"}), \
                 patch.object(mr, "collect_fanqie_facts", side_effect=fake_collect), \
                 patch.object(mr, "run_rank_aggregate", side_effect=fake_aggregate), \
                 patch.object(mr, "collect_hot_sources", side_effect=fake_hot_collect), \
                 patch.object(mr, "write_digest", side_effect=fake_digest), \
                 patch.object(mr, "require_model_config", return_value=model_config), \
                 patch.object(mr.subprocess, "Popen", side_effect=fake_popen):
                first = runner.run({"date": "2026-12", "profile": "fanqie-long"})
                self.assertTrue(pathlib.Path(first["report_path"]).is_file())
                self.assertEqual(calls, {"collect": 1, "aggregate": 1, "support": 1})
                day = snapshot_store.day_dir(report_dir)
                self.assertTrue((day / snapshot_store.L1_MANIFEST).is_file())
                self.assertTrue((day / snapshot_store.SUPPORT_MANIFEST).is_file())
                self.assertTrue((day / "扫榜聚合.md").is_file())
                self.assertTrue((pathlib.Path(first["stats_dir"]) / "summary.csv").is_file())
                self.assertTrue((pathlib.Path(first["stats_dir"]) / "category_pivot.csv").is_file())

                second = runner.run({"date": "2026-12", "profile": "fanqie-long"})
                self.assertTrue(pathlib.Path(second["report_path"]).is_file())
                # 第二次同日：不重采、不重聚合、不重采 L2/L3
                self.assertEqual(calls, {"collect": 1, "aggregate": 1, "support": 1})
                self.assertTrue(second.get("l1_reused"))
                self.assertEqual(second.get("support_status"), "partial")
                import time as _time
                _time.sleep(0.5)  # 等写入提示词线程完成
                prompt_text = "".join(sink.value for sink in captured_prompts[-1:])
                self.assertIn("复用当日快照", prompt_text)
                self.assertIn("snapshot_time", prompt_text)
                self.assertIn("forbidden", prompt_text)


if __name__ == "__main__":
    unittest.main()
