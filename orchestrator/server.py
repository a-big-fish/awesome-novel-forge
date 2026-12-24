# -*- coding: utf-8 -*-
"""M0 UI server:零第三方依赖,静态页面 + SQLite/JSON API。
启动:python -m orchestrator.server
"""
import datetime
import json
import os
import pathlib
import re
import sqlite3
import threading
import urllib.parse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from orchestrator import state
from worker.runner import MockRunner
from worker.engine import BatchEngine
from worker.market_runner import MarketRunner, MockMarketRunner, user_log_path_for, write_user_log
from worker.original_market_runner import MockOriginalMarketRunner, OriginalMarketRunner, TASK_CONTENT as ORIGINAL_MARKET_TASK
from market.model_config import fetch_available_models, public_model_config, reset_model_config, save_model_config
from market.cancellation import JobCancelled, check_cancelled
from market.resources import snapshot as resource_snapshot, assess as assess_resources
from market.telemetry import ResourceRecorder
from market.profiles import FANQIE_LONG, PROFILES, get_profile, profile_options

ROOT = pathlib.Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
DB = ROOT / "db" / "ui-demo.db"
NOVELS_ROOT = pathlib.Path(os.environ.get("NOVELS_ROOT", ROOT.parent))
MARKET_REPORT_DIR = pathlib.Path(os.environ.get("MARKET_REPORT_DIR", NOVELS_ROOT / "风向报告"))
PLATFORM_REPORT_DIR = pathlib.Path(os.environ.get("PLATFORM_REPORT_DIR", NOVELS_ROOT / "平台雷达"))
MARKET_PROMPT_FILE = pathlib.Path(os.environ.get("MARKET_PROMPT_FILE", ROOT / "prompt" / "_template" / "market_researcher.md"))
PLATFORM_PROMPT_FILE = pathlib.Path(os.environ.get("PLATFORM_PROMPT_FILE", ROOT / "prompt" / "_template" / "platform_researcher.md"))
market_lock = threading.Lock()
market_cancel_lock = threading.Lock()
market_cancel_events = {}


def rows(con, sql, args=()):
    return [dict(r) for r in con.execute(sql, args).fetchall()]


def read_text(path, limit=24000):
    try:
        return path.read_text(encoding="utf-8")[:limit]
    except Exception as e:
        return f"(无法读取:{e})"


def collect_files(book_dir):
    book_dir = pathlib.Path(book_dir)
    folders = ["正文章节", "读者反馈", "审稿反馈", "世界观", "角色档案", "大纲", "风格指南"]
    out = []
    for folder in folders:
        base = book_dir / folder
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if p.is_file():
                rel = p.relative_to(book_dir).as_posix()
                out.append({"path": rel, "folder": folder,
                            "size": p.stat().st_size, "content": read_text(p)})
    for name in ["_创作进程.md", "_记忆文档.md", "全书简介.md", "作品信息.md", "拆书总纲.md"]:
        p = book_dir / name
        if p.exists():
            out.append({"path": name, "folder": "根目录", "size": p.stat().st_size,
                        "content": read_text(p)})
    return sorted(out, key=lambda x: x["path"])


