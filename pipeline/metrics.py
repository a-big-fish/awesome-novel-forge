"""进程内只读性能计数：聚合路由与时长，不保存正文、路径参数或凭据。"""

from __future__ import annotations

import re
import threading
import time
from collections import defaultdict, deque
from datetime import datetime
from typing import Any

from .store import TZ, now

ROUTE_ID = re.compile(r"/(?:book|proposal|run|pubop|op|release|setup|review|supervisor|lock|artifact|doc)-[A-Za-z0-9-]+")


def normalized_route(path: str) -> str:
    base = path.split("?", 1)[0]
    base = re.sub(r"/consoles/(proposal|writing|release)/[A-Za-z0-9._-]+", "/consoles/:kind/:id", base)
    return re.sub(
        r"(?<=/)(?:book|proposal|run|pubop|op|release|setup|review|supervisor|lock|artifact|doc)-[A-Za-z0-9-]+",
        ":id",
        base,
    )


class RequestMetrics:
    def __init__(self):
        self.started = time.time(); self.lock = threading.Lock(); self.routes = defaultdict(lambda: {"count": 0, "errors": 0, "total_ms": 0.0, "max_ms": 0.0, "samples": deque(maxlen=500)})

    def record(self, method: str, path: str, status: int, seconds: float) -> None:
        route = normalized_route(path); key = f"{method} {route}"; ms = max(0.0, seconds * 1000)
        with self.lock:
            row = self.routes[key]; row["count"] += 1; row["total_ms"] += ms; row["max_ms"] = max(row["max_ms"], ms)
            row["samples"].append(ms)
            if status >= 400: row["errors"] += 1

    def snapshot(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = []
            for key, row in self.routes.items():
                samples = sorted(row["samples"]); p95 = samples[min(len(samples) - 1, int(len(samples) * 0.95))] if samples else 0
                rows.append({"route": key, "count": row["count"], "errors": row["errors"], "error_rate": round(row["errors"] / row["count"], 4),
                             "avg_ms": round(row["total_ms"] / row["count"], 1), "p95_ms": round(p95, 1), "max_ms": round(row["max_ms"], 1)})
        return sorted(rows, key=lambda r: (-r["count"], r["route"]))


def parse_time(value: Any) -> float | None:
    if not value: return None
    try:
        stamp = datetime.fromisoformat(str(value).replace(" ", "T"))
        if stamp.tzinfo is None: stamp = stamp.replace(tzinfo=TZ)
        return stamp.timestamp()
    except ValueError: return None


def writing_metrics(store) -> list[dict[str, Any]]:
    with store.transaction() as db: rows = [dict(r) for r in db.execute("SELECT mode,status,started_at,finished_at,first_event_seconds,first_agent_message_seconds FROM writing_runs ORDER BY created_at DESC LIMIT 100")]
    grouped = defaultdict(lambda: {"count": 0, "failures": 0, "durations": [], "first_events": [], "first_agents": [], "statuses": defaultdict(int)})
    for row in rows:
        group = grouped[row["mode"]]; group["count"] += 1; group["statuses"][row["status"]] += 1
        if row["status"] in {"failed", "check_failed", "interrupted", "cancelled", "blocked"}: group["failures"] += 1
        start, finish = parse_time(row.get("started_at")), parse_time(row.get("finished_at"))
        if start and finish and finish >= start: group["durations"].append(finish - start)
        if row.get("first_event_seconds") is not None: group["first_events"].append(row["first_event_seconds"])
        if row.get("first_agent_message_seconds") is not None: group["first_agents"].append(row["first_agent_message_seconds"])
    output = []
    for mode, group in grouped.items():
        durations = sorted(group["durations"]); p95 = durations[min(len(durations) - 1, int(len(durations) * 0.95))] if durations else None
        events = group["first_events"]; agents = group["first_agents"]
        output.append({"mode": mode, "count": group["count"], "failure_or_stop": group["failures"], "avg_seconds": round(sum(durations) / len(durations), 1) if durations else None,
                       "p95_seconds": round(p95, 1) if p95 is not None else None, "statuses": dict(group["statuses"]),
                       "first_event_samples": len(events), "first_event_avg_seconds": round(sum(events) / len(events), 2) if events else None,
                       "first_agent_samples": len(agents), "first_agent_avg_seconds": round(sum(agents) / len(agents), 2) if agents else None})
    return sorted(output, key=lambda r: r["mode"])


def metrics_report(server) -> dict[str, Any]:
    store = server.store; metrics = getattr(server, "metrics", None)
    perf = getattr(server, "perf", None)
    try:
        performance = perf.summary() if perf is not None and hasattr(perf, "summary") else []
    except Exception:
        performance = []
    setup_manager = getattr(server, "setup_manager", None)
    jobs: list[Any] = []
    if setup_manager is not None:
        raw_jobs = getattr(setup_manager, "jobs", {})
        lock = getattr(setup_manager, "lock", None)
        try:
            if lock is not None and hasattr(lock, "__enter__"):
                with lock:
                    jobs = list(raw_jobs.values()) if isinstance(raw_jobs, dict) else []
            else:
                jobs = list(raw_jobs.values()) if isinstance(raw_jobs, dict) else []
        except Exception:
            jobs = []
    setup_grouped = defaultdict(lambda: {"count": 0, "durations": []})
    for job in jobs:
        if not isinstance(job, dict):
            continue
        action = str(job.get("action") or "unknown")
        state = str(job.get("state") or "unknown")
        group = setup_grouped[(action, state)]
        group["count"] += 1
        start, finish = parse_time(job.get("created_at")), parse_time(job.get("finished_at"))
        if start and finish and finish >= start:
            group["durations"].append(finish - start)
    setup_rows = [
        {"action": action, "state": state, "count": group["count"],
         "avg_seconds": round(sum(group["durations"]) / len(group["durations"]), 1) if group["durations"] else None}
        for (action, state), group in sorted(setup_grouped.items())
    ]
    with store.transaction() as db:
        ops = [dict(r) for r in db.execute("SELECT operation,state,created_at,updated_at FROM publisher_operations ORDER BY created_at DESC LIMIT 100")]
        review_rows = [dict(r) for r in db.execute("SELECT status,created_at,finished_at FROM global_review_runs ORDER BY created_at DESC LIMIT 200")]
        supervisor_rows = [dict(r) for r in db.execute("SELECT status,batches_started,chapters_started FROM supervisor_sessions ORDER BY created_at DESC LIMIT 200")]
    grouped = defaultdict(lambda: {"count": 0, "failures": 0, "durations": []})
    for row in ops:
        group = grouped[row["operation"]]; group["count"] += 1; group["failures"] += int(row["state"] == "FAILED")
        start, finish = parse_time(row.get("created_at")), parse_time(row.get("updated_at"))
        if start and finish and finish >= start and row["state"] not in {"submitted", "RUNNING", "QUEUED"}: group["durations"].append(finish - start)
    operation_rows = [{"operation": op, "count": g["count"], "failed": g["failures"],
                       "avg_seconds": round(sum(g["durations"]) / len(g["durations"]), 1) if g["durations"] else None} for op, g in grouped.items()]
    review_statuses = defaultdict(int)
    review_durations = []
    for row in review_rows:
        review_statuses[str(row.get("status") or "unknown")] += 1
        start, finish = parse_time(row.get("created_at")), parse_time(row.get("finished_at"))
        if start and finish and finish >= start:
            review_durations.append(finish - start)
    global_reviews = {
        "total": len(review_rows),
        "statuses": dict(review_statuses),
        "avg_seconds": round(sum(review_durations) / len(review_durations), 1) if review_durations else None,
    }
    supervisor_statuses = defaultdict(int)
    batches_started = chapters_started = 0
    for row in supervisor_rows:
        supervisor_statuses[str(row.get("status") or "unknown")] += 1
        batches_started += int(row.get("batches_started") or 0)
        chapters_started += int(row.get("chapters_started") or 0)
    supervisor = {
        "total": len(supervisor_rows),
        "statuses": dict(supervisor_statuses),
        "batches_started": batches_started,
        "chapters_started": chapters_started,
    }
    writing = writing_metrics(store)
    return {"generated_at": now(), "uptime_seconds": round(time.time() - (metrics.started if metrics else time.time()), 1),
            "http": metrics.snapshot() if metrics else [], "writing": writing, "publisher_operations": operation_rows,
            "performance": performance, "setup": setup_rows,
            "global_reviews": global_reviews, "supervisor": supervisor,
            "first_output_latency": {"available": any(r.get("first_agent_samples") for r in writing),
                                     "note": "已对新运行记录第一条 Codex JSON 事件与首条 agent_message 完成时间；首 token 粒度仍取决于 CLI --json 事件，不把 mtime 当首字延迟。旧运行显示为空。"},
            "scope": "仅聚合本机进程 API 与已结束任务；不含正文、路径、账号或凭据。"}
