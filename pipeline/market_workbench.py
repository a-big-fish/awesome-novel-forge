"""新流水线内的市场工作台：报告只读列表、任务队列、取消与资源检查。

本模块是旧市场工作台（`orchestrator/server.py` + 8642 服务）的原生替代：
- 报告只读扫描 `风向报告` / `平台雷达`，不调用旧服务；
- 任务状态落在 `market_jobs`（迁移 016），执行仍复用现有
  `worker.market_runner` / `worker.original_market_runner`，不修改它们；
- 真实执行前调用 `pipeline.codex_runtime.load_codex_runtime()` fail-closed，
  密钥只经子进程环境传递，不进入数据库、事件或日志。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from market.cancellation import JobCancelled
from market.profiles import PROFILES, get_profile, profile_options
from market.resources import assess as assess_resources
from market.resources import snapshot as resource_snapshot
from worker.market_runner import (
    MarketRunner,
    MockMarketRunner,
    user_log_path_for,
    write_user_log,
)
from worker.original_market_runner import (
    TASK_CONTENT as ORIGINAL_MARKET_TASK,
    MockOriginalMarketRunner,
    OriginalMarketRunner,
)

from .codex_runtime import load_codex_runtime
from .errors import ConflictError, NotFoundError, ValidationError
from .observability import redact
from .store import ROOT, TZ, PipelineStore, canonical_json, now

KINDS = ("market", "platform")
COLLECTOR_MODES = ("http", "headed")
RANK_WORKERS = (1, 2, 4)
ANALYSIS_DEPTHS = ("fast", "deep")
ACTIVE_STATUSES = ("queued", "running", "cancelling")
TERMINAL_STATUSES = ("done", "failed", "cancelled")
MARKET_REPORT_PREFIX = "番茄小说热点风向报告"
CONTENT_LIMIT = 300_000
EVENT_LIMIT = 50
COMMAND_START = "market_job.start"
INTERRUPTED_MESSAGE = "服务进程已中断，任务未完成；请重新生成报告"


def _report_date(path: Path) -> str:
    match = re.search(r"(\d{4}-\d{2})", path.stem)
    return match.group(1) if match else "未知"


class MarketWorkbenchService:
    """市场工作台服务；同一时刻只允许一个活动任务（与旧工作台一致）。"""

    def __init__(
        self,
        store: PipelineStore,
        *,
        market_report_dir: Path | str | None = None,
        platform_report_dir: Path | str | None = None,
        runner_factory: Any = None,
        logger: Any = None,
        perf: Any = None,
    ):
        self.store = store
        self.market_report_dir = Path(
            market_report_dir
            or os.environ.get("MARKET_REPORT_DIR")
            or ROOT.parent / "风向报告"
        ).resolve()
        self.platform_report_dir = Path(
            platform_report_dir
            or os.environ.get("PLATFORM_REPORT_DIR")
            or ROOT.parent / "平台雷达"
        ).resolve()
        self.runner_factory = runner_factory
        self.logger = logger
        self.perf = perf
        self._lock = threading.RLock()
        self._cancel_events: dict[int, threading.Event] = {}
        self.recover_interrupted()

    # ---- 配置与报告只读列表 ----

    def profiles(self) -> list[dict[str, Any]]:
        return profile_options()

    def list_reports(self, kind: str) -> list[dict[str, Any]]:
        if kind not in KINDS:
            raise ValidationError("报告类型须为 market 或 platform")
        if kind == "market":
            selected: dict[str, Path] = {}
            for base in (self.market_report_dir, ROOT.parent):
                if not base.is_dir():
                    continue
                for path in base.glob(f"{MARKET_REPORT_PREFIX}_*.md"):
                    date = _report_date(path)
                    if date not in selected or path.parent == self.market_report_dir:
                        selected[date] = path
            items = [
                self._report_dict(
                    path,
                    kind="market",
                    date=date,
                    profile="original-market",
                    scope="general",
                    title=f"{MARKET_REPORT_PREFIX} · {date}",
                )
                for date, path in selected.items()
            ]
        else:
            selected_platform: dict[tuple[str, str], tuple[Path, Any, str]] = {}
            for base in (self.platform_report_dir, self.market_report_dir):
                if not base.is_dir():
                    continue
                for profile in PROFILES.values():
                    for path in base.glob(f"{profile.report_prefix}_*.md"):
                        date = _report_date(path)
                        key = (profile.key, date)
                        if key not in selected_platform or path.parent == self.platform_report_dir:
                            selected_platform[key] = (path, profile, date)
            items = [
                self._report_dict(
                    path,
                    kind="platform",
                    date=date,
                    profile=profile.key,
                    scope=profile.scope,
                    title=f"{profile.display_name}平台雷达 · {date}",
                )
                for path, profile, date in selected_platform.values()
            ]
        return sorted(items, key=lambda item: (item["date"], item["path"]), reverse=True)

    def _report_dict(
        self,
        path: Path,
        *,
        kind: str,
        date: str,
        profile: str,
        scope: str,
        title: str,
    ) -> dict[str, Any]:
        raw = path.read_bytes()
        text = raw.decode("utf-8", errors="replace")
        log_path = user_log_path_for(path)
        log_content = ""
        if log_path.is_file():
            try:
                log_content = log_path.read_text(encoding="utf-8", errors="replace")[:CONTENT_LIMIT]
            except OSError:
                log_content = ""
        return {
            "id": hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest(),
            "title": title,
            "kind": kind,
            "date": date,
            "profile": profile,
            "scope": scope,
            "path": str(path),
            "size": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "content": text[:CONTENT_LIMIT],
            "log_path": str(log_path),
            "log_content": log_content,
            "modified_at": datetime.fromtimestamp(path.stat().st_mtime)
            .astimezone()
            .isoformat(timespec="seconds"),
        }

    # ---- 任务读取 ----

    def list_jobs(self, kind: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        if kind is not None and kind not in KINDS:
            raise ValidationError("任务类型须为 market 或 platform")
        if type(limit) is not int or not (1 <= limit <= 100):
            raise ValidationError("limit 须为 1–100 的整数")
        sql = "SELECT * FROM market_jobs"
        args: list[Any] = []
        if kind is not None:
            sql += " WHERE kind=?"
            args.append(kind)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        with self.store.transaction() as db:
            rows = [dict(row) for row in db.execute(sql, args)]
        return [self._job_dict(row) for row in rows]

    def get_job(self, job_id: Any) -> dict[str, Any]:
        row = self._job_row(job_id)
        if row is None:
            raise NotFoundError(f"任务不存在：{job_id}")
        return self._job_dict(row)

    def _job_row(self, job_id: Any) -> dict[str, Any] | None:
        try:
            identifier = int(job_id)
        except (TypeError, ValueError):
            return None
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM market_jobs WHERE id=?", (identifier,)).fetchone()
        return dict(row) if row is not None else None

    @staticmethod
    def _job_dict(row: dict[str, Any]) -> dict[str, Any]:
        value = dict(row)
        try:
            value["events"] = json.loads(value.pop("events_json") or "[]")
        except (TypeError, ValueError):
            value["events"] = []
        try:
            value["board_progress"] = json.loads(value.pop("board_progress_json") or "{}")
        except (TypeError, ValueError):
            value["board_progress"] = {}
        return value

    # ---- 启动/取消 ----

    def start_job(
        self,
        kind: str,
        *,
        request_id: str,
        date: str | None = None,
        profile: str | None = None,
        collector_mode: str = "http",
        rank_workers: int = 2,
        analysis_depth: str = "fast",
    ) -> dict[str, Any]:
        if kind not in KINDS:
            raise ValidationError("任务类型须为 market 或 platform")
        request_id = (request_id or "").strip() if isinstance(request_id, str) else ""
        if not request_id:
            raise ValidationError("request_id 不能为空")
        if date is None:
            date_text = datetime.now(TZ).strftime("%Y-%m")
        elif isinstance(date, str):
            date_text = date.strip()
        else:
            raise ValidationError("日期格式应为 YYYY-MM")
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", date_text):
            raise ValidationError("日期格式应为 YYYY-MM")
        if collector_mode not in COLLECTOR_MODES:
            raise ValidationError("采集模式须为 http 或 headed")
        if type(rank_workers) is not int or rank_workers not in RANK_WORKERS:
            raise ValidationError("并行采集数必须为 1、2 或 4")
        if analysis_depth not in ANALYSIS_DEPTHS:
            raise ValidationError("分析档位须为 fast 或 deep")
        if kind == "market":
            profile_value = "original-market"
            collector_mode = "http"
            rank_workers = 1
            analysis_depth = "fast"
        else:
            try:
                profile_value = get_profile(profile).key
            except ValueError as exc:
                raise ValidationError(str(exc)) from exc
        payload = {
            "kind": kind,
            "date": date_text,
            "profile": profile_value,
            "collector_mode": collector_mode,
            "rank_workers": rank_workers,
            "analysis_depth": analysis_depth,
        }
        cached = self.store.run_command(request_id, COMMAND_START, payload)
        if cached is not None:
            return cached
        timestamp = now()
        try:
            with self.store.transaction(immediate=True) as db:
                active = db.execute(
                    "SELECT id FROM market_jobs WHERE status IN ('queued','running','cancelling') LIMIT 1"
                ).fetchone()
                if active is not None:
                    raise ConflictError("已有报告任务在运行")
                cursor = db.execute(
                    "INSERT INTO market_jobs(kind,status,phase,activity,profile,collector_mode,"
                    "rank_workers,analysis_depth,requested_date,request_id,created_at,updated_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        kind,
                        "queued",
                        "queued",
                        "已排队，等待执行",
                        profile_value,
                        collector_mode,
                        rank_workers,
                        analysis_depth,
                        date_text,
                        request_id,
                        timestamp,
                        timestamp,
                    ),
                )
                job_id = int(cursor.lastrowid)
        except sqlite3.IntegrityError as exc:
            raise ConflictError("同一 request_id 的任务已存在") from exc
        job = self.get_job(job_id)
        try:
            self.store.save_command_result(request_id, COMMAND_START, payload, job)
        except Exception:
            self._mark_failed(job_id, "启动失败：命令结果保存失败，任务未进入执行队列。")
            raise
        cancel_event = threading.Event()
        with self._lock:
            self._cancel_events[job_id] = cancel_event
        thread = threading.Thread(
            target=self._run_job,
            args=(job_id,),
            daemon=True,
            name=f"{kind}-job-{job_id}",
        )
        thread.start()
        self._log("INFO", "market_job.queued", job_id=job_id, kind=kind, profile=profile_value)
        return job

    def cancel_job(self, job_id: Any) -> dict[str, Any]:
        row = self._job_row(job_id)
        if row is None:
            raise NotFoundError(f"任务不存在：{job_id}")
        identifier = int(row["id"])
        status = row["status"]
        if status in TERMINAL_STATUSES or status == "cancelling":
            return self._job_dict(row)
        if status == "queued":
            timestamp = now()
            with self.store.transaction(immediate=True) as db:
                changed = db.execute(
                    "UPDATE market_jobs SET status='cancelled', phase='cancelled', error=?,"
                    " activity=?, finished_at=?, updated_at=? WHERE id=? AND status='queued'",
                    (
                        "用户手动终止：排队任务已取消，未启动执行。",
                        "任务已终止",
                        timestamp,
                        timestamp,
                        identifier,
                    ),
                ).rowcount
            if changed == 1:
                with self._lock:
                    event = self._cancel_events.get(identifier)
                if event is not None:
                    event.set()
                return self.get_job(identifier)
            # 状态在读取与更新之间变化（例如线程已受理），按最新状态处理。
            return self.cancel_job(identifier)
        if status == "running":
            with self._lock:
                event = self._cancel_events.get(identifier)
            timestamp = now()
            with self.store.transaction(immediate=True) as db:
                db.execute(
                    "UPDATE market_jobs SET status='cancelling', activity=?, updated_at=?"
                    " WHERE id=? AND status='running'",
                    ("正在终止任务…", timestamp, identifier),
                )
            if event is not None:
                event.set()
            return self.get_job(identifier)
        return self._job_dict(row)

    # ---- 资源检查 ----

    def resources(self, workers: int = 2, mode: str = "http") -> dict[str, Any]:
        if type(workers) is not int or workers not in RANK_WORKERS:
            raise ValidationError("并行采集数必须为 1、2 或 4")
        if mode not in COLLECTOR_MODES:
            raise ValidationError("采集模式须为 http 或 headed")
        try:
            snapshot = resource_snapshot(self.platform_report_dir)
        except Exception as exc:
            return {"snapshot": {}, "ready": False, "reasons": [f"资源检查失败：{exc}"]}
        reasons = assess_resources(snapshot, workers=workers, mode=mode)
        return {"snapshot": snapshot, "ready": not reasons, "reasons": reasons}

    # ---- 中断恢复 ----

    def recover_interrupted(self) -> int:
        timestamp = now()
        with self.store.transaction(immediate=True) as db:
            rows = db.execute(
                "SELECT id FROM market_jobs WHERE status IN ('queued','running','cancelling')"
            ).fetchall()
            for row in rows:
                db.execute(
                    "UPDATE market_jobs SET status='failed', phase='failed', error=?, activity=?,"
                    " updated_at=?, finished_at=? WHERE id=? AND status IN ('queued','running','cancelling')",
                    (
                        INTERRUPTED_MESSAGE,
                        f"失败：{INTERRUPTED_MESSAGE}",
                        timestamp,
                        timestamp,
                        row["id"],
                    ),
                )
        return len(rows)

    # ---- 执行 ----

    def _run_job(self, job_id: int) -> None:
        started = time.perf_counter()
        started_dt = datetime.now(TZ)
        row = self._job_row(job_id)
        if row is None:
            return
        kind = row["kind"]
        profile_value = row["profile"]
        requested_date = row["requested_date"] or started_dt.strftime("%Y-%m")
        collector_mode = row["collector_mode"]
        rank_workers = int(row["rank_workers"] or 1)
        analysis_depth = row["analysis_depth"] or "fast"
        cancel_event = self._cancel_events.get(job_id)
        if cancel_event is None:
            cancel_event = threading.Event()
            with self._lock:
                self._cancel_events[job_id] = cancel_event
        initial_phase = "collect" if kind == "platform" else "analyze"
        initial_activity = "启动平台榜单事实采集" if kind == "platform" else "启动原始市场风向调研"
        timestamp = now()
        with self.store.transaction(immediate=True) as db:
            changed = db.execute(
                "UPDATE market_jobs SET status='running', phase=?, activity=?, started_at=?,"
                " updated_at=? WHERE id=? AND status='queued'",
                (initial_phase, initial_activity, timestamp, timestamp, job_id),
            ).rowcount
        if changed != 1:
            with self._lock:
                self._cancel_events.pop(job_id, None)
            return
        report_dir = self.platform_report_dir if kind == "platform" else self.market_report_dir
        run_dir = report_dir / ".logs" / started_dt.strftime("%Y-%m-%d") / f"{kind}-job-{job_id}"
        log_path = run_dir / "codex.jsonl"
        stderr_path = run_dir / "stderr.log"
        try:
            run_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "UPDATE market_jobs SET log_path=?, stderr_path=?, full_log_dir=?, updated_at=?"
                " WHERE id=?",
                (str(log_path), str(stderr_path), str(run_dir), now(), job_id),
            )
        task_content = self._task_content(kind, profile_value)
        job = {
            "id": job_id,
            "date": requested_date,
            "profile": profile_value,
            "module": kind,
            "collector_mode": collector_mode,
            "rank_workers": rank_workers,
            "analysis_depth": analysis_depth,
            "cancel_event": cancel_event,
            "task_content": task_content,
            "log_path": str(log_path),
            "stderr_path": str(stderr_path),
        }
        job_events: list[dict[str, Any]] = []
        board_progress: dict[str, Any] = {}
        state_lock = threading.Lock()

        def snapshot_state() -> tuple[list[dict[str, Any]], dict[str, Any]]:
            with state_lock:
                return list(job_events), dict(board_progress)

        def on_event(text, phase=None, source=None, board=None, progress=None, **kwargs):
            safe_text = redact(str(text))[:500]
            event: dict[str, Any] = {
                "ts": now(),
                "source": source or "orchestrator",
                "text": safe_text,
            }
            if phase:
                event["phase"] = phase
            with state_lock:
                if board and isinstance(progress, dict):
                    board_progress[board] = {**board_progress.get(board, {}), **progress}
                job_events.append(event)
                del job_events[:-EVENT_LIMIT]
                events_snapshot = list(job_events)
                board_snapshot = dict(board_progress)
            activity = "正在终止任务…" if cancel_event.is_set() else safe_text
            try:
                with self.store.transaction(immediate=True) as db:
                    db.execute(
                        "UPDATE market_jobs SET activity=?, phase=COALESCE(?, phase), log_path=?,"
                        " events_json=?, board_progress_json=?, updated_at=?"
                        " WHERE id=? AND status IN ('running','cancelling')",
                        (
                            activity,
                            phase,
                            str(log_path),
                            canonical_json(events_snapshot),
                            canonical_json(board_snapshot),
                            now(),
                            job_id,
                        ),
                    )
            except Exception:
                pass

        status = "failed"
        try:
            runner = self._build_runner(kind, job)
            result = runner.run(job, on_event=on_event)
            if cancel_event.is_set():
                raise JobCancelled("用户已终止任务")
            report_path = str(result.get("report_path") or "")
            tokens = int(result.get("tokens") or 0)
            session_id = str(result.get("session_id") or "")
            final_log_path = str(result.get("log_path") or log_path)
            final_stderr_path = str(result.get("stderr_path") or stderr_path)
            finished_at = now()
            if report_path and Path(report_path).is_file():
                try:
                    write_user_log(
                        report_path=report_path,
                        period=requested_date,
                        started_at=started_dt,
                        finished_at=datetime.now(TZ),
                        result="成功",
                        task_content=task_content,
                    )
                except Exception:
                    pass
            events_snapshot, board_snapshot = snapshot_state()
            with self.store.transaction(immediate=True) as db:
                changed = db.execute(
                    "UPDATE market_jobs SET status='done', phase='done', report_path=?, log_path=?,"
                    " stderr_path=?, session_id=?, tokens=?, error=NULL, activity=?, events_json=?,"
                    " board_progress_json=?, finished_at=?, updated_at=?"
                    " WHERE id=? AND status='running'",
                    (
                        report_path,
                        final_log_path,
                        final_stderr_path,
                        session_id,
                        tokens,
                        "报告生成完成并已通过结构校验",
                        canonical_json(events_snapshot),
                        canonical_json(board_snapshot),
                        finished_at,
                        finished_at,
                        job_id,
                    ),
                ).rowcount
            status = "done" if changed == 1 else ("cancelled" if cancel_event.is_set() else "failed")
        except JobCancelled:
            status = "cancelled"
            self._finish_cancelled(job_id, snapshot_state)
        except Exception as exc:
            if cancel_event.is_set():
                status = "cancelled"
                self._finish_cancelled(job_id, snapshot_state)
            else:
                status = "failed"
                message = redact(str(exc))[:2000] or "任务执行失败"
                events_snapshot, board_snapshot = snapshot_state()
                finished_at = now()
                with self.store.transaction(immediate=True) as db:
                    db.execute(
                        "UPDATE market_jobs SET status='failed', phase='failed', error=?, activity=?,"
                        " events_json=?, board_progress_json=?, finished_at=?, updated_at=?"
                        " WHERE id=? AND status IN ('running','cancelling')",
                        (
                            message,
                            f"失败:{message[-300:]}",
                            canonical_json(events_snapshot),
                            canonical_json(board_snapshot),
                            finished_at,
                            finished_at,
                            job_id,
                        ),
                    )
        finally:
            with self._lock:
                self._cancel_events.pop(job_id, None)
            self._record_perf(job_id, kind, started, status)
            self._log(
                "INFO" if status == "done" else "WARNING",
                "market_job.finished",
                job_id=job_id,
                kind=kind,
                status=status,
            )

    def _finish_cancelled(self, job_id: int, snapshot_state) -> None:
        events_snapshot, board_snapshot = snapshot_state()
        cancelled_board = {
            key: (
                {**value, "status": "cancelled"}
                if isinstance(value, dict) and value.get("status") in {"queued", "running"}
                else value
            )
            for key, value in board_snapshot.items()
        }
        finished_at = now()
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "UPDATE market_jobs SET status='cancelled', phase='cancelled', error=?, activity=?,"
                " events_json=?, board_progress_json=?, finished_at=?, updated_at=?"
                " WHERE id=? AND status IN ('running','cancelling')",
                (
                    "任务已终止",
                    "任务已终止",
                    canonical_json(events_snapshot),
                    canonical_json(cancelled_board),
                    finished_at,
                    finished_at,
                    job_id,
                ),
            )

    def _build_runner(self, kind: str, job: dict[str, Any]):
        if self.runner_factory is not None:
            return self.runner_factory(kind, job)
        if os.environ.get("MARKET_RUNNER", "").strip().lower() == "mock":
            if kind == "platform":
                return MockMarketRunner(report_dir=self.platform_report_dir)
            return MockOriginalMarketRunner(report_dir=self.market_report_dir)
        # 真实执行 fail-closed：项目网关配置不完整时拒绝启动，不回退本机账号。
        load_codex_runtime()
        if kind == "platform":
            return MarketRunner(
                prompt_path=ROOT / "prompt" / "_template" / "platform_researcher.md",
                report_dir=self.platform_report_dir,
                analysis_depth=job.get("analysis_depth"),
            )
        return OriginalMarketRunner(
            prompt_path=ROOT / "prompt" / "_template" / "market_researcher.md",
            report_dir=self.market_report_dir,
        )

    @staticmethod
    def _task_content(kind: str, profile_value: str) -> str:
        if kind == "platform":
            try:
                return get_profile(profile_value).task_content
            except ValueError:
                return ""
        return ORIGINAL_MARKET_TASK

    def _mark_failed(self, job_id: int, message: str) -> None:
        timestamp = now()
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "UPDATE market_jobs SET status='failed', phase='failed', error=?, activity=?,"
                " updated_at=?, finished_at=? WHERE id=? AND status IN ('queued','running','cancelling')",
                (message, f"失败：{message}", timestamp, timestamp, job_id),
            )

    # ---- 观测 ----

    def _record_perf(self, job_id: int, kind: str, started: float, status: str) -> None:
        if self.perf is None:
            return
        try:
            self.perf.record(
                "market_job.run",
                (time.perf_counter() - started) * 1000.0,
                run_id=str(job_id),
                metadata={"kind": kind, "status": status},
            )
        except Exception:
            pass

    def _log(self, level: str, event: str, **fields: Any) -> None:
        if self.logger is None:
            return
        try:
            self.logger.log(level, event, **fields)
        except Exception:
            pass
