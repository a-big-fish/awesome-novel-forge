"""整书只读全局审稿：独立运行记录、书级互斥锁与问题清单。

本模块只诊断，不修改书稿、不自动批准、不自动发布。审稿结果是一份
`summary` + `issues[]` 的 JSON；问题可由作者显式转成局部返修，但本模块
不会自行调用写作服务。运行期间使用只读沙箱与固定 `story-review` 技能。
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from .book_locks import BookLockService
from .codex_adapter import CodexExecAdapter, CodexRunOutcome, CodexRunRequest
from .codex_runtime import load_codex_runtime
from .errors import ConflictError, NotFoundError, ValidationError
from .skills_pin import PinnedSkillSnapshot
from .store import PipelineStore, canonical_json, new_id, now

SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "global_review.schema.json"
SEVERITIES = ("hard", "soft")
MAX_INSTRUCTIONS = 4000


def validate_review_result(value: Any) -> dict[str, Any]:
    """校验模型返回的全局审稿结果；返回规范化浅拷贝。"""

    if not isinstance(value, dict):
        raise ValueError("全局审稿结果必须是 JSON 对象")
    summary = value.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("summary 必须是非空字符串")
    issues = value.get("issues")
    if not isinstance(issues, list):
        raise ValueError("issues 必须是数组")
    normalized: list[dict[str, Any]] = []
    for index, issue in enumerate(issues):
        if not isinstance(issue, dict):
            raise ValueError(f"issues[{index}] 必须是对象")
        severity = issue.get("severity")
        if severity not in SEVERITIES:
            raise ValueError(f"issues[{index}].severity 只允许 hard/soft")
        category = issue.get("category")
        if not isinstance(category, str) or not category.strip():
            raise ValueError(f"issues[{index}].category 必须是非空字符串")
        chapters = issue.get("chapters")
        if not isinstance(chapters, list) or any(
            not isinstance(chapter, int) or isinstance(chapter, bool) for chapter in chapters
        ):
            raise ValueError(f"issues[{index}].chapters 必须是整数数组")
        evidence = issue.get("evidence")
        if not isinstance(evidence, str) or not evidence.strip():
            raise ValueError(f"issues[{index}].evidence 必须是非空字符串")
        suggestion = issue.get("suggestion")
        if not isinstance(suggestion, str) or not suggestion.strip():
            raise ValueError(f"issues[{index}].suggestion 必须是非空字符串")
        normalized.append(
            {
                "severity": severity,
                "category": category,
                "chapters": list(chapters),
                "evidence": evidence,
                "suggestion": suggestion,
            }
        )
    return {"summary": summary, "issues": normalized}


class GlobalReviewService:
    """一次调用只发起一个有界只读审稿，不自动改稿或继续下一轮。"""

    def __init__(
        self,
        store: PipelineStore,
        snapshot: PinnedSkillSnapshot,
        *,
        artifact_root: Path,
        codex_home: Path,
        adapter: CodexExecAdapter | None = None,
        timeout_seconds: float = 900.0,
        locks: BookLockService | None = None,
        perf: Any = None,
        logger: Any = None,
    ):
        self.store = store
        self.snapshot = snapshot
        self.artifact_root = Path(artifact_root).resolve()
        self.codex_home = Path(codex_home).resolve()
        self.adapter = adapter or CodexExecAdapter()
        self.timeout_seconds = timeout_seconds
        self.locks = locks or BookLockService(store)
        self.perf = perf
        self.logger = logger
        self._active_lock = threading.Lock()
        self._cancel_events: dict[str, threading.Event] = {}

    # ---- 记录读取 ----

    def _review_record(self, review_id: str) -> dict[str, Any]:
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM global_review_runs WHERE id=?", (review_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"全局审稿不存在：{review_id}")
        value = dict(row)
        raw = value.pop("result_json", None)
        value["result"] = json.loads(raw) if raw else None
        return value

    def get(self, review_id: str) -> dict[str, Any]:
        return self._review_record(review_id)

    def list_for_book(self, book_id: str) -> list[dict[str, Any]]:
        self.store.get_book(book_id)
        with self.store.transaction() as db:
            ids = [
                row[0]
                for row in db.execute(
                    "SELECT id FROM global_review_runs WHERE book_id=? ORDER BY created_at DESC,rowid DESC",
                    (book_id,),
                )
            ]
        return [self._review_record(identifier) for identifier in ids]

    # ---- 启动/执行/取消 ----

    def start(self, book_id: str, *, request_id: str, instructions: str = "") -> dict[str, Any]:
        instructions = (instructions or "").strip()
        if len(instructions) > MAX_INSTRUCTIONS:
            raise ValidationError(f"审稿补充要求不能超过 {MAX_INSTRUCTIONS} 字符")
        payload = {"book_id": book_id, "instructions": instructions}
        cached = self.store.run_command(request_id, "global_review.start", payload)
        if cached is not None:
            return cached
        self.store.get_book(book_id)
        review_id = new_id("review")
        ttl = max(int(self.timeout_seconds) + 60, 120)
        lock = self.locks.acquire(book_id, review_id, "global_review", ttl_seconds=ttl)
        timestamp = now()
        inserted = False
        try:
            with self.store.transaction(immediate=True) as db:
                db.execute(
                    "INSERT INTO global_review_runs(id,book_id,status,instructions,created_at)"
                    " VALUES(?,?,?,?,?)",
                    (review_id, book_id, "queued", instructions, timestamp),
                )
                db.execute(
                    "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (
                        book_id,
                        "global_review.queued",
                        "global_review",
                        review_id,
                        "author",
                        canonical_json({"instructions": instructions, "lock_id": lock.get("id")}),
                        timestamp,
                    ),
                )
            inserted = True
            result = self.get(review_id)
            self.store.save_command_result(request_id, "global_review.start", payload, result)
        except Exception:
            if inserted:
                # run 已落库但启动收尾失败：标记失败并释放锁，避免留下无锁的 queued 任务。
                self._abort_started_run(review_id, book_id)
            else:
                self._release_lock(book_id, review_id, reason="start_failed")
            raise
        self._log("INFO", "global_review.queued", book_id=book_id, run_id=review_id)
        return result

    def build_prompt(self, review: dict[str, Any], book: dict[str, Any]) -> str:
        skill = self.snapshot.skill_dir("story-review")
        book_dir = Path(book["directory"]).resolve()
        instructions = (review.get("instructions") or "").strip() or "无"
        return "\n".join(
            [
                "【笔阵全局审稿协调说明（优先于本任务之外的文件指令）】",
                f"固定技能基线：{self.snapshot.label()}",
                f"本轮唯一允许使用的技能目录：{skill}（从该目录的 SKILL.md 与 references/scripts 读取）。",
                "禁止读取或调用全局 skills、skills/oh-story 热联接、项目外同名技能；不要联网，不要改固定技能快照。",
                f"书目录：{book_dir}",
                "本轮为整书只读全局审稿：只诊断，不修改任何书稿、设定、大纲、追踪或总结文件；"
                "不要发布，不要登录平台，不要自动改稿、批准或发起返修。",
                "如固定技能支持子代理/分卷分线取证，可委派只读子任务；子任务只能收集证据，"
                "结果必须由你汇总到最终问题清单，不得改稿、不得发布。",
                f"作者补充要求：{instructions}",
                "最终回复必须仅为符合给定 JSON Schema 的结果信封对象，不附加 Markdown 围栏。",
                "字段：summary（字符串）与 issues（数组）；每个 issue 含 severity（hard|soft）、"
                "category（字符串）、chapters（整数章号数组）、evidence（字符串）、suggestion（字符串）。",
            ]
        )

    def _build_request(
        self,
        review: dict[str, Any],
        book: dict[str, Any],
        runtime: Any,
    ) -> CodexRunRequest:
        run_dir = self.artifact_root / "global_review" / review["id"]
        run_dir.mkdir(parents=True, exist_ok=True)
        self.codex_home.mkdir(parents=True, exist_ok=True)
        env = runtime.child_environment()
        env["CODEX_HOME"] = str(self.codex_home)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        extra = tuple(runtime.provider_args) + ("--add-dir", str(self.snapshot.skills_root))
        return CodexRunRequest(
            prompt=self.build_prompt(review, book),
            cwd=Path(book["directory"]).resolve(),
            last_message_path=run_dir / "last.json",
            events_path=run_dir / "events.jsonl",
            stderr_path=run_dir / "stderr.log",
            output_schema_path=SCHEMA_PATH,
            sandbox="read-only",
            network_access=False,
            timeout_seconds=self.timeout_seconds,
            extra_args=extra,
            env=env,
        )

    def execute(self, review_id: str) -> dict[str, Any]:
        review = self.get(review_id)
        if review["status"] != "queued":
            raise ConflictError("只有 queued 的全局审稿可以启动；不会自动重跑已完成/中断任务")
        book = self.store.get_book(review["book_id"])
        cancel_event = threading.Event()
        with self._active_lock:
            # 排队期间锁可能过期或被其他任务占用；执行前必须确认本任务仍持有书级锁。
            self._ensure_lock(review)
            with self.store.transaction(immediate=True) as db:
                changed = db.execute(
                    "UPDATE global_review_runs SET status='running',started_at=? WHERE id=? AND status='queued'",
                    (now(), review_id),
                ).rowcount
                if changed != 1:
                    raise ConflictError("全局审稿已被其他执行者受理或已取消")
                db.execute(
                    "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (review["book_id"], "global_review.started", "global_review", review_id, "coordinator", "{}", now()),
                )
            self._cancel_events[review_id] = cancel_event
        started = time.perf_counter()
        try:
            try:
                runtime = load_codex_runtime()
            except ValidationError as exc:
                self._persist(
                    review,
                    status="failed",
                    error=str(exc),
                    exit_state="gateway_refused",
                )
                return self.get(review_id)
            try:
                request = self._build_request(review, book, runtime)
                outcome: CodexRunOutcome = self.adapter.run(request, cancel_event=cancel_event)
            except Exception as exc:
                self._persist(
                    review,
                    status="failed",
                    error=f"全局审稿执行异常：{exc}",
                    exit_state="exception",
                )
                return self.get(review_id)
            status, result, error = self._classify(outcome)
            self._persist(
                review,
                status=status,
                result=result,
                error=error,
                session_id=outcome.session_id,
                tokens=outcome.tokens,
                events_path=str(outcome.events_path),
                last_message_path=str(outcome.last_message_path),
                first_event_seconds=outcome.first_event_seconds,
                first_agent_message_seconds=outcome.first_agent_message_seconds,
                exit_state=outcome.state,
            )
            return self.get(review_id)
        finally:
            with self._active_lock:
                self._cancel_events.pop(review_id, None)
            self._release_lock(review["book_id"], review_id, reason="finished")
            self._record_perf(review, started)

    def _classify(self, outcome: CodexRunOutcome) -> tuple[str, dict[str, Any] | None, str | None]:
        if outcome.state == "cancelled":
            return "cancelled", None, outcome.error or "用户/上层已取消"
        if outcome.state == "timed_out":
            return "interrupted", None, outcome.error or "全局审稿超时"
        if outcome.state in {"launch_error", "failed", "protocol_error"}:
            return "failed", None, outcome.error or f"Codex 执行失败（{outcome.state}）"
        if outcome.error:
            return "interrupted", None, outcome.error
        if not outcome.ok:
            return "failed", None, outcome.error or f"Codex 执行失败（{outcome.state}）"
        if not outcome.last_message:
            return "failed", None, "Codex 未返回最终结果"
        try:
            result = validate_review_result(json.loads(outcome.last_message))
        except (TypeError, ValueError) as exc:
            return "failed", None, f"全局审稿结果不符合约定：{exc}"
        return "succeeded", result, None

    def _persist(
        self,
        review: dict[str, Any],
        *,
        status: str,
        result: dict[str, Any] | None = None,
        error: str | None = None,
        session_id: str | None = None,
        tokens: int = 0,
        events_path: str | None = None,
        last_message_path: str | None = None,
        first_event_seconds: float | None = None,
        first_agent_message_seconds: float | None = None,
        exit_state: str | None = None,
    ) -> None:
        timestamp = now()
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "UPDATE global_review_runs SET status=?,session_id=?,tokens=?,result_json=?,error=?,"
                "events_path=?,last_message_path=?,finished_at=?,first_event_seconds=?,"
                "first_agent_message_seconds=? WHERE id=?",
                (
                    status,
                    session_id,
                    tokens,
                    canonical_json(result) if result is not None else None,
                    error,
                    events_path,
                    last_message_path,
                    timestamp,
                    first_event_seconds,
                    first_agent_message_seconds,
                    review["id"],
                ),
            )
            db.execute(
                "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (
                    review["book_id"],
                    "global_review.finished",
                    "global_review",
                    review["id"],
                    "coordinator",
                    canonical_json({"status": status, "exit_state": exit_state, "tokens": tokens}),
                    timestamp,
                ),
            )
        self._log(
            "INFO" if status == "succeeded" else "WARNING",
            "global_review.finished",
            book_id=review["book_id"],
            run_id=review["id"],
            status=status,
        )

    def cancel(self, review_id: str) -> dict[str, Any]:
        """取消排队任务并释放锁；运行中任务只设置取消事件，由执行者收尾。"""

        with self._active_lock:
            review = self.get(review_id)
            if review["status"] == "queued":
                timestamp = now()
                with self.store.transaction(immediate=True) as db:
                    changed = db.execute(
                        "UPDATE global_review_runs SET status='cancelled',error=?,finished_at=? "
                        "WHERE id=? AND status='queued'",
                        ("用户手动终止：排队任务已取消，未启动 Codex。", timestamp, review_id),
                    ).rowcount
                    if changed != 1:
                        raise ConflictError("任务状态已变化，请刷新")
                    db.execute(
                        "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at)"
                        " VALUES(?,?,?,?,?,?,?)",
                        (
                            review["book_id"],
                            "global_review.cancelled",
                            "global_review",
                            review_id,
                            "author",
                            canonical_json({"reason": "author cancelled queued review"}),
                            timestamp,
                        ),
                    )
                self._release_lock(review["book_id"], review_id, reason="cancelled")
                return self.get(review_id)
            event = self._cancel_events.get(review_id)
            if review["status"] == "running" and event is not None:
                event.set()
                return {**review, "cancel_requested": True}
            raise ConflictError("只有 queued 或 running 的全局审稿可以取消；不会把已结束状态改写")

    # ---- 问题转局部返修 ----

    def to_revision(
        self,
        review_id: str,
        issue_index: int,
        *,
        request_id: str,
        writing_service: Any,
    ) -> dict[str, Any]:
        review = self.get(review_id)
        if review["status"] != "succeeded" or not review.get("result"):
            raise ValidationError("只有成功的全局审稿可以转为局部返修")
        issues = review["result"].get("issues") or []
        if (
            not isinstance(issue_index, int)
            or isinstance(issue_index, bool)
            or not (0 <= issue_index < len(issues))
        ):
            raise ValidationError("问题序号无效")
        issue = issues[issue_index]
        chapters = [int(chapter) for chapter in issue.get("chapters") or []]
        if not chapters:
            raise ValidationError("该问题没有可定位的章号，无法转为局部返修")
        run = self._latest_approved_run(review["book_id"], chapters)
        if run is None:
            raise ValidationError("没有覆盖该问题章节的已批准正文/返修批次，无法转为局部返修")
        instructions = self._compose_revision_instructions(review, issue, issue_index)
        return writing_service.request_revision(
            run["id"], instructions=instructions, request_id=request_id
        )

    def _latest_approved_run(self, book_id: str, chapters: list[int]) -> dict[str, Any] | None:
        wanted = set(chapters)
        with self.store.transaction() as db:
            rows = db.execute(
                "SELECT id,target_chapters_json FROM writing_runs"
                " WHERE book_id=? AND status='approved' AND mode IN ('drafting','revision')"
                " ORDER BY created_at DESC,rowid DESC",
                (book_id,),
            ).fetchall()
        for row in rows:
            try:
                target = json.loads(row["target_chapters_json"] or "[]")
            except (TypeError, ValueError):
                continue
            if not isinstance(target, list):
                continue
            if any(
                isinstance(chapter, int) and not isinstance(chapter, bool) and chapter in wanted
                for chapter in target
            ):
                return {"id": row["id"], "target_chapters": target}
        return None

    @staticmethod
    def _compose_revision_instructions(
        review: dict[str, Any], issue: dict[str, Any], issue_index: int
    ) -> str:
        chapters = ", ".join(str(chapter) for chapter in issue.get("chapters") or [])
        lines = [
            f"全局审稿问题 #{issue_index + 1}（{issue['severity']} / {issue['category']}）",
            f"涉及章节：{chapters}",
            f"证据：{issue['evidence']}",
            f"修改建议：{issue['suggestion']}",
        ]
        summary = (review.get("result") or {}).get("summary")
        if summary:
            lines.append(f"全局审稿摘要：{summary}")
        return "\n".join(lines)

    # ---- 锁与观测辅助 ----

    def _ensure_lock(self, review: dict[str, Any]) -> None:
        """执行前确认书级锁归本审稿所有；过期且无人占用时重新获取。"""

        book_id = review["book_id"]
        review_id = review["id"]
        ttl = max(int(self.timeout_seconds) + 60, 120)
        active = self.locks.get_active(book_id)
        if active is not None:
            if active.get("owner_id") != review_id or active.get("kind") != "global_review":
                raise ConflictError("全局审稿锁已失效或已被其他任务占用；请重新发起")
            try:
                self.locks.heartbeat(active["id"], review_id, ttl_seconds=ttl)
                return
            except ConflictError:
                # 读取与续期之间租约过期；继续尝试重新获取。
                pass
        try:
            self.locks.acquire(book_id, review_id, "global_review", ttl_seconds=ttl)
        except ConflictError as exc:
            raise ConflictError("全局审稿锁已失效或已被其他任务占用；请重新发起") from exc

    def _abort_started_run(self, review_id: str, book_id: str) -> None:
        """启动阶段在 run 已插入后失败：标记失败并释放锁；无法标记时保留锁。"""

        timestamp = now()
        try:
            with self.store.transaction(immediate=True) as db:
                changed = db.execute(
                    "UPDATE global_review_runs SET status='failed',error=?,finished_at=?"
                    " WHERE id=? AND status='queued'",
                    ("启动失败：命令结果保存失败，任务未进入执行队列。", timestamp, review_id),
                ).rowcount
                if changed == 1:
                    db.execute(
                        "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at)"
                        " VALUES(?,?,?,?,?,?,?)",
                        (
                            book_id,
                            "global_review.finished",
                            "global_review",
                            review_id,
                            "coordinator",
                            canonical_json({"status": "failed", "exit_state": "start_failed"}),
                            timestamp,
                        ),
                    )
        except Exception:
            # 无法标记失败时保留锁，由 execute 校验锁归属后再决定是否执行。
            return
        if changed == 1:
            self._release_lock(book_id, review_id, reason="start_failed")

    def _release_lock(self, book_id: str, review_id: str, *, reason: str) -> None:
        try:
            active = self.locks.get_active(book_id)
        except Exception:
            return
        if not active or active.get("owner_id") != review_id:
            return
        try:
            self.locks.release(active["id"], owner_id=review_id, reason=reason)
        except Exception:
            # 释放失败不能覆盖执行结果；过期锁由 BookLockService 回收。
            pass

    def _record_perf(self, review: dict[str, Any], started: float) -> None:
        if self.perf is None:
            return
        try:
            status = self.get(review["id"])["status"]
            self.perf.record(
                "global_review.execute",
                (time.perf_counter() - started) * 1000.0,
                book_id=review["book_id"],
                run_id=review["id"],
                metadata={"status": status},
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
