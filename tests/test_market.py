# -*- coding: utf-8 -*-
import os
import pathlib
import tempfile
import time
import unittest

import orchestrator.server as server
from worker.market_runner import MockMarketRunner, validate_report


class MarketTests(unittest.TestCase):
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
                self.assertTrue(pathlib.Path(job["report_path"]).exists())
            finally:
                server.DB = old_db
                server.MARKET_REPORT_DIR = old_dir
                if old_env is None:
                    os.environ.pop("MARKET_RUNNER", None)
                else:
                    os.environ["MARKET_RUNNER"] = old_env


    def test_market_prompt_template_is_bundled_and_complete(self):
        from worker.market_runner import PROMPT_FILE, SOURCES, build_task_prompt
        self.assertTrue(PROMPT_FILE.exists())
        prompt = build_task_prompt(PROMPT_FILE, "2026-09", pathlib.Path("report.md"))
        for source in SOURCES:
            self.assertIn(source, prompt)
        self.assertIn("上升最快作品解析", prompt)
        self.assertIn("raw/", prompt)
        self.assertIn("scripts/", prompt)
        self.assertIn("digests/", prompt)
        self.assertIn("不得在报告根目录新建任何脚本", prompt)

    def test_codex_activity_parses_jsonl_events(self):
        from worker.market_runner import codex_activity
        self.assertEqual(codex_activity({"type": "thread.started", "thread_id": "abc"}), "会话已建立:abc")
        self.assertEqual(codex_activity({"type": "item.started", "item": {"type": "web_search"}}), "正在执行:web_search")
        self.assertEqual(codex_activity({"type": "turn.completed", "usage": {"total_tokens": 42}}), "回合完成,tokens:42")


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