def api_state():
    con = state.connect(DB); state.init_db(con)
    try:
        book = state.latest_book(con)
        if not book:
            return {"book": None, "workflow": None, "workflows": [], "tasks": [],
                    "events": [], "approval": None, "feedbacks": [], "chapters": [], "files": []}
        wf = con.execute("""SELECT * FROM workflows WHERE book_id=? 
                            ORDER BY (state='waiting_approval') DESC, id DESC LIMIT 1""",
                         (book["id"],)).fetchone()
        wf = dict(wf) if wf else None
        wf_id = wf["id"] if wf else 0
        workflows = rows(con, "SELECT * FROM workflows WHERE book_id=? ORDER BY id DESC LIMIT 12", (book["id"],))
        tasks = rows(con, "SELECT * FROM tasks WHERE workflow_id=? ORDER BY id", (wf_id,))
        events = rows(con, "SELECT * FROM task_events WHERE workflow_id=? ORDER BY id DESC LIMIT 80", (wf_id,))
        approval = state.latest_approval(con, wf_id)
        feedbacks = rows(con, """SELECT f.*, t.role, t.status FROM feedbacks f
                                  JOIN tasks t ON t.id=f.task_id
                                  WHERE t.workflow_id=? ORDER BY f.id DESC LIMIT 12""", (wf_id,))
        chapters = rows(con, """SELECT * FROM chapters WHERE book_id=? 
                                ORDER BY volume,number""", (book["id"],))
        cost = state.batch_cost(con, wf_id)
        if wf:
            wf["config"] = json.loads(wf["config_json"] or "{}")
            wf["cost_yuan"] = cost
        if approval:
            approval["payload"] = json.loads(approval["payload_json"] or "{}")
        for f in feedbacks:
            f["payload"] = json.loads(f["payload_json"] or "{}")
        return {"book": book, "workflow": wf, "workflows": workflows, "tasks": tasks,
                "events": events, "approval": approval, "feedbacks": feedbacks,
                "chapters": chapters, "files": collect_files(book["dir"])}
    finally:
        con.close()



def market_reports():
    """“市场风向”只展示用户原有 Skill 生成的综合报告。"""
    prefix = "番茄小说热点风向报告"
    MARKET_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    candidates = list(NOVELS_ROOT.glob(f"{prefix}_*.md")) + list(MARKET_REPORT_DIR.glob(f"{prefix}_*.md"))
    selected = {}
    for path in candidates:
        match = re.search(r"(\d{4}-\d{2})", path.stem)
        date = match.group(1) if match else "未知"
        if date not in selected or path.parent == MARKET_REPORT_DIR:
            selected[date] = path
    reports = []
    for date, path in selected.items():
        user_log_path = user_log_path_for(path)
        reports.append({
            "id": str(path.resolve()),
            "title": f"番茄小说热点风向报告 · {date}",
            "date": date,
            "profile": "original-market",
            "scope": "general",
            "path": str(path),
            "size": path.stat().st_size if path.exists() else 0,
            "content": read_text(path),
            "log_path": str(user_log_path),
            "log_content": read_text(user_log_path) if user_log_path.exists() else "",
        })
    return sorted(reports, key=lambda item: (item["date"], item["path"]), reverse=True)


def platform_reports():
    """“平台雷达”展示借鉴长/短篇扫榜策略生成的按平台报告。"""
    PLATFORM_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    candidates = []
    # 兼容此前误写入“风向报告”的平台报告；新生成报告统一写入“平台雷达”。
    for base in (MARKET_REPORT_DIR, PLATFORM_REPORT_DIR):
        for profile in PROFILES.values():
            candidates.extend((path, profile) for path in base.glob(f"{profile.report_prefix}_*.md"))
    selected = {}
    for path, profile in candidates:
        match = re.search(r"(\d{4}-\d{2})", path.stem)
        date = match.group(1) if match else "未知"
        key = (profile.key, date)
        if key not in selected or path.parent == PLATFORM_REPORT_DIR:
            selected[key] = (path, profile)
    reports = []
    for (profile_key, date), (path, profile) in selected.items():
        user_log_path = user_log_path_for(path)
        reports.append({
            "id": str(path.resolve()),
            "title": f"{profile.display_name}平台雷达 · {date}",
            "date": date,
            "profile": profile_key,
            "scope": profile.scope,
            "path": str(path),
            "size": path.stat().st_size if path.exists() else 0,
            "content": read_text(path),
            "log_path": str(user_log_path),
            "log_content": read_text(user_log_path) if user_log_path.exists() else "",
        })
    return sorted(reports, key=lambda item: (item["date"], item["path"]), reverse=True)


