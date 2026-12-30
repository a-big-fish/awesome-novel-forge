"""监督自动续写：只在作者已批准最新批次后按预算排队下一批。

本模块只调度 `WritingRunService.continue_next`，不自动批准、不自动过 Gate、
不调用审稿、不发布。所有状态变更写入 `supervisor_sessions` 与 `events`。
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from typing import Any

from .errors import ConflictError, NotFoundError, ValidationError
from .store import PipelineStore, canonical_json, new_id, now as store_now

COMMAND_START = "supervisor.start"
MAX_BATCH_CHAPTERS = 3
FAILURE_THRESHOLD = 5
MAX_BACKOFF_SECONDS = 3600.0
SESSION_FIELDS = (
    "id",
    "book_id",
    "status",
    "max_batches",
    "max_chapters",
    "batches_started",
    "chapters_started",
    "interval_seconds",
    "backoff_seconds",
    "consecutive_failures",
    "next_run_at",
    "last_error",
    "last_run_id",
    "created_at",
    "updated_at",
    "paused_at",
    "cancelled_at",
    "request_id",
)


def _session_dict(row: Any) -> dict[str, Any]:
    value = dict(row)
    return {field: value.get(field) for field in SESSION_FIELDS}


def _positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValidationError(f"{name} 必须是正整数")
    return value


def _positive_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValidationError(f"{name} 必须是正数")
    return float(value)


def _parse_iso(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _is_future(next_run_at: Any, current: str) -> bool:
    if not next_run_at:
        return False
    next_dt = _parse_iso(next_run_at)
    current_dt = _parse_iso(current)
    if next_dt is not None and current_dt is not None:
        try:
            return next_dt > current_dt
        except TypeError:
            pass
    return str(next_run_at) > str(current)


def _add_seconds(iso: str, seconds: float) -> str:
    base = _parse_iso(iso)
    if base is None:
        base = _parse_iso(store_now())
    if base is None:
        return iso
    return (base + timedelta(seconds=float(seconds))).isoformat()


def _insert_event(
    db: sqlite3.Connection,
    *,
    book_id: str,
    kind: str,
    session_id: str,
    payload: dict[str, Any],
    timestamp: str,
) -> None:
    db.execute(
        "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at)"
        " VALUES(?,?,?,?,?,?,?)",
        (
            book_id,
            kind,
            "supervisor_session",
            session_id,
            "supervisor",
            canonical_json(payload),
            timestamp,
        ),
    )


class SupervisorService:
    """按预算自动排队下一批写作；不自动批准、不审稿、不发布。"""

    def __init__(
        self,
        store: PipelineStore,
        writing_service: Any,
        *,
        clock: Any = None,
        perf: Any = None,
        logger: Any = None,
    ):
        self.store = store
        self.writing_service = writing_service
        self.clock = clock or store_now
        self.perf = perf
        self.logger = logger
        self._tick_lock = threading.Lock()

    # ------------------------------------------------------------------ 基础
    def _now(self) -> str:
        value = self.clock()
        if isinstance(value, datetime):
            return value.isoformat()
        return str(value)

    def _resolve_now(self, value: Any) -> str:
        if value is None:
            return self._now()
        if isinstance(value, datetime):
            return value.isoformat()
        return str(value)

    def _find_by_request_id(self, request_id: str) -> dict[str, Any] | None:
        with self.store.transaction() as db:
            row = db.execute(
                "SELECT * FROM supervisor_sessions WHERE request_id=?", (request_id,)
            ).fetchone()
        return _session_dict(row) if row is not None else None

    def _log(self, level: str, event: str, **fields: Any) -> None:
        if self.logger is None:
            return
        try:
            log_method = getattr(self.logger, "log", None)
            if callable(log_method):
                try:
                    log_method(level, event, **fields)
                    return
                except TypeError:
                    pass
            method = getattr(self.logger, level, None) or getattr(self.logger, "info", None)
            if callable(method):
                method(f"{event} {json.dumps(fields, ensure_ascii=False, default=str)}")
        except Exception:
            pass

    def _record_perf(
        self,
        name: str,
        started_at: float,
        *,
        book_id: str | None = None,
        run_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        if self.perf is None:
            return
        duration_ms = (time.perf_counter() - started_at) * 1000.0
        try:
            record = getattr(self.perf, "record", None)
            if callable(record):
                record(
                    name,
                    duration_ms,
                    book_id=book_id,
                    run_id=run_id,
                    metadata=metadata or {},
                )
            elif callable(self.perf):
                self.perf(
                    name,
                    duration_ms,
                    book_id=book_id,
                    run_id=run_id,
                    metadata=metadata or {},
                )
        except Exception:
            pass

    # ------------------------------------------------------------------ 生命周期
    def start(
        self,
        book_id: str,
        *,
        request_id: str,
        max_batches: int = 3,
        max_chapters: int = 9,
        interval_seconds: float = 5,
        backoff_seconds: float = 30,
    ) -> dict[str, Any]:
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValidationError("request_id 不能为空")
        max_batches = _positive_int(max_batches, "max_batches")
        max_chapters = _positive_int(max_chapters, "max_chapters")
        interval_seconds = _positive_number(interval_seconds, "interval_seconds")
        backoff_seconds = _positive_number(backoff_seconds, "backoff_seconds")
        self.store.get_book(book_id)

        payload = {
            "book_id": book_id,
            "max_batches": max_batches,
            "max_chapters": max_chapters,
            "interval_seconds": interval_seconds,
            "backoff_seconds": backoff_seconds,
        }
        cached = self.store.run_command(request_id, COMMAND_START, payload)
        if cached is not None:
            return cached

        existing = self._find_by_request_id(request_id)
        if existing is not None:
            self.store.save_command_result(request_id, COMMAND_START, payload, existing)
            return existing

        timestamp = self._now()
        identifier = new_id("supervisor")
        try:
            with self.store.transaction(immediate=True) as db:
                active = db.execute(
                    "SELECT id FROM supervisor_sessions WHERE book_id=? AND status='active' LIMIT 1",
                    (book_id,),
                ).fetchone()
                if active is not None:
                    raise ConflictError("本书已有活动的监督会话，请先暂停或取消")
                db.execute(
                    "INSERT INTO supervisor_sessions(id,book_id,status,max_batches,max_chapters,"
                    "batches_started,chapters_started,interval_seconds,backoff_seconds,consecutive_failures,"
                    "next_run_at,last_error,last_run_id,created_at,updated_at,paused_at,cancelled_at,request_id)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        identifier,
                        book_id,
                        "active",
                        max_batches,
                        max_chapters,
                        0,
                        0,
                        interval_seconds,
                        backoff_seconds,
                        0,
                        timestamp,
                        None,
                        None,
                        timestamp,
                        timestamp,
                        None,
                        None,
                        request_id,
                    ),
                )
                _insert_event(
                    db,
                    book_id=book_id,
                    kind="supervisor.started",
                    session_id=identifier,
                    payload={
                        "max_batches": max_batches,
                        "max_chapters": max_chapters,
                        "interval_seconds": interval_seconds,
                        "backoff_seconds": backoff_seconds,
                    },
                    timestamp=timestamp,
                )
        except sqlite3.IntegrityError:
            existing = self._find_by_request_id(request_id)
            if existing is None:
                raise
            self.store.save_command_result(request_id, COMMAND_START, payload, existing)
            return existing

        session = self.get(identifier)
        self.store.save_command_result(request_id, COMMAND_START, payload, session)
        self._log("info", "supervisor.started", session_id=identifier, book_id=book_id)
        return session

    def get(self, session_id: str) -> dict[str, Any]:
        with self.store.transaction() as db:
            row = db.execute(
                "SELECT * FROM supervisor_sessions WHERE id=?", (session_id,)
            ).fetchone()
        if row is None:
            raise NotFoundError(f"监督会话不存在：{session_id}")
        return _session_dict(row)

    def list_for_book(self, book_id: str) -> list[dict[str, Any]]:
        self.store.get_book(book_id)
        with self.store.transaction() as db:
            rows = db.execute(
                "SELECT * FROM supervisor_sessions WHERE book_id=?"
                " ORDER BY created_at DESC, rowid DESC",
                (book_id,),
            ).fetchall()
        return [_session_dict(row) for row in rows]

    def pause(self, session_id: str) -> dict[str, Any]:
        session = self.get(session_id)
        if session["status"] != "active":
            raise ConflictError(f"只有 active 监督会话可以暂停，当前为 {session['status']}")
        timestamp = self._now()
        with self.store.transaction(immediate=True) as db:
            changed = db.execute(
                "UPDATE supervisor_sessions SET status='paused', paused_at=?, updated_at=?"
                " WHERE id=? AND status='active'",
                (timestamp, timestamp, session_id),
            ).rowcount
            if changed:
                _insert_event(
                    db,
                    book_id=session["book_id"],
                    kind="supervisor.paused",
                    session_id=session_id,
                    payload={},
                    timestamp=timestamp,
                )
        if not changed:
            raise ConflictError("监督会话状态已变化，无法暂停")
        self._log("info", "supervisor.paused", session_id=session_id, book_id=session["book_id"])
        return self.get(session_id)

    def resume(self, session_id: str) -> dict[str, Any]:
        session = self.get(session_id)
        if session["status"] != "paused":
            raise ConflictError(f"只有 paused 监督会话可以恢复，当前为 {session['status']}")
        timestamp = self._now()
        with self.store.transaction(immediate=True) as db:
            changed = db.execute(
                "UPDATE supervisor_sessions SET status='active', paused_at=NULL, next_run_at=?,"
                " updated_at=? WHERE id=? AND status='paused'",
                (timestamp, timestamp, session_id),
            ).rowcount
            if changed:
                _insert_event(
                    db,
                    book_id=session["book_id"],
                    kind="supervisor.resumed",
                    session_id=session_id,
                    payload={},
                    timestamp=timestamp,
                )
        if not changed:
            raise ConflictError("监督会话状态已变化，无法恢复")
        self._log("info", "supervisor.resumed", session_id=session_id, book_id=session["book_id"])
        return self.get(session_id)

    def cancel(self, session_id: str) -> dict[str, Any]:
        session = self.get(session_id)
        if session["status"] not in {"active", "paused"}:
            raise ConflictError(f"只有 active/paused 监督会话可以取消，当前为 {session['status']}")
        timestamp = self._now()
        with self.store.transaction(immediate=True) as db:
            changed = db.execute(
                "UPDATE supervisor_sessions SET status='cancelled', cancelled_at=?, updated_at=?"
                " WHERE id=? AND status IN ('active','paused')",
                (timestamp, timestamp, session_id),
            ).rowcount
            if changed:
                _insert_event(
                    db,
                    book_id=session["book_id"],
                    kind="supervisor.cancelled",
                    session_id=session_id,
                    payload={},
                    timestamp=timestamp,
                )
        if not changed:
            raise ConflictError("监督会话状态已变化，无法取消")
        self._log("info", "supervisor.cancelled", session_id=session_id, book_id=session["book_id"])
        return self.get(session_id)

    # ------------------------------------------------------------------ 调度
    def tick(self, now: Any = None) -> dict[str, Any]:
        with self._tick_lock:
            started_at = time.perf_counter()
            current = self._resolve_now(now)
            result: dict[str, Any] = {
                "checked": 0,
                "started": [],
                "completed": [],
                "errors": [],
            }
            with self.store.transaction() as db:
                rows = [
                    dict(row)
                    for row in db.execute(
                        "SELECT * FROM supervisor_sessions WHERE status='active'"
                        " ORDER BY created_at, rowid"
                    )
                ]
            for row in rows:
                session = _session_dict(row)
                result["checked"] += 1
                try:
                    self._tick_session(session, current, result)
                except Exception as exc:  # 单会话失败不影响其他会话
                    self._record_failure(session, exc, current, result)
            self._record_perf(
                "supervisor.tick",
                started_at,
                metadata={
                    "checked": result["checked"],
                    "started": len(result["started"]),
                    "completed": len(result["completed"]),
                    "errors": len(result["errors"]),
                },
            )
            return result

    def _tick_session(
        self,
        session: dict[str, Any],
        current: str,
        result: dict[str, Any],
    ) -> None:
        if _is_future(session.get("next_run_at"), current):
            return
        runs = self.writing_service.list_for_book(session["book_id"])
        latest = runs[0] if runs else None
        if latest is None:
            return
        if latest.get("status") != "approved":
            return
        if latest.get("mode") not in {"drafting", "revision"}:
            return
        if latest.get("id") == session.get("last_run_id") and not self._was_queued_by_supervisor(
            session["id"], latest["id"]
        ):
            return
        if (
            session["batches_started"] >= session["max_batches"]
            or session["chapters_started"] >= session["max_chapters"]
        ):
            self._complete(session, current, result)
            return
        remaining = session["max_chapters"] - session["chapters_started"]
        count = min(MAX_BATCH_CHAPTERS, remaining)
        if count <= 0:
            self._complete(session, current, result)
            return

        batch_number = session["batches_started"] + 1
        request_id = f"supervisor:{session['id']}:batch:{batch_number}"
        payload = {
            "run_id": latest["id"],
            "max_chapters": count,
            "max_total_chapters": count,
        }
        # 重试对账：同一 request_id 已有 continue_next 结果时直接补记会话，
        # 不再调用写作服务，避免同键异载荷冲突或重复排队。
        try:
            cached = self.store.run_command(request_id, "writing.run.continue_next", payload)
        except ConflictError:
            cached = None
        if cached is not None:
            cached_run_id = cached.get("id") if isinstance(cached, dict) else None
            if cached_run_id:
                self._apply_batch_success(
                    session,
                    run_id=cached_run_id,
                    parent_run_id=cached.get("parent_run_id") or latest["id"],
                    count=count,
                    batch_number=batch_number,
                    current=current,
                    result=result,
                )
                return
        try:
            run = self.writing_service.continue_next(
                latest["id"],
                request_id=request_id,
                max_chapters=count,
                max_total_chapters=count,
            )
        except ConflictError:
            if self._reconcile_batch_from_command(
                session,
                request_id=request_id,
                count=count,
                batch_number=batch_number,
                current=current,
                result=result,
                fallback_parent_run_id=latest["id"],
            ):
                return
            raise
        run_id = run.get("id") if isinstance(run, dict) else None
        if not run_id:
            raise RuntimeError("continue_next 未返回运行 ID")
        self._apply_batch_success(
            session,
            run_id=run_id,
            parent_run_id=run.get("parent_run_id") or latest["id"],
            count=count,
            batch_number=batch_number,
            current=current,
            result=result,
        )

    def _apply_batch_success(
        self,
        session: dict[str, Any],
        *,
        run_id: str,
        parent_run_id: str,
        count: int,
        batch_number: int,
        current: str,
        result: dict[str, Any],
    ) -> None:
        timestamp = current
        next_run_at = _add_seconds(timestamp, session["interval_seconds"])
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "UPDATE supervisor_sessions SET batches_started=?, chapters_started=?, last_run_id=?,"
                " last_error=NULL, consecutive_failures=0, next_run_at=?, updated_at=?"
                " WHERE id=? AND status='active'",
                (
                    batch_number,
                    session["chapters_started"] + count,
                    run_id,
                    next_run_at,
                    timestamp,
                    session["id"],
                ),
            )
            _insert_event(
                db,
                book_id=session["book_id"],
                kind="supervisor.batch_queued",
                session_id=session["id"],
                payload={
                    "run_id": run_id,
                    "parent_run_id": parent_run_id,
                    "chapters": count,
                    "batch": batch_number,
                },
                timestamp=timestamp,
            )
        result["started"].append(
            {"session_id": session["id"], "run_id": run_id, "chapters": count}
        )
        self._log(
            "info",
            "supervisor.batch_queued",
            session_id=session["id"],
            book_id=session["book_id"],
            run_id=run_id,
            chapters=count,
        )

    def _reconcile_batch_from_command(
        self,
        session: dict[str, Any],
        *,
        request_id: str,
        count: int,
        batch_number: int,
        current: str,
        result: dict[str, Any],
        fallback_parent_run_id: str,
    ) -> bool:
        """同一 request_id 的 continue_next 已成功但会话未更新时，补记会话状态。"""

        with self.store.transaction() as db:
            row = db.execute(
                "SELECT command_type, result_json FROM commands WHERE request_id=?",
                (request_id,),
            ).fetchone()
        if row is None or row["command_type"] != "writing.run.continue_next":
            return False
        try:
            cached = json.loads(row["result_json"])
        except (ValueError, TypeError):
            return False
        run_id = cached.get("id") if isinstance(cached, dict) else None
        if not run_id:
            return False
        self._apply_batch_success(
            session,
            run_id=run_id,
            parent_run_id=cached.get("parent_run_id") or fallback_parent_run_id,
            count=count,
            batch_number=batch_number,
            current=current,
            result=result,
        )
        return True

    def _was_queued_by_supervisor(self, session_id: str, run_id: str) -> bool:
        """判断某运行是否由本监督会话排队，用于允许其批准后继续下一批。"""

        with self.store.transaction() as db:
            rows = db.execute(
                "SELECT payload_json FROM events WHERE kind='supervisor.batch_queued'"
                " AND aggregate_type='supervisor_session' AND aggregate_id=?",
                (session_id,),
            ).fetchall()
        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
            except (ValueError, TypeError):
                continue
            if isinstance(payload, dict) and payload.get("run_id") == run_id:
                return True
        return False

    def _complete(
        self,
        session: dict[str, Any],
        current: str,
        result: dict[str, Any],
    ) -> None:
        timestamp = current
        with self.store.transaction(immediate=True) as db:
            changed = db.execute(
                "UPDATE supervisor_sessions SET status='completed', next_run_at=NULL, updated_at=?"
                " WHERE id=? AND status='active'",
                (timestamp, session["id"]),
            ).rowcount
            if changed:
                _insert_event(
                    db,
                    book_id=session["book_id"],
                    kind="supervisor.completed",
                    session_id=session["id"],
                    payload={
                        "batches_started": session["batches_started"],
                        "chapters_started": session["chapters_started"],
                    },
                    timestamp=timestamp,
                )
        if changed:
            result["completed"].append(
                {
                    "session_id": session["id"],
                    "batches_started": session["batches_started"],
                    "chapters_started": session["chapters_started"],
                }
            )
            self._log(
                "info",
                "supervisor.completed",
                session_id=session["id"],
                book_id=session["book_id"],
            )

    def _record_failure(
        self,
        session: dict[str, Any],
        exc: Exception,
        current: str,
        result: dict[str, Any],
    ) -> None:
        failures = int(session.get("consecutive_failures") or 0) + 1
        delay = min(
            float(session["backoff_seconds"]) * (2 ** (failures - 1)),
            MAX_BACKOFF_SECONDS,
        )
        next_run_at = _add_seconds(current, delay)
        status = "failed" if failures >= FAILURE_THRESHOLD else "active"
        error = str(exc)[:500]
        timestamp = current
        with self.store.transaction(immediate=True) as db:
            changed = db.execute(
                "UPDATE supervisor_sessions SET consecutive_failures=?, last_error=?,"
                " next_run_at=?, status=?, updated_at=? WHERE id=? AND status='active'",
                (failures, error, next_run_at, status, timestamp, session["id"]),
            ).rowcount
            if changed:
                _insert_event(
                    db,
                    book_id=session["book_id"],
                    kind="supervisor.tick_failed",
                    session_id=session["id"],
                    payload={
                        "error": error,
                        "consecutive_failures": failures,
                        "next_run_at": next_run_at,
                        "status": status,
                    },
                    timestamp=timestamp,
                )
        result["errors"].append(
            {
                "session_id": session["id"],
                "error": error,
                "consecutive_failures": failures,
            }
        )
        self._log(
            "warning",
            "supervisor.tick_failed",
            session_id=session["id"],
            book_id=session["book_id"],
            error=error,
            consecutive_failures=failures,
        )

    def run_forever(self, stop_event: Any, poll_seconds: float = 1.0) -> None:
        """后台线程辅助：周期调用 tick，直到 stop_event 被置位。"""

        while not stop_event.is_set():
            try:
                self.tick()
            except Exception as exc:
                self._log("error", "supervisor.loop_failed", error=str(exc))
            stop_event.wait(poll_seconds)
