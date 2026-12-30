from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from market.cancellation import JobCancelled
from market.profiles import get_profile
from pipeline.errors import ConflictError, NotFoundError, ValidationError
from pipeline.market_workbench import MarketWorkbenchService
from pipeline.store import PipelineStore, now
from worker.market_runner import user_log_path_for


class FakeRunner:
    """测试执行器：写报告、发事件、可选阻塞/失败/取消。"""

    def __init__(self, report_dir, *, block=None, fail=None, secret_event=False):
        self.report_dir = Path(report_dir)
        self.block = block
        self.fail = fail
        self.secret_event = secret_event
        self.jobs = []

    def run(self, job, on_event=None):
        self.jobs.append(job)
        if on_event:
            on_event("开始生成", phase="analyze", source="fake")
            on_event(
                "采集进度",
                source="collector",
                board="male-read",
                progress={"status": "running", "categories_done": 1},
            )
            if self.secret_event:
                on_event("api_key=sk-secret123456")
        if self.block is not None:
            self.block.wait(5)
        cancel_event = job.get("cancel_event")
        if cancel_event is not None and cancel_event.is_set():
            raise JobCancelled("用户已终止任务")
        if self.fail:
            raise RuntimeError(self.fail)
        date = job.get("date")
        if job.get("module") == "platform":
            prefix = get_profile(job.get("profile")).report_prefix
        else:
            prefix = "番茄小说热点风向报告"
        path = self.report_dir / f"{prefix}_{date}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# 报告 {date}\n\n内容", encoding="utf-8")
        if on_event:
            on_event("报告完成", phase="publish")
        return {
            "exit_code": 0,
            "report_path": str(path),
            "session_id": "fake-session",
            "tokens": 123,
            "log_path": job.get("log_path"),
            "stderr_path": job.get("stderr_path"),
        }


class MarketWorkbenchServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.store = PipelineStore(self.base / "pipeline.db")
        self.market_dir = self.base / "风向报告"
        self.platform_dir = self.base / "平台雷达"
        self.market_dir.mkdir()
        self.platform_dir.mkdir()
        self.factory_calls = []
        self.service = None

    def tearDown(self):
        self.tmp.cleanup()

    def make_service(self, runner=None, **kwargs):
        def factory(kind, job):
            self.factory_calls.append((kind, job))
            return runner or FakeRunner(
                self.market_dir if kind == "market" else self.platform_dir
            )

        self.service = MarketWorkbenchService(
            self.store,
            market_report_dir=self.market_dir,
            platform_report_dir=self.platform_dir,
            runner_factory=factory,
            **kwargs,
        )
        return self.service

    def wait_for(self, job_id, statuses, service=None, timeout=5.0):
        service = service or self.service
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            last = service.get_job(job_id)
            if last["status"] in statuses:
                return last
            time.sleep(0.01)
        self.fail(f"任务 {job_id} 未进入 {statuses}，最后状态：{last}")

    # ---- 启动/执行/读取 ----

    def test_start_job_runs_fake_runner_and_records_events(self):
        service = self.make_service()
        job = service.start_job("market", request_id="req-1", date="2026-09")
        self.assertEqual(job["status"], "queued")
        self.assertEqual(job["kind"], "market")
        self.assertEqual(job["profile"], "original-market")
        self.assertEqual(job["collector_mode"], "http")
        self.assertEqual(job["rank_workers"], 1)
        self.assertEqual(job["analysis_depth"], "fast")
        self.assertEqual(job["requested_date"], "2026-09")

        done = self.wait_for(job["id"], {"done", "failed"})
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["phase"], "done")
        self.assertEqual(done["session_id"], "fake-session")
        self.assertEqual(done["tokens"], 123)
        self.assertTrue(Path(done["report_path"]).is_file())
        self.assertTrue(done["started_at"])
        self.assertTrue(done["finished_at"])
        self.assertTrue(done["full_log_dir"])
        self.assertTrue(done["events"])
        self.assertEqual(done["events"][0]["text"], "开始生成")
        self.assertEqual(done["board_progress"]["male-read"]["categories_done"], 1)
        self.assertEqual(done["board_progress"]["male-read"]["status"], "running")

        log = user_log_path_for(Path(done["report_path"]))
        self.assertTrue(log.is_file())
        self.assertIn("执行结果：成功", log.read_text(encoding="utf-8"))

        jobs = service.list_jobs("market")
        self.assertEqual([item["id"] for item in jobs], [job["id"]])
        self.assertEqual(jobs[0]["events"], done["events"])
        self.assertEqual(jobs[0]["board_progress"], done["board_progress"])
        self.assertEqual(service.get_job(job["id"])["id"], job["id"])

    def test_start_job_is_idempotent_by_request_id(self):
        service = self.make_service()
        first = service.start_job("market", request_id="req-1", date="2026-09")
        second = service.start_job("market", request_id="req-1", date="2026-09")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(service.list_jobs()), 1)
        self.wait_for(first["id"], {"done"})
        with self.assertRaises(ConflictError):
            service.start_job("market", request_id="req-1", date="2026-10")

    def test_start_job_rejects_active_job(self):
        block = threading.Event()
        self.addCleanup(block.set)
        service = self.make_service(runner=FakeRunner(self.market_dir, block=block))
        first = service.start_job("market", request_id="req-1", date="2026-09")
        self.wait_for(first["id"], {"running"})
        with self.assertRaises(ConflictError):
            service.start_job("market", request_id="req-2", date="2026-09")
        block.set()
        self.wait_for(first["id"], {"done"})

    def test_cancel_running_job_marks_cancelling_then_cancelled(self):
        block = threading.Event()
        self.addCleanup(block.set)
        service = self.make_service(runner=FakeRunner(self.market_dir, block=block))
        job = service.start_job("market", request_id="req-1", date="2026-09")
        self.wait_for(job["id"], {"running"})
        cancelling = service.cancel_job(job["id"])
        self.assertEqual(cancelling["status"], "cancelling")
        block.set()
        final = self.wait_for(job["id"], {"cancelled", "failed", "done"})
        self.assertEqual(final["status"], "cancelled")
        self.assertEqual(final["phase"], "cancelled")
        self.assertIn("终止", final["error"])

    def test_cancel_running_job_without_local_event_marks_cancelling(self):
        service = self.make_service()
        with self.store.transaction(immediate=True) as db:
            cursor = db.execute(
                "INSERT INTO market_jobs(kind,status,phase,profile,requested_date,request_id,"
                "created_at,updated_at) VALUES('market','running','analyze','original-market',"
                "'2026-09','req-running',?,?)",
                (now(), now()),
            )
            job_id = int(cursor.lastrowid)
        result = service.cancel_job(job_id)
        self.assertEqual(result["status"], "cancelling")

    def test_cancel_queued_job_marks_cancelled_without_running(self):
        service = self.make_service()
        with self.store.transaction(immediate=True) as db:
            cursor = db.execute(
                "INSERT INTO market_jobs(kind,status,phase,profile,requested_date,request_id,"
                "created_at,updated_at) VALUES('market','queued','queued','original-market',"
                "'2026-09','req-queued',?,?)",
                (now(), now()),
            )
            job_id = int(cursor.lastrowid)
        result = service.cancel_job(job_id)
        self.assertEqual(result["status"], "cancelled")
        self.assertIn("排队", result["error"])
        self.assertEqual(self.factory_calls, [])

    def test_cancel_terminal_job_returns_current(self):
        service = self.make_service()
        job = service.start_job("market", request_id="req-1", date="2026-09")
        done = self.wait_for(job["id"], {"done"})
        result = service.cancel_job(job["id"])
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["id"], done["id"])

    def test_failed_runner_marks_job_failed_with_error(self):
        service = self.make_service(runner=FakeRunner(self.market_dir, fail="boom"))
        job = service.start_job("market", request_id="req-1", date="2026-09")
        final = self.wait_for(job["id"], {"failed"})
        self.assertEqual(final["status"], "failed")
        self.assertEqual(final["phase"], "failed")
        self.assertIn("boom", final["error"])
        self.assertTrue(final["finished_at"])

    def test_events_and_errors_redact_api_keys(self):
        service = self.make_service(
            runner=FakeRunner(
                self.market_dir,
                fail="api_key=sk-secret123456",
                secret_event=True,
            )
        )
        job = service.start_job("market", request_id="req-1", date="2026-09")
        final = self.wait_for(job["id"], {"failed"})
        self.assertNotIn("sk-secret123456", final["error"])
        self.assertNotIn("sk-secret123456", json.dumps(final["events"], ensure_ascii=False))
        self.assertIn("[REDACTED]", final["error"])

    # ---- 校验与参数 ----

    def test_start_job_validates_inputs(self):
        service = self.make_service()
        with self.assertRaises(ValidationError):
            service.start_job("bogus", request_id="r")
        with self.assertRaises(ValidationError):
            service.start_job("market", request_id="")
        with self.assertRaises(ValidationError):
            service.start_job("market", request_id="   ")
        with self.assertRaises(ValidationError):
            service.start_job("market", request_id="r", date="2026/09")
        with self.assertRaises(ValidationError):
            service.start_job("market", request_id="r", date="2026-13")
        with self.assertRaises(ValidationError):
            service.start_job("platform", request_id="r", profile="nope")
        with self.assertRaises(ValidationError):
            service.start_job("platform", request_id="r", collector_mode="browser")
        with self.assertRaises(ValidationError):
            service.start_job("platform", request_id="r", rank_workers=3)
        with self.assertRaises(ValidationError):
            service.start_job("platform", request_id="r", rank_workers=True)
        with self.assertRaises(ValidationError):
            service.start_job("platform", request_id="r", analysis_depth="slow")
        self.assertEqual(service.list_jobs(), [])

    def test_market_job_forces_safe_defaults(self):
        service = self.make_service()
        job = service.start_job(
            "market",
            request_id="req-1",
            date="2026-09",
            collector_mode="headed",
            rank_workers=4,
            analysis_depth="deep",
        )
        self.assertEqual(job["collector_mode"], "http")
        self.assertEqual(job["rank_workers"], 1)
        self.assertEqual(job["analysis_depth"], "fast")
        self.wait_for(job["id"], {"done"})

    def test_platform_job_uses_profile_and_factory(self):
        service = self.make_service()
        job = service.start_job(
            "platform",
            request_id="req-p",
            date="2026-09",
            profile="fanqie-short",
            collector_mode="headed",
            rank_workers=2,
            analysis_depth="deep",
        )
        self.assertEqual(job["profile"], "fanqie-short")
        self.assertEqual(job["collector_mode"], "headed")
        self.assertEqual(job["rank_workers"], 2)
        self.assertEqual(job["analysis_depth"], "deep")
        final = self.wait_for(job["id"], {"done"})
        self.assertEqual(final["status"], "done")
        self.assertEqual(self.factory_calls[-1][0], "platform")
        self.assertEqual(self.factory_calls[-1][1]["module"], "platform")
        self.assertEqual(self.factory_calls[-1][1]["profile"], "fanqie-short")

    def test_runner_factory_receives_job_contract(self):
        captured = {}

        def factory(kind, job):
            captured["kind"] = kind
            captured["job"] = job
            return FakeRunner(self.market_dir)

        service = MarketWorkbenchService(
            self.store,
            market_report_dir=self.market_dir,
            platform_report_dir=self.platform_dir,
            runner_factory=factory,
        )
        job = service.start_job("market", request_id="req-f", date="2026-09")
        self.wait_for(job["id"], {"done"}, service=service)
        self.assertEqual(captured["kind"], "market")
        for key in (
            "id",
            "date",
            "profile",
            "module",
            "collector_mode",
            "rank_workers",
            "analysis_depth",
            "cancel_event",
            "task_content",
            "log_path",
            "stderr_path",
        ):
            self.assertIn(key, captured["job"])
        self.assertEqual(captured["job"]["date"], "2026-09")
        self.assertEqual(captured["job"]["module"], "market")
        self.assertEqual(captured["job"]["profile"], "original-market")
        self.assertIsNotNone(captured["job"]["cancel_event"])
        self.assertTrue(captured["job"]["task_content"])

    def test_list_jobs_filters_by_kind_and_limit(self):
        service = self.make_service()
        with self.store.transaction(immediate=True) as db:
            for kind, request_id in (
                ("market", "r1"),
                ("platform", "r2"),
                ("market", "r3"),
            ):
                db.execute(
                    "INSERT INTO market_jobs(kind,status,phase,profile,requested_date,request_id,"
                    "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                    (kind, "done", "done", "original-market", "2026-09", request_id, now(), now()),
                )
        self.assertEqual(len(service.list_jobs()), 3)
        self.assertEqual(len(service.list_jobs("market")), 2)
        self.assertEqual(len(service.list_jobs("platform")), 1)
        self.assertEqual(len(service.list_jobs(limit=1)), 1)
        self.assertEqual(service.list_jobs(limit=1)[0]["request_id"], "r3")
        with self.assertRaises(ValidationError):
            service.list_jobs("bogus")
        with self.assertRaises(ValidationError):
            service.list_jobs(limit=0)

    def test_get_job_not_found(self):
        service = self.make_service()
        with self.assertRaises(NotFoundError):
            service.get_job(999999)
        with self.assertRaises(NotFoundError):
            service.get_job("not-an-id")

    # ---- 报告只读列表 ----

    def test_list_reports_market_dedupes_prefers_market_dir_and_reads_log(self):
        root = self.base / "novels"
        project = root / "project"
        project.mkdir(parents=True)
        market_dir = root / "风向报告"
        market_dir.mkdir()
        legacy = root / "番茄小说热点风向报告_2026-08.md"
        legacy.write_text("# 旧报告\n\n旧内容", encoding="utf-8")
        preferred = market_dir / "番茄小说热点风向报告_2026-08.md"
        preferred.write_text("# 新报告\n\n新内容", encoding="utf-8")
        other = market_dir / "番茄小说热点风向报告_2026-09.md"
        other.write_text("# 九月报告\n\n九月内容", encoding="utf-8")
        log = user_log_path_for(preferred)
        log.parent.mkdir(parents=True)
        log.write_text("# 生成记录\n\n- 执行结果：成功\n", encoding="utf-8")
        with patch("pipeline.market_workbench.ROOT", project):
            service = MarketWorkbenchService(
                self.store,
                market_report_dir=market_dir,
                platform_report_dir=root / "平台雷达",
            )
            reports = service.list_reports("market")
        self.assertEqual([item["date"] for item in reports], ["2026-09", "2026-08"])
        august = next(item for item in reports if item["date"] == "2026-08")
        self.assertEqual(august["path"], str(preferred))
        self.assertEqual(august["title"], "番茄小说热点风向报告 · 2026-08")
        self.assertEqual(august["kind"], "market")
        self.assertEqual(august["profile"], "original-market")
        self.assertEqual(august["scope"], "general")
        self.assertEqual(len(august["id"]), 64)
        self.assertEqual(len(august["sha256"]), 64)
        self.assertEqual(august["size"], preferred.stat().st_size)
        self.assertIn("新内容", august["content"])
        self.assertIn("执行结果：成功", august["log_content"])
        self.assertTrue(august["modified_at"])

    def test_list_reports_platform_dedupes_by_profile_and_date(self):
        root = self.base / "novels"
        project = root / "project"
        project.mkdir(parents=True)
        market_dir = root / "风向报告"
        market_dir.mkdir()
        platform_dir = root / "平台雷达"
        platform_dir.mkdir()
        legacy = market_dir / "番茄长篇市场风向报告_2026-09.md"
        legacy.write_text("# 旧长篇", encoding="utf-8")
        preferred = platform_dir / "番茄长篇市场风向报告_2026-09.md"
        preferred.write_text("# 新长篇", encoding="utf-8")
        short = platform_dir / "番茄短篇市场风向报告_2026-09.md"
        short.write_text("# 短篇", encoding="utf-8")
        with patch("pipeline.market_workbench.ROOT", project):
            service = MarketWorkbenchService(
                self.store,
                market_report_dir=market_dir,
                platform_report_dir=platform_dir,
            )
            reports = service.list_reports("platform")
        self.assertEqual(len(reports), 2)
        self.assertEqual({item["profile"] for item in reports}, {"fanqie-long", "fanqie-short"})
        long_report = next(item for item in reports if item["profile"] == "fanqie-long")
        self.assertEqual(long_report["path"], str(preferred))
        self.assertEqual(long_report["title"], "番茄长篇平台雷达 · 2026-09")
        self.assertEqual(long_report["scope"], "long")
        self.assertEqual(long_report["kind"], "platform")

    def test_list_reports_rejects_unknown_kind(self):
        service = self.make_service()
        with self.assertRaises(ValidationError):
            service.list_reports("bogus")

    # ---- 资源检查 ----

    def test_resources_uses_snapshot_and_assess(self):
        service = self.make_service()
        healthy = {
            "available_gb": 8.0,
            "commit_headroom_gb": 8.0,
            "cpu_percent": 10.0,
            "disk_free_gb": 20.0,
            "total_gb": 16.0,
            "sampled_at": 1.0,
        }
        with patch(
            "pipeline.market_workbench.resource_snapshot", return_value=healthy
        ) as snapshot:
            result = service.resources(workers=2, mode="http")
        snapshot.assert_called_once_with(service.platform_report_dir)
        self.assertTrue(result["ready"])
        self.assertEqual(result["reasons"], [])
        self.assertEqual(result["snapshot"], healthy)

        low = {
            "available_gb": 1.0,
            "commit_headroom_gb": 1.0,
            "cpu_percent": 90.0,
            "disk_free_gb": 1.0,
            "total_gb": 8.0,
            "sampled_at": 1.0,
        }
        with patch("pipeline.market_workbench.resource_snapshot", return_value=low):
            result = service.resources(workers=4, mode="http")
        self.assertFalse(result["ready"])
        self.assertTrue(result["reasons"])

    def test_resources_snapshot_failure_is_not_ready(self):
        service = self.make_service()
        with patch(
            "pipeline.market_workbench.resource_snapshot",
            side_effect=RuntimeError("资源检查不可用"),
        ):
            result = service.resources()
        self.assertFalse(result["ready"])
        self.assertIn("资源检查不可用", result["reasons"][0])

    # ---- 中断恢复 ----

    def test_recover_interrupted_marks_active_jobs_failed(self):
        service = self.make_service()
        with self.store.transaction(immediate=True) as db:
            for status in ("queued", "running", "cancelling"):
                db.execute(
                    "INSERT INTO market_jobs(kind,status,phase,profile,requested_date,request_id,"
                    "created_at,updated_at) VALUES('market',?,?,'original-market','2026-09',?,?,?)",
                    (status, status, f"req-{status}", now(), now()),
                )
        self.assertEqual(service.recover_interrupted(), 3)
        for job in service.list_jobs():
            self.assertEqual(job["status"], "failed")
            self.assertIn("服务进程已中断", job["error"])

    def test_init_recovers_interrupted_jobs(self):
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "INSERT INTO market_jobs(kind,status,phase,profile,requested_date,request_id,"
                "created_at,updated_at) VALUES('market','running','collect','original-market',"
                "'2026-09','req-old',?,?)",
                (now(), now()),
            )
        service = self.make_service()
        job = service.list_jobs()[0]
        self.assertEqual(job["status"], "failed")
        self.assertIn("服务进程已中断", job["error"])

    # ---- 配置与 runner 选择 ----

    def test_profiles_returns_market_profile_options(self):
        service = self.make_service()
        options = service.profiles()
        self.assertEqual({item["key"] for item in options}, {"fanqie-long", "fanqie-short"})

    def test_mock_runner_env_uses_mock_runners(self):
        service = MarketWorkbenchService(
            self.store,
            market_report_dir=self.market_dir,
            platform_report_dir=self.platform_dir,
        )
        with patch.dict(os.environ, {"MARKET_RUNNER": "mock"}):
            market_job = service.start_job("market", request_id="req-mock", date="2026-09")
            market_final = self.wait_for(market_job["id"], {"done", "failed"}, service=service)
            platform_job = service.start_job(
                "platform", request_id="req-mock-p", date="2026-09", profile="fanqie-long"
            )
            platform_final = self.wait_for(
                platform_job["id"], {"done", "failed"}, service=service
            )
        self.assertEqual(market_final["status"], "done")
        self.assertTrue(Path(market_final["report_path"]).is_file())
        self.assertEqual(platform_final["status"], "done")
        self.assertTrue(Path(platform_final["report_path"]).is_file())

    def test_real_runner_requires_codex_runtime(self):
        service = MarketWorkbenchService(
            self.store,
            market_report_dir=self.market_dir,
            platform_report_dir=self.platform_dir,
        )
        with patch.dict(os.environ, {"MARKET_RUNNER": ""}), patch(
            "pipeline.market_workbench.load_codex_runtime",
            side_effect=ValidationError("未找到项目模型配置"),
        ):
            job = service.start_job("market", request_id="req-real", date="2026-09")
            final = self.wait_for(job["id"], {"failed"}, service=service)
        self.assertEqual(final["status"], "failed")
        self.assertIn("未找到项目模型配置", final["error"])


if __name__ == "__main__":
    unittest.main()