def ensure_market_job_columns(con):
    """兼容 2026-09 之前的 market_jobs 表，补齐实时状态列。"""
    columns = {r["name"] for r in con.execute("PRAGMA table_info(market_jobs)")}
    if "activity" not in columns:
        con.execute("ALTER TABLE market_jobs ADD COLUMN activity TEXT DEFAULT ''")
    if "log_path" not in columns:
        con.execute("ALTER TABLE market_jobs ADD COLUMN log_path TEXT")
    if "updated_at" not in columns:
        con.execute("ALTER TABLE market_jobs ADD COLUMN updated_at TEXT")
    if "pid" not in columns:
        con.execute("ALTER TABLE market_jobs ADD COLUMN pid INTEGER")
    if "events_json" not in columns:
        con.execute("ALTER TABLE market_jobs ADD COLUMN events_json TEXT DEFAULT '[]'")
    if "board_progress_json" not in columns:
        con.execute("ALTER TABLE market_jobs ADD COLUMN board_progress_json TEXT DEFAULT '{}'")
    if "collector_mode" not in columns:
        con.execute("ALTER TABLE market_jobs ADD COLUMN collector_mode TEXT DEFAULT 'http'")
    if "rank_workers" not in columns:
        con.execute("ALTER TABLE market_jobs ADD COLUMN rank_workers INTEGER DEFAULT 2")
    if "analysis_depth" not in columns:
        con.execute("ALTER TABLE market_jobs ADD COLUMN analysis_depth TEXT DEFAULT 'fast'")
    if "phase" not in columns:
        con.execute("ALTER TABLE market_jobs ADD COLUMN phase TEXT DEFAULT 'queued'")
    con.execute("UPDATE market_jobs SET phase=status WHERE phase='queued' AND status IN ('done', 'failed')")
    if "profile" not in columns:
        con.execute("ALTER TABLE market_jobs ADD COLUMN profile TEXT DEFAULT 'fanqie-long'")
    if "user_log_path" not in columns:
        con.execute("ALTER TABLE market_jobs ADD COLUMN user_log_path TEXT")
    if "full_log_dir" not in columns:
        con.execute("ALTER TABLE market_jobs ADD COLUMN full_log_dir TEXT")
    if "module" not in columns:
        con.execute("ALTER TABLE market_jobs ADD COLUMN module TEXT DEFAULT 'market'")
    # 2026-09-24 拆分模块前，平台扫榜任务也写在 market_jobs 且 module 被迁移默认成 market。
    # 只有新版扫榜任务当时已有 full_log_dir，因此可安全地把这批历史记录归入平台雷达。
    profile_keys = tuple(PROFILES.keys())
    if profile_keys:
        placeholders = ",".join("?" for _ in profile_keys)
        con.execute(
            f"UPDATE market_jobs SET module='platform' WHERE module='market' AND full_log_dir IS NOT NULL AND profile IN ({placeholders})",
            profile_keys,
        )
    con.commit()


def market_jobs(module="market"):
    con = state.connect(DB); state.init_db(con)
    try:
        ensure_market_job_columns(con)
        jobs = rows(con, "SELECT * FROM market_jobs WHERE module=? ORDER BY id DESC LIMIT 20", (module,))
        for job in jobs:
            try:
                events = json.loads(job.pop("events_json") or "[]")
            except Exception:
                events = []
            job["events"] = events[-8:][::-1]
            try:
                job["board_progress"] = json.loads(job.pop("board_progress_json") or "{}")
            except Exception:
                job["board_progress"] = {}
        return jobs
    finally:
        con.close()


def recover_interrupted_market_jobs():
    """服务重新启动后结束上一进程遗留的排队/运行任务。"""
    message = "服务进程已中断，任务未完成；请重新生成报告"
    con = state.connect(DB)
    state.init_db(con)
    try:
        ensure_market_job_columns(con)
        interrupted = rows(
            con,
            "SELECT id, full_log_dir FROM market_jobs WHERE status IN ('queued', 'running', 'cancelling')",
        )
        for job in interrupted:
            con.execute(
                """UPDATE market_jobs SET status='failed', phase='failed', error=?, activity=?,
                   updated_at=?, finished_at=? WHERE id=?""",
                (message, f"失败：{message}", state.now(), state.now(), job["id"]),
            )
            if job["full_log_dir"]:
                metadata_path = pathlib.Path(job["full_log_dir"]) / "run.json"
                if metadata_path.exists():
                    try:
                        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                        metadata.update({"status": "failed", "error": message, "finished_at": datetime.datetime.now().astimezone().isoformat()})
                        _write_run_metadata(metadata_path, metadata)
                    except (OSError, ValueError):
                        pass
        con.commit()
        return len(interrupted)
    finally:
        con.close()


def _write_run_metadata(path, payload):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _run_market_job(job_id, requested_date, module="market", profile_key=None,
                    collector_mode="http", rank_workers=2, cancel_event=None, analysis_depth="fast"):
    is_platform = module == "platform"
    profile = get_profile(profile_key or FANQIE_LONG.key) if is_platform else None
    report_dir = PLATFORM_REPORT_DIR if is_platform else MARKET_REPORT_DIR
    task_content = profile.task_content if profile else ORIGINAL_MARKET_TASK
    profile_value = profile.key if profile else "original-market"
    mock = os.environ.get("MARKET_RUNNER", "").lower() == "mock"
    if is_platform:
        runner = MockMarketRunner(report_dir=report_dir) if mock else MarketRunner(
            prompt_path=PLATFORM_PROMPT_FILE, report_dir=report_dir,
            analysis_depth=_resolve_analysis_depth(analysis_depth),
        )
    else:
        runner = MockOriginalMarketRunner(report_dir=report_dir) if mock else OriginalMarketRunner(
            prompt_path=MARKET_PROMPT_FILE, report_dir=report_dir
        )

    started_at = datetime.datetime.now().astimezone()
    operation_date = started_at.strftime("%Y-%m-%d")
    run_dir = report_dir / ".logs" / operation_date / f"{module}-job-{job_id}"
    log_path = run_dir / "codex.jsonl"
    stderr_path = run_dir / "stderr.log"
    metadata_path = run_dir / "run.json"
    run_dir.mkdir(parents=True, exist_ok=True)

    job = {
        "id": job_id,
        "date": requested_date,
        "profile": profile_value,
        "module": module,
        "collector_mode": collector_mode,
        "rank_workers": rank_workers,
        "analysis_depth": analysis_depth,
        "cancel_event": cancel_event,
        "task_content": task_content,
        "log_path": str(log_path),
        "stderr_path": str(stderr_path),
    }
    run_metadata = {
        "job_id": job_id,
        "module": module,
        "profile": profile_value,
        "collector_mode": collector_mode,
        "rank_workers": rank_workers,
        "analysis_depth": analysis_depth,
        "report_period": requested_date,
        "task_content": task_content,
        "started_at": started_at.isoformat(),
        "status": "running",
    }
    _write_run_metadata(metadata_path, run_metadata)
    job_events = []
    board_progress = {}
    resource_failure = {"reason": None}
    recorder = None

    def finish_recording():
        nonlocal recorder
        if recorder is None:
            return
        try:
            run_metadata["telemetry"] = recorder.stop(run_metadata.get("status", "failed"))
            _write_run_metadata(metadata_path, run_metadata)
        except OSError:
            pass
        finally:
            recorder = None

    def on_event(activity, source="orchestrator", raw=None, phase=None, board=None, progress=None):
        event = {"ts": state.now(), "source": source, "text": str(activity)[:500]}
        if phase:
            event["phase"] = phase
        if raw:
            event["raw"] = str(raw)[:1000]
        if board and isinstance(progress, dict):
            board_progress[board] = {**board_progress.get(board, {}), **progress}
        job_events.append(event)
        if recorder is not None:
            try:
                recorder.event(phase=phase, board=board, progress=progress)
            except (OSError, ValueError):
                pass
        con = state.connect(DB)
        state.init_db(con)
        try:
            ensure_market_job_columns(con)
            con.execute(
                "UPDATE market_jobs SET activity=?, phase=COALESCE(?, phase), log_path=?, events_json=?, board_progress_json=?, updated_at=? WHERE id=?",
                ("正在终止任务…" if cancel_event is not None and cancel_event.is_set() else event["text"],
                 phase, str(log_path), json.dumps(job_events[-50:], ensure_ascii=False),
                 json.dumps(board_progress, ensure_ascii=False), state.now(), job_id),
            )
            con.commit()
        finally:
            con.close()

    try:
        check_cancelled(cancel_event)
        if is_platform and rank_workers == 4:
            reasons = assess_resources(resource_snapshot(report_dir), rank_workers, collector_mode)
            if reasons:
                raise RuntimeError("四开启动前资源检查未通过：" + "；".join(reasons))
        con = state.connect(DB)
        state.init_db(con)
        try:
            ensure_market_job_columns(con)
            initial_activity = "启动平台榜单事实采集" if is_platform else "启动原始市场风向调研"
            cursor = con.execute(
                """UPDATE market_jobs
                   SET status='running', phase=?, activity=?, log_path=?, full_log_dir=?, profile=?, module=?, events_json=?, updated_at=?
                   WHERE id=? AND status='queued'""",
                (
                    "collect" if is_platform else "analyze",
                    initial_activity,
                    str(log_path),
                    str(run_dir),
                    profile_value,
                    module,
                    json.dumps(job_events[-50:], ensure_ascii=False),
                    state.now(),
                    job_id,
                ),
            )
            if cursor.rowcount != 1:
                raise JobCancelled("用户已终止任务")
            con.commit()
        finally:
            con.close()

        if is_platform:
            try:
                recorder = ResourceRecorder(run_dir, report_dir, job_id, rank_workers, collector_mode)
                recorder.start()
            except OSError as exc:
                recorder = None
                on_event(f"资源采样未启动：{exc}", source="telemetry")

        stop_heartbeat = threading.Event()

        def event_touch(*args, **kwargs):
            return on_event(*args, **kwargs)

        def emit_heartbeat():
            while not stop_heartbeat.wait(10):
                con = state.connect(DB)
                try:
                    con.execute(
                        "UPDATE market_jobs SET updated_at=? WHERE id=? AND status='running'",
                        (state.now(), job_id),
                    )
                    con.commit()
                finally:
                    con.close()

        def watch_resources():
            consecutive = 0
            while not stop_heartbeat.wait(30):
                try:
                    reasons = assess_resources(resource_snapshot(report_dir), rank_workers,
                                               collector_mode, runtime=True)
                except Exception as exc:
                    on_event(f"资源监测暂不可用：{exc}", source="resource")
                    continue
                if cancel_event.is_set():
                    return
                if reasons:
                    consecutive += 1
                    on_event("资源压力提示：" + "；".join(reasons), source="resource")
                    if consecutive >= 2:
                        resource_failure["reason"] = "四开因持续资源压力而失败：" + "；".join(reasons)
                        cancel_event.set()
                        return
                else:
                    consecutive = 0

        heartbeat = threading.Thread(
            target=emit_heartbeat,
            daemon=True,
            name=f"{module}-heartbeat-{job_id}",
        )
        heartbeat.start()
        if is_platform and rank_workers == 4:
            threading.Thread(target=watch_resources, daemon=True,
                             name=f"platform-resource-{job_id}").start()
        try:
            result = runner.run(job, event_touch)
        finally:
            stop_heartbeat.set()
        check_cancelled(cancel_event)

        report_path = result.get("report_path", "")
        tokens = int(result.get("tokens", 0))
        session_id = result.get("session_id", "")
        final_log_path = result.get("log_path", str(log_path))
        finished_at = datetime.datetime.now().astimezone()
        user_log_path = write_user_log(
            report_path=report_path,
            period=requested_date,
            started_at=started_at,
            finished_at=finished_at,
            result="成功",
            task_content=task_content,
        )
        run_metadata.update(
            {
                "status": "done",
                "finished_at": finished_at.isoformat(),
                "duration_seconds": max(0, int((finished_at - started_at).total_seconds())),
                "report_path": report_path,
                "user_log_path": str(user_log_path),
                "codex_log_path": final_log_path,
                "stderr_path": result.get("stderr_path", str(stderr_path)),
                "tokens": tokens,
                "model": result.get("model"),
                "model_attempts": result.get("model_attempts"),
                "collection": result.get("collection"),
                "l1_reused": result.get("l1_reused"),
                "aggregate_path": result.get("aggregate_path"),
                "support_status": result.get("support_status"),
                "support_digest_path": result.get("support_digest_path"),
                "stats_dir": result.get("stats_dir"),
                "analysis_mode": result.get("analysis_mode"),
                "analysis_depth": result.get("analysis_depth"),
                "shard_dir": result.get("shard_dir"),
            }
        )
        _write_run_metadata(metadata_path, run_metadata)
        finish_recording()

        con = state.connect(DB)
        state.init_db(con)
        try:
            ensure_market_job_columns(con)
            cursor = con.execute(
                """UPDATE market_jobs
                   SET status='done', phase='done', report_path=?, session_id=?, tokens=?,
                       activity=?, log_path=?, user_log_path=?, full_log_dir=?,
                       events_json=?, updated_at=?, finished_at=?
                   WHERE id=? AND status='running'""",
                (
                    report_path,
                    session_id,
                    tokens,
                    "报告生成完成并已通过结构校验",
                    final_log_path,
                    str(user_log_path),
                    str(run_dir),
                    json.dumps(job_events[-50:], ensure_ascii=False),
                    state.now(),
                    state.now(),
                    job_id,
                ),
            )
            if cursor.rowcount != 1:
                raise JobCancelled("用户已终止任务")
            con.commit()
        finally:
            con.close()
    except Exception as exc:
        cancelled = not resource_failure["reason"] and (isinstance(exc, JobCancelled) or (cancel_event is not None and cancel_event.is_set()))
        final_status = "cancelled" if cancelled else "failed"
        final_message = "任务已终止" if cancelled else resource_failure["reason"] or str(exc)
        if cancelled:
            board_progress = {
                key: {**value, "status": "cancelled" if value.get("status") in {"queued", "running"} else value.get("status")}
                for key, value in board_progress.items()
            }
        finished_at = datetime.datetime.now().astimezone()
        run_metadata.update(
            {
                "status": final_status,
                "finished_at": finished_at.isoformat(),
                "duration_seconds": max(0, int((finished_at - started_at).total_seconds())),
                "error": final_message,
                "codex_log_path": str(log_path),
                "stderr_path": str(stderr_path),
            }
        )
        _write_run_metadata(metadata_path, run_metadata)
        finish_recording()
        con = state.connect(DB)
        state.init_db(con)
        try:
            ensure_market_job_columns(con)
            con.execute(
                """UPDATE market_jobs
                   SET status=?, phase=?, error=?, activity=?, log_path=?, events_json=?, board_progress_json=?, updated_at=?, finished_at=?
                   WHERE id=?""",
                (
                    final_status,
                    final_status,
                    final_message,
                    final_message if cancelled else f"失败:{str(exc)[-300:]}",
                    str(log_path),
                    json.dumps(job_events[-50:], ensure_ascii=False),
                    json.dumps(board_progress, ensure_ascii=False),
                    state.now(),
                    state.now(),
                    job_id,
                ),
            )
            con.commit()
        finally:
            con.close()
    finally:
        finish_recording()
        with market_cancel_lock:
            market_cancel_events.pop(job_id, None)


def _resolve_analysis_depth(value=None):
    """分析档位：fast=简报+工具预算；deep=放开预算、恢复全量 L2/L3 子块与深度。"""

    raw = (value or os.environ.get("MARKET_ANALYSIS_DEPTH") or "fast").strip().lower()
    return "deep" if raw in ("deep", "full", "slow") else "fast"


def create_market_job(requested_date=None, profile_key=None, module="market", collector_mode="http",
                      rank_workers=2, analysis_depth=None):
    if module not in {"market", "platform"}:
        raise ValueError(f"未知报告模块: {module}")
    if collector_mode not in {"http", "headed"} or (module != "platform" and collector_mode != "http"):
        raise ValueError(f"未知采集模式: {collector_mode}")
    if type(rank_workers) is not int or rank_workers not in {1, 2, 4}:
        raise ValueError("并行采集数必须为 1、2 或 4")
    analysis_depth = _resolve_analysis_depth(analysis_depth)
    if module != "platform":
        analysis_depth = "fast"
    profile = get_profile(profile_key or FANQIE_LONG.key) if module == "platform" else None
    date_text = requested_date or datetime.date.today().strftime("%Y-%m")
    if not re.fullmatch(r"\d{4}-\d{2}", date_text):
        raise ValueError("日期格式应为 YYYY-MM")
    if module == "platform" and rank_workers == 4:
        reasons = assess_resources(resource_snapshot(PLATFORM_REPORT_DIR), rank_workers, collector_mode)
        if reasons:
            raise RuntimeError("四开资源不足，任务未创建：" + "；".join(reasons))

    con = state.connect(DB)
    state.init_db(con)
    try:
        ensure_market_job_columns(con)
        running = con.execute(
            "SELECT COUNT(*) n FROM market_jobs WHERE status IN ('queued','running','cancelling')"
        ).fetchone()["n"]
        if running:
            raise RuntimeError("已有报告任务在运行")
        profile_value = profile.key if profile else "original-market"
        cur = con.execute(
            "INSERT INTO market_jobs(status, profile, module, collector_mode, rank_workers, analysis_depth) VALUES('queued', ?, ?, ?, ?, ?)",
            (profile_value, module, collector_mode, rank_workers, analysis_depth),
        )
        job_id = cur.lastrowid
        con.commit()
    finally:
        con.close()

    cancel_event = threading.Event()
    with market_cancel_lock:
        market_cancel_events[job_id] = cancel_event
    thread = threading.Thread(
        target=_run_market_job,
        args=(job_id, date_text, module, profile.key if profile else None, collector_mode,
              rank_workers, cancel_event, analysis_depth),
        daemon=True,
        name=f"{module}-job-{job_id}",
    )
    thread.start()
    return job_id


def cancel_platform_job(job_id):
    con = state.connect(DB)
    state.init_db(con)
    try:
        ensure_market_job_columns(con)
        job = con.execute("SELECT status, module FROM market_jobs WHERE id=?", (job_id,)).fetchone()
        if not job or job["module"] != "platform":
            raise ValueError("平台雷达任务不存在")
        if job["status"] == "cancelling":
            return "cancelling"
        if job["status"] not in {"queued", "running"}:
            raise ValueError("任务已经结束")
        with market_cancel_lock:
            cancel_event = market_cancel_events.get(job_id)
            if cancel_event is None:
                raise RuntimeError("任务进程不在当前服务中，无法终止")
            cursor = con.execute(
                "UPDATE market_jobs SET status='cancelling', activity='正在终止任务…', updated_at=? WHERE id=? AND status IN ('queued','running')",
                (state.now(), job_id),
            )
            if cursor.rowcount != 1:
                raise ValueError("任务已经结束")
            con.commit()
            cancel_event.set()
        return "cancelling"
    finally:
        con.close()


def reset_demo():
    if DB.exists():
        DB.unlink()
    con = state.connect(DB); state.init_db(con); con.close()
    from scripts.seed_ui_demo import seed
    seed(DB)
    return api_state()


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB), **kwargs)

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/state":
            return self.send_json(api_state())
        if path == "/api/market":
            return self.send_json({"reports": market_reports(), "jobs": market_jobs("market")})
        if path == "/api/platform-scan":
            return self.send_json({"reports": platform_reports(), "jobs": market_jobs("platform"), "profiles": profile_options()})
        if path == "/api/platform-scan/resources":
            try:
                query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                workers = int(query.get("workers", ["4"])[0])
                mode = query.get("mode", ["headed"])[0]
                if workers not in {1, 2, 4} or mode not in {"http", "headed"}:
                    raise ValueError("无效的资源检查参数")
                data = resource_snapshot(PLATFORM_REPORT_DIR)
                reasons = assess_resources(data, workers, mode)
                return self.send_json({"snapshot": data, "ready": not reasons, "reasons": reasons})
            except Exception as exc:
                return self.send_json({"ready": False, "reasons": [str(exc)]}, 503)
        if path == "/api/model-config":
            try:
                return self.send_json(public_model_config())
            except Exception as exc:
                return self.send_json({"error": str(exc)}, 500)
        if path == "/api/demo/reset":
            return self.send_json(reset_demo())
        return super().do_GET()

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/model-config/models":
            try:
                length = int(self.headers.get("Content-Length", 0))
                if length > 65536:
                    raise ValueError("请求内容过大")
                payload = json.loads(self.rfile.read(length) or b"{}")
                return self.send_json(fetch_available_models(payload))
            except Exception as exc:
                return self.send_json({"error": str(exc)}, 400)
        if path == "/api/model-config":
            try:
                length = int(self.headers.get("Content-Length", 0))
                if length > 65536:
                    raise ValueError("配置内容过大")
                payload = json.loads(self.rfile.read(length) or b"{}")
                return self.send_json({"ok": True, "config": save_model_config(payload)})
            except Exception as exc:
                return self.send_json({"error": str(exc)}, 400)
        if path == "/api/model-config/reset":
            try:
                return self.send_json({"ok": True, "config": reset_model_config()})
            except Exception as exc:
                return self.send_json({"error": str(exc)}, 400)
        if path == "/api/market/generate":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length) or b"{}")
                with market_lock:
                    job_id = create_market_job(payload.get("date"), module="market")
                return self.send_json({"ok": True, "job_id": job_id})
            except Exception as exc:
                return self.send_json({"error": str(exc)}, 400)
        if path == "/api/platform-scan/generate":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length) or b"{}")
                with market_lock:
                    job_id = create_market_job(
                        payload.get("date"),
                        payload.get("profile") or FANQIE_LONG.key,
                        module="platform",
                        collector_mode=payload.get("collector_mode") or "http",
                        rank_workers=payload.get("rank_workers", 2),
                        analysis_depth=payload.get("analysis_depth"),
                    )
                return self.send_json({"ok": True, "job_id": job_id})
            except Exception as exc:
                return self.send_json({"error": str(exc)}, 400)
        match = re.fullmatch(r"/api/platform-scan/(\d+)/cancel", path)
        if match:
            try:
                with market_lock:
                    status = cancel_platform_job(int(match.group(1)))
                return self.send_json({"ok": True, "status": status})
            except Exception as exc:
                return self.send_json({"error": str(exc)}, 400)
        if not path.startswith("/api/approvals/"):
            return self.send_json({"error": "not found"}, 404)
        parts = path.strip("/").split("/")
        if len(parts) != 4 or parts[3] != "decision":
            return self.send_json({"error": "not found"}, 404)
        try:
            n = int(parts[2])
            length = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(length) or b"{}")
            decision = payload.get("decision")
            if decision != "approved":
                raise ValueError("MVP 审批只支持 approved")
            con = state.connect(DB); state.init_db(con)
            try:
                state.decide_approval(con, n, decision, payload.get("note", ""))
                approval = state.latest_approval(con, n)
                book = con.execute("SELECT b.* FROM books b JOIN approvals a ON a.workflow_id=b.id WHERE a.id=?",
                                   (n,)).fetchone()
                wf = con.execute("SELECT * FROM workflows WHERE id=?", (approval["workflow_id"],)).fetchone()
                if book and wf:
                    engine = BatchEngine(con, dict(book), dict(wf), MockRunner())
                    engine.run_until_halt()
            finally:
                con.close()
            return self.send_json(api_state())
        except Exception as e:
            return self.send_json({"error": str(e)}, 400)

    def log_message(self, fmt, *args):
        print(" ", self.address_string(), fmt % args)


def main():
    DB.parent.mkdir(parents=True, exist_ok=True)
    if not DB.exists():
        reset_demo()
    server = ThreadingHTTPServer(("127.0.0.1", 8642), Handler)
    recovered = recover_interrupted_market_jobs()
    if recovered:
        print(f"已将 {recovered} 个上次中断的报告任务标记为失败，可重新生成")
    print("笔阵 UI:http://127.0.0.1:8642  (Ctrl+C 退出)")
    server.serve_forever()


if __name__ == "__main__":
    main()
