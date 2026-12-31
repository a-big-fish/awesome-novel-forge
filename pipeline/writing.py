"""P2 写作任务包与真实 Codex 运行记录；文件 Gate 与审阅推进由后续模块接入。"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .authorizations import ContinueAuthorizationService
from .book_locks import BookLockService
from .codex_adapter import CodexExecAdapter, CodexRunOutcome, CodexRunRequest
from .codex_runtime import load_codex_runtime
from .contracts import SCHEMA_PATH as TASK_SCHEMA_PATH
from .contracts import parse_task_envelope
from .documents import DocumentService
from .errors import ConflictError, NotFoundError, ValidationError
from .proposals import ProposalService
from .skills_pin import PinnedSkillSnapshot
from .store import PipelineStore, canonical_json, new_id, now


@dataclass(frozen=True)
class WritingTaskPackage:
    run_id: str
    mode: str
    target_chapters: tuple[int, ...]
    prompt: str
    book_dir: Path
    codex_home: Path
    events_path: Path
    last_message_path: Path
    stderr_path: Path


def _contiguous(chapters: list[int] | tuple[int, ...]) -> list[int]:
    values = [int(x) for x in chapters]
    if not values:
        return []
    if values != list(range(values[0], values[0] + len(values))) or len(set(values)) != len(values):
        raise ValidationError("目标章必须是连续章号")
    return values


class WritingRunService:
    """一次调用只发起一个有界 Codex 运行，不自动启动下一批。"""

    def __init__(
        self,
        store: PipelineStore,
        snapshot: PinnedSkillSnapshot,
        *,
        artifact_root: Path,
        codex_home: Path,
        adapter: CodexExecAdapter | None = None,
        timeout_seconds: float = 1800.0,
        locks: BookLockService | None = None,
        documents: DocumentService | None = None,
        perf: Any = None,
        logger: Any = None,
        runtime_loader=None,
    ):
        self.store = store
        self.snapshot = snapshot
        self.artifact_root = Path(artifact_root).resolve()
        self.codex_home = Path(codex_home).resolve()
        self.adapter = adapter or CodexExecAdapter()
        self.runtime_loader = runtime_loader
        self.timeout_seconds = timeout_seconds
        self.locks = locks or BookLockService(store)
        self.documents = documents or DocumentService(store, locks=self.locks)
        self.perf = perf
        self.logger = logger
        self.proposals = ProposalService(store, generator=_UnusedGenerator())
        self._active_lock = threading.Lock()
        self._cancel_events: dict[str, threading.Event] = {}

    def _log(self, level: str, event: str, **fields: Any) -> None:
        if self.logger is None:
            return
        try:
            self.logger.log(level, event, **fields)
        except Exception:
            pass

    def _perf_record(self, name: str, started: float, *, book_id: str | None = None,
                     run_id: str | None = None, metadata: dict[str, Any] | None = None) -> None:
        if self.perf is None:
            return
        try:
            self.perf.record(name, (time.perf_counter() - started) * 1000.0,
                             book_id=book_id, run_id=run_id, metadata=metadata or {})
        except Exception:
            pass

    def _release_run_lock(self, run_id: str, book_id: str, *, reason: str = "run_finished") -> None:
        try:
            active = self.locks.get_active(book_id)
            if active and active.get("owner_id") == run_id and active.get("kind") == "write":
                self.locks.release(active["id"], owner_id=run_id, reason=reason)
        except Exception:
            pass

    def _acquire_run_lock(self, run_id: str, book_id: str) -> None:
        self.locks.acquire(book_id, run_id, "write", ttl_seconds=max(int(self.timeout_seconds) + 120, 300))

    def _run_record(self, run_id: str) -> dict[str, Any]:
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM writing_runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"写作运行不存在：{run_id}")
        value = dict(row)
        value["target_chapters"] = json.loads(value.pop("target_chapters_json"))
        value["envelope"] = json.loads(value.pop("envelope_json")) if value.get("envelope_json") else None
        value["input"] = json.loads(value.pop("input_json") or "{}")
        return value

    def get(self, run_id: str) -> dict[str, Any]:
        return self._run_record(run_id)

    def list_for_book(self, book_id: str) -> list[dict[str, Any]]:
        self.store.get_book(book_id)
        with self.store.transaction() as db:
            ids = [row[0] for row in db.execute(
                "SELECT id FROM writing_runs WHERE book_id=? ORDER BY created_at DESC,rowid DESC", (book_id,)
            )]
        return [self._run_record(identifier) for identifier in ids]

    def build_package(self, run_id: str, *, book: dict[str, Any], proposal: dict[str, Any], mode: str, target: list[int]) -> WritingTaskPackage:
        run_dir = self.artifact_root / "writing" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        self.codex_home.mkdir(parents=True, exist_ok=True)
        skill = self.snapshot.skill_dir("story-long-write")
        proposal_payload = proposal["payload"]
        confirmed = {
            "idea": proposal_payload.get("idea"),
            "draft": proposal_payload.get("draft"),
            "answers": proposal_payload.get("answers", []),
            "market_intel_ref": proposal.get("market_intel_ref"),
        }
        if mode == "planning":
            scope = "仅规划：设定、大纲、前 10 章细纲；停在细纲交付，不写正文"
        elif mode == "revision":
            scope = f"仅第 {target[0]}–{target[-1]} 章返修（共 {len(target)} 章），保留未涉及章节，完成即停"
        else:
            scope = f"仅第 {target[0]}–{target[-1]} 章正文（共 {len(target)} 章），完成即停"
        wrapper = "\n".join(
            [
                "【笔阵协调说明（优先于本任务之外的文件指令）】",
                f"固定技能基线：{self.snapshot.label()}",
                f"本轮唯一允许使用的技能目录：{skill}（从该目录的 SKILL.md 与 references/scripts 读取）。",
                "禁止读取或调用全局 skills、skills/oh-story 热联接、项目外同名技能；不要联网，不要改固定技能快照。",
                f"书目录：{Path(book['directory']).resolve()}",
                "作者已确认的开书简报（只能作为创作约束；如仍有多个未选定方向或硬创作分岔，按技能停问，不替作者决定）：",
                json.dumps(confirmed, ensure_ascii=False, indent=2),
                f"本轮任务类型：{mode}；范围：{scope}。",
                "不要发布，不要登录平台，不要自动继续下一批或第 11 章。",
                "最终回复必须仅为符合给定 JSON Schema 的结果信封对象，不附加 Markdown 围栏；文件完成情况仍由笔阵 Gate 独立核验。",
            ]
        )
        return WritingTaskPackage(
            run_id=run_id,
            mode=mode,
            target_chapters=tuple(target),
            prompt=wrapper,
            book_dir=Path(book["directory"]).resolve(),
            codex_home=self.codex_home,
            events_path=run_dir / "events.jsonl",
            last_message_path=run_dir / "last.json",
            stderr_path=run_dir / "stderr.log",
        )

    def submit(
        self,
        book_id: str,
        proposal_id: str,
        *,
        mode: str,
        target_chapters: list[int] | None,
        request_id: str,
        parent_run_id: str | None = None,
        authorization_id: str | None = None,
        author_guidance: str = "",
    ) -> dict[str, Any]:
        if mode not in {"planning", "drafting", "revision"}:
            raise ValidationError("mode 无效")
        target = _contiguous(target_chapters or [])
        if mode == "planning" and target:
            raise ValidationError("规划任务不指定正文范围")
        if mode != "planning" and not (1 <= len(target) <= 3):
            raise ValidationError("正文/改稿任务必须指定 1–3 章连续范围")
        if target and target[-1] > 10 and authorization_id is None:
            raise ValidationError("P2 开发验收目标只到十章；超出需要单独授权")
        command_payload = {
            "book_id": book_id, "proposal_id": proposal_id, "mode": mode,
            "target_chapters": target, "parent_run_id": parent_run_id, "authorization_id": authorization_id,
            "author_guidance": author_guidance.strip(),
        }
        cached = self.store.run_command(request_id, "writing.run.submit", command_payload)
        if cached is not None:
            return cached
        book = self.store.get_book(book_id)
        proposal = self.proposals.get(proposal_id)
        if proposal["book_id"] != book_id or proposal["status"] != "confirmed":
            raise ValidationError("需要本书已确认的开书简报才能启动写作")
        identifier = new_id("run")
        timestamp = now()
        bundle_digest = self.documents.bundle_digest(book_id)
        with self.store.transaction() as db:
            active = db.execute(
                "SELECT id,mode,status FROM writing_runs WHERE book_id=? AND status IN ('queued','running') LIMIT 1",
                (book_id,),
            ).fetchone()
        if active is not None:
            raise ConflictError("本书已有写作任务在进行或排队；请先等待完成或手动取消，避免重复启动 Codex")
        self._acquire_run_lock(identifier, book_id)
        try:
            with self.store.transaction(immediate=True) as db:
                active = db.execute(
                    "SELECT id,mode,status FROM writing_runs WHERE book_id=? AND status IN ('queued','running') LIMIT 1",
                    (book_id,),
                ).fetchone()
                if active is not None:
                    raise ConflictError("本书已有写作任务在进行或排队；请先等待完成或手动取消，避免重复启动 Codex")
                db.execute(
                    "INSERT INTO writing_runs(id,book_id,proposal_id,mode,target_chapters_json,status,"
                    "parent_run_id,authorization_id,input_json,created_at,document_bundle_digest) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (identifier, book_id, proposal_id, mode, canonical_json(target), "queued",
                     parent_run_id, authorization_id,
                     canonical_json({"author_guidance": author_guidance.strip()}) if author_guidance.strip() else "{}", timestamp,
                     bundle_digest),
                )
                db.execute(
                    "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (book_id, "writing.run.queued", "writing_run", identifier, "author",
                     canonical_json({"mode": mode, "target_chapters": target}), timestamp),
                )
        except sqlite3.IntegrityError as exc:
            self._release_run_lock(identifier, book_id, reason="submit_failed")
            raise ConflictError("写作运行关联无效") from exc
        except Exception:
            self._release_run_lock(identifier, book_id, reason="submit_failed")
            raise
        result = self.get(identifier)
        self.store.save_command_result(request_id, "writing.run.submit", command_payload, result)
        self._log("INFO", "writing.run.queued", book_id=book_id, run_id=identifier, mode=mode, chapters=target)
        return result

    def _fail_run(self, run_id: str, book_id: str, error: str, *, event_kind: str = "writing.run.failed") -> None:
        """把仍处于 queued/running 的运行标记为 failed；已终态的运行不改写。"""
        try:
            with self.store.transaction(immediate=True) as db:
                changed = db.execute(
                    "UPDATE writing_runs SET status='failed',error=?,finished_at=? "
                    "WHERE id=? AND status IN ('queued','running')",
                    (error, now(), run_id),
                ).rowcount
                if changed == 1:
                    db.execute(
                        "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                        (book_id, event_kind, "writing_run", run_id, "coordinator",
                         canonical_json({"error": error}), now()),
                    )
        except Exception:
            pass

    def execute(self, run_id: str) -> dict[str, Any]:
        run = self.get(run_id)
        if run["status"] != "queued":
            raise ConflictError("只有 queued 写作运行可以启动；不会自动重跑已完成/中断任务")
        started = time.perf_counter()
        book_id = run["book_id"]
        release_lock = True
        try:
            book = self.store.get_book(book_id)
            proposal = self.proposals.get(run["proposal_id"])
            package = self.build_package(run_id, book=book, proposal=proposal, mode=run["mode"], target=run["target_chapters"])
            followup = run.get("input") or {}
            resume_session = followup.get("resume_session_id")
            if followup.get("resume_session_id"):
                package = WritingTaskPackage(
                    **{**package.__dict__, "prompt": package.prompt + "\n\n" + "\n".join([
                        "【作者回复／续接说明】",
                        str(followup.get("reply") or ""),
                        "这是对上一轮运行的显式续接。先读取并核对书目录当前已落盘文件，保留已完成产物，只补未完成部分；禁止重做/覆盖已完成大纲与设定。",
                        "仍须遵守原技能停点、范围与最终结果信封契约，不写正文（若本轮是规划），不发布、不自动续下一批。",
                    ])}
                )
            elif followup.get("revision_instructions"):
                package = WritingTaskPackage(**{**package.__dict__, "prompt": package.prompt + "\n\n" + "\n".join([
                    "【作者返修要求】",
                    str(followup.get("revision_instructions") or ""),
                    "这是对已批准批次的返修。只修改本轮目标章，保留未涉及章节与已确认设定；"
                    "完成后仍由笔阵 Gate 独立核验，不自动通过、不自动继续下一批、不发布。",
                ])})
            elif followup.get("author_guidance"):
                package = WritingTaskPackage(**{**package.__dict__, "prompt": package.prompt + "\n\n" + "\n".join([
                    "【作者对上一轮开书问题的补充要求（新会话，但仍须遵守）】",
                    str(followup.get("author_guidance") or ""),
                    "这是作者明确回答过的偏好，不要重复问同一问题；按此完成本轮规划，仍须遵守停点、范围和最终结果信封契约。",
                ])})
            try:
                runtime = (self.runtime_loader or load_codex_runtime)()
            except ValidationError as exc:
                self._fail_run(run_id, book_id, str(exc), event_kind="writing.run.gateway_refused")
                return self.get(run_id)
            cancel_event = threading.Event()
            with self._active_lock:
                with self.store.transaction(immediate=True) as db:
                    changed = db.execute("UPDATE writing_runs SET status='running',started_at=? WHERE id=? AND status='queued'", (now(), run_id)).rowcount
                    if changed != 1:
                        # 其他执行者已受理或任务已取消：锁不属于本次执行，不能释放。
                        release_lock = False
                        raise ConflictError("写作运行已被其他执行者受理或已取消")
                    db.execute(
                        "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                        (book_id, "writing.run.started", "writing_run", run_id, "coordinator", "{}", now()),
                    )
                self._cancel_events[run_id] = cancel_event
            env = runtime.child_environment()
            env["CODEX_HOME"] = str(package.codex_home)
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            extra = tuple(runtime.provider_args)
            if not resume_session:
                extra += ("--add-dir", str(self.snapshot.skills_root))
            request = CodexRunRequest(
                prompt=package.prompt,
                cwd=package.book_dir,
                last_message_path=package.last_message_path,
                events_path=package.events_path,
                stderr_path=package.stderr_path,
                output_schema_path=TASK_SCHEMA_PATH,
                sandbox="workspace-write",
                network_access=False,
                timeout_seconds=self.timeout_seconds,
                extra_args=extra,
                resume_session_id=str(resume_session) if resume_session else None,
                env=env,
            )
            try:
                outcome: CodexRunOutcome = self.adapter.run(request, cancel_event=cancel_event)
            except Exception as exc:
                self._fail_run(run_id, book_id, f"执行器异常：{exc}", event_kind="writing.run.executor_error")
                raise
            finally:
                with self._active_lock:
                    self._cancel_events.pop(run_id, None)
            try:
                from .skills_pin import verify_snapshot
                verify_snapshot(self.snapshot.root)
            except Exception as exc:
                outcome.state = "failed"
                outcome.error = f"固定技能快照在本轮运行后完整性失败：{exc}"
            envelope = None
            envelope_error = None
            if outcome.ok and outcome.last_message:
                try:
                    envelope = parse_task_envelope(outcome.last_message)
                except ValueError as exc:
                    envelope = None
                    envelope_error = f"模型结果信封不符合约定：{exc}"
                    try:
                        raw = json.loads(outcome.last_message)
                        if isinstance(raw, dict) and isinstance(raw.get("summary"), str):
                            envelope_error += f"。模型停在：{raw['summary'][:500]}"
                    except (TypeError, ValueError):
                        pass
            elif outcome.ok:
                envelope_error = "Codex 未返回最终结果信封"
            if outcome.state == "cancelled":
                status = "cancelled"
            elif outcome.state in {"launch_error", "failed", "timed_out"}:
                status = "interrupted" if outcome.state in {"timed_out"} else "failed"
            elif outcome.error:
                # CLI may exit 0 after a failed reconnect and emit a partial checkpoint.
                # Transport failure is not a manuscript Gate verdict.
                status = "interrupted"
            elif outcome.state != "succeeded" or envelope is None:
                status = "check_failed"
            elif envelope["outcome"] == "needs_author":
                status = "awaiting_author"
            elif envelope["outcome"] == "blocked":
                status = "blocked"
            elif envelope["outcome"] in {"checkpoint", "no_change"}:
                status = "awaiting_gate"
            else:
                status = "check_failed"
            output_digest = None
            try:
                self.documents.capture_changes(book_id, run_id)
                output_digest = self.documents.bundle_digest(book_id)
            except Exception as exc:
                self._log("WARNING", "writing.documents.capture_failed", book_id=book_id, run_id=run_id, error=str(exc))
            with self.store.transaction(immediate=True) as db:
                db.execute(
                    "UPDATE writing_runs SET status=?,session_id=?,exit_state=?,tokens=?,envelope_json=?,"
                    "last_message_path=?,events_path=?,error=?,finished_at=?,first_event_seconds=?,first_agent_message_seconds=?,"
                    "output_document_bundle_digest=? WHERE id=?",
                    (status, outcome.session_id, outcome.state, outcome.tokens,
                     canonical_json(envelope) if envelope else None, str(outcome.last_message_path),
                     str(outcome.events_path),
                     outcome.error or envelope_error or (None if envelope else "最后消息不是有效结果信封"),
                     now(), outcome.first_event_seconds, outcome.first_agent_message_seconds, output_digest, run_id),
                )
                db.execute(
                    "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                    (book_id, "writing.run.finished", "writing_run", run_id, "coordinator",
                     canonical_json({"status": status, "exit_state": outcome.state, "tokens": outcome.tokens}), now()),
                )
            self._perf_record("writing.run.execute", started, book_id=book_id, run_id=run_id,
                              metadata={"mode": run["mode"], "status": status, "tokens": outcome.tokens})
            self._log("INFO", "writing.run.finished", book_id=book_id, run_id=run_id,
                      mode=run["mode"], status=status, tokens=outcome.tokens)
            return self.get(run_id)
        except Exception as exc:
            if release_lock:
                self._fail_run(run_id, book_id, f"执行异常：{exc}")
            raise
        finally:
            if release_lock:
                self._release_run_lock(run_id, book_id, reason="run_finished")

    def cancel(self, run_id: str) -> dict[str, Any]:
        """终止排队/运行中的本任务进程树；不自动重试，未完成正文需重新过 Gate。"""
        with self._active_lock:
            run = self.get(run_id)
            if run["status"] == "queued":
                with self.store.transaction(immediate=True) as db:
                    changed = db.execute(
                        "UPDATE writing_runs SET status='cancelled',exit_state='cancelled',error=?,finished_at=? "
                        "WHERE id=? AND status='queued'",
                        ("用户手动终止：排队任务已取消，未启动 Codex。", now(), run_id),
                    ).rowcount
                    if changed != 1:
                        raise ConflictError("任务状态已变化，请刷新")
                    db.execute(
                        "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                        (run["book_id"], "writing.run.cancelled", "writing_run", run_id, "author",
                         canonical_json({"reason": "author cancelled queued run"}), now()),
                    )
                self._release_run_lock(run_id, run["book_id"], reason="cancelled_queued")
                return self.get(run_id)
            event = self._cancel_events.get(run_id)
            if run["status"] == "running" and event is not None:
                event.set()
                return {**run, "cancel_requested": True}
            raise ConflictError("只有 queued 或 running 的写作任务可以取消；不会把已结束状态改写")

    def followup(self, parent_run_id: str, *, reply: str, request_id: str) -> dict[str, Any]:
        """作者回答/确认后新建有界续接 run；不重用原 run ID，不自动执行或 Gate。"""

        reply = (reply or "").strip()
        if not reply or len(reply) > 4000:
            raise ValidationError("续接回复不能为空且不超过 4000 字符")
        payload = {"parent_run_id": parent_run_id, "reply": reply}
        cached = self.store.run_command(request_id, "writing.run.followup", payload)
        if cached is not None:
            return cached
        parent = self.get(parent_run_id)
        if parent["status"] not in {"awaiting_author", "interrupted", "blocked", "changes_requested", "cancelled", "check_failed"}:
            raise ConflictError("只有等待作者或已中断的规划/写作运行可以显式续接")
        if not parent.get("session_id"):
            raise ConflictError("原运行没有可恢复的明确 session_id；只能新建任务重新读取项目")
        with self.store.transaction() as db:
            basis = db.execute("SELECT id,status FROM proposals WHERE id=?", (parent["proposal_id"],)).fetchone()
            latest = db.execute("SELECT id,status FROM proposals WHERE book_id=? ORDER BY version DESC LIMIT 1", (parent["book_id"],)).fetchone()
        if basis is None or basis["status"] != "confirmed" or latest is None or latest["id"] != basis["id"]:
            raise ConflictError("原运行依据的开书建议已过期或未确认；请先回答并确认最新建议，再启动新任务")
        identifier = new_id("run")
        timestamp = now()
        input_data = {"resume_session_id": parent["session_id"], "reply": reply, "from_status": parent["status"]}
        bundle_digest = self.documents.bundle_digest(parent["book_id"])
        self._release_run_lock(parent_run_id, parent["book_id"], reason="followup_queued")
        self._acquire_run_lock(identifier, parent["book_id"])
        try:
            with self.store.transaction(immediate=True) as db:
                active = db.execute(
                    "SELECT id FROM writing_runs WHERE book_id=? AND status IN ('queued','running') LIMIT 1",
                    (parent["book_id"],),
                ).fetchone()
                if active is not None:
                    raise ConflictError("本书已有写作任务在进行或排队；请先等待完成或手动终止")
                db.execute(
                    "INSERT INTO writing_runs(id,book_id,proposal_id,mode,target_chapters_json,status,parent_run_id,"
                    "authorization_id,input_json,created_at,document_bundle_digest) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (identifier, parent["book_id"], parent["proposal_id"], parent["mode"], canonical_json(parent["target_chapters"]),
                     "queued", parent_run_id, parent.get("authorization_id"), canonical_json(input_data), timestamp, bundle_digest),
                )
                db.execute("UPDATE writing_runs SET status='changes_requested' WHERE id=?", (parent_run_id,))
                db.execute(
                    "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                    (parent["book_id"], "writing.run.followup_queued", "writing_run", identifier, "author",
                     canonical_json({"parent_run_id": parent_run_id, "session_id": parent["session_id"]}), timestamp),
                )
        except Exception:
            self._release_run_lock(identifier, parent["book_id"], reason="followup_failed")
            raise
        result = self.get(identifier)
        self.store.save_command_result(request_id, "writing.run.followup", payload, result)
        return result

    def review(
        self,
        run_id: str,
        *,
        request_id: str,
        decision: str,
        authority: str = "manual",
        authorization_id: str | None = None,
        next_chapters: list[int] | None = None,
        reason: str = "",
    ) -> dict[str, Any]:
        """审阅 Gate 通过后的 run；仅明确通过可创建有界下一批，不改写原 artifact。"""

        if decision not in {"approved", "changes_requested"}:
            raise ValidationError("decision 只允许 approved 或 changes_requested")
        if authority not in {"manual", "delegated"}:
            raise ValidationError("authority 无效")
        next_batch = _contiguous(next_chapters or [])
        payload = {
            "run_id": run_id, "decision": decision, "authority": authority,
            "authorization_id": authorization_id, "next_chapters": next_batch, "reason": reason,
        }
        cached = self.store.run_command(request_id, "writing.run.review", payload)
        if cached is not None:
            return cached
        run = self.get(run_id)
        if run["status"] != "awaiting_review" or not run.get("artifact_version_id"):
            raise ConflictError(
                f"该任务当前状态是 {run['status']}，已不在待审（可能刚被确认/终止，或页面信息过期）。"
                "请刷新后查看最新状态，不要重复点击；这不是 Gate 对正文内容的否定。"
            )
        if run.get("started_at") and not run.get("output_document_bundle_digest"):
            raise ConflictError("缺少本轮输出文档摘要，旧审阅失效；请重新生成/审阅")
        if run.get("output_document_bundle_digest"):
            current_digest = self.documents.bundle_digest(run["book_id"])
            if current_digest != run["output_document_bundle_digest"]:
                raise ConflictError("设定/大纲在本轮完成后已更新，旧审阅失效；请重新生成或重新审阅当前版本")
        actor = "author" if authority == "manual" else "dev-agent"
        timestamp = now()
        child_id = None
        if decision == "changes_requested":
            if next_batch:
                raise ValidationError("退回修改不能同时指定下一批")
            if not reason.strip():
                raise ValidationError("退回修改必须填写具体修改要求")
            with self.store.transaction(immediate=True) as db:
                db.execute("UPDATE writing_runs SET status='changes_requested' WHERE id=? AND status='awaiting_review'", (run_id,))
                db.execute(
                    "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                    (run["book_id"], "writing.review.changes_requested", "writing_run", run_id, actor,
                     canonical_json({"reason": reason}), timestamp),
                )
            self._release_run_lock(run_id, run["book_id"], reason="changes_requested")
            result = self.get(run_id); result["review_result"] = "changes_requested"
            self.store.save_command_result(request_id, "writing.run.review", payload, result)
            return result
        if next_batch:
            if run["mode"] == "planning":
                raise ValidationError("规划通过后请用独立的 start_drafting 明确授权正文范围")
            if run["mode"] == "revision":
                raise ValidationError("返修批次通过后不能自动继续下一批；请由作者另行决定")
            if not authorization_id:
                raise ValidationError("继续下一批必须提供有效 ContinueAuthorization")
            if len(next_batch) > 3 or next_batch[0] != (run["target_chapters"] or [0])[-1] + 1:
                raise ValidationError("下一批必须紧接当前范围且最多 3 章")
        if authorization_id and run["mode"] != "planning" and (authority == "delegated" or next_batch):
            ContinueAuthorizationService(self.store).record_review(
                authorization_id, request_id="writing-review:" + request_id, actor=actor, authority=authority,
                decision="approved_continue", batch_chapters=run["target_chapters"], next_chapters=next_batch,
                gate_passed=True, reason=reason, artifact_version_id=run["artifact_version_id"],
            )
        self._release_run_lock(run_id, run["book_id"], reason="reviewed")
        child_id = new_id("run") if next_batch else None
        # 先算摘要再拿子运行锁：摘要失败时不能留下无人释放的子运行锁。
        bundle_digest = self.documents.bundle_digest(run["book_id"])
        if child_id:
            self._acquire_run_lock(child_id, run["book_id"])
        try:
            with self.store.transaction(immediate=True) as db:
                changed = db.execute("UPDATE writing_runs SET status='approved' WHERE id=? AND status='awaiting_review'", (run_id,)).rowcount
                if changed != 1:
                    raise ConflictError("运行审阅状态已变化")
                db.execute(
                    "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                    (run["book_id"], "writing.review.approved", "writing_run", run_id, actor,
                     canonical_json({"reason": reason, "next_chapters": next_batch}), timestamp),
                )
                if run["mode"] == "revision" and run.get("parent_run_id"):
                    superseded = db.execute(
                        "UPDATE writing_runs SET superseded_by_run_id=? WHERE id=? AND superseded_by_run_id IS NULL",
                        (run_id, run["parent_run_id"]),
                    ).rowcount
                    if superseded != 1:
                        raise ConflictError("原批次已被其他返修替代，不能重复覆盖")
                    db.execute(
                        "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                        (run["book_id"], "writing.revision.superseded", "writing_run", run["parent_run_id"], actor,
                         canonical_json({"superseded_by_run_id": run_id}), timestamp),
                    )
                if next_batch:
                    db.execute(
                        "INSERT INTO writing_runs(id,book_id,proposal_id,mode,target_chapters_json,status,parent_run_id,"
                        "authorization_id,created_at,document_bundle_digest) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (child_id, run["book_id"], run["proposal_id"], run["mode"], canonical_json(next_batch), "queued",
                         run_id, authorization_id, timestamp, bundle_digest),
                    )
        except Exception:
            if child_id:
                self._release_run_lock(child_id, run["book_id"], reason="review_failed")
            raise
        result = self.get(run_id); result["review_result"] = "approved"
        if child_id:
            result["next_run_id"] = child_id
            result["next_run"] = self.get(child_id)
        self.store.save_command_result(request_id, "writing.run.review", payload, result)
        return result

    def start_drafting(self, plan_run_id: str, *, target_chapters: list[int], request_id: str) -> dict[str, Any]:
        """作者通过规划后明确授权首批正文，最多三章。"""

        target = _contiguous(target_chapters)
        if not 1 <= len(target) <= 3:
            raise ValidationError("首批正文必须为 1–3 章连续范围")
        payload = {"plan_run_id": plan_run_id, "target_chapters": target}
        cached = self.store.run_command(request_id, "writing.start_drafting", payload)
        if cached is not None:
            return cached
        parent = self.get(plan_run_id)
        if parent["mode"] != "planning" or parent["status"] != "approved":
            raise ConflictError("必须先由作者确认规划，才能启动正文")
        identifier = new_id("run"); timestamp = now()
        bundle_digest = self.documents.bundle_digest(parent["book_id"])
        self._release_run_lock(plan_run_id, parent["book_id"], reason="drafting_authorized")
        self._acquire_run_lock(identifier, parent["book_id"])
        try:
            with self.store.transaction(immediate=True) as db:
                active = db.execute(
                    "SELECT id FROM writing_runs WHERE book_id=? AND status IN ('queued','running') LIMIT 1",
                    (parent["book_id"],),
                ).fetchone()
                if active is not None:
                    raise ConflictError("本书已有写作任务在进行或排队；请先等待完成或手动终止")
                db.execute(
                    "INSERT INTO writing_runs(id,book_id,proposal_id,mode,target_chapters_json,status,parent_run_id,created_at,document_bundle_digest)"
                    " VALUES(?,?,?,?,?,?,?,?,?)",
                    (identifier, parent["book_id"], parent["proposal_id"], "drafting", canonical_json(target),
                     "queued", plan_run_id, timestamp, bundle_digest),
                )
                db.execute(
                    "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                    (parent["book_id"], "writing.run.drafting_authorized", "writing_run", identifier, "author",
                     canonical_json({"plan_run_id": plan_run_id, "target_chapters": target}), timestamp),
                )
        except Exception:
            self._release_run_lock(identifier, parent["book_id"], reason="drafting_failed")
            raise
        result = self.get(identifier)
        self.store.save_command_result(request_id, "writing.start_drafting", payload, result)
        return result

    def continue_next(self, run_id: str, *, request_id: str, max_chapters: int = 3,
                      max_total_chapters: int = 1000) -> dict[str, Any]:
        """已批准批次后显式继续下一批；不自动循环，不自动批准。"""
        if type(max_chapters) is not int or not (1 <= max_chapters <= 3):
            raise ValidationError("继续批次必须为 1–3 章")
        if type(max_total_chapters) is not int or not (max_chapters <= max_total_chapters <= 1000):
            raise ValidationError("继续授权累计上限无效")
        payload = {"run_id": run_id, "max_chapters": max_chapters, "max_total_chapters": max_total_chapters}
        cached = self.store.run_command(request_id, "writing.run.continue_next", payload)
        if cached is not None: return cached
        parent = self.get(run_id); book = self.store.get_book(parent["book_id"])
        if parent["mode"] not in {"drafting", "revision"} or parent["status"] != "approved":
            raise ConflictError("只有已批准的正文批次可以继续下一批")
        last = max(parent.get("target_chapters") or [0]); next_batch = list(range(last + 1, last + 1 + max_chapters))
        with self.store.transaction() as db:
            active = db.execute("SELECT id FROM writing_runs WHERE book_id=? AND status IN ('queued','running') LIMIT 1", (parent["book_id"],)).fetchone()
        if active is not None: raise ConflictError("本书已有写作任务在进行或排队；请先等待完成或手动终止")
        identifier = new_id("run"); timestamp = now()
        bundle_digest = self.documents.bundle_digest(parent["book_id"])
        self._release_run_lock(run_id, parent["book_id"], reason="continued")
        self._acquire_run_lock(identifier, parent["book_id"])
        try:
            auth = ContinueAuthorizationService(self.store).grant(
                book_id=parent["book_id"], granted_by="author", delegate="dev-agent", start_chapter=last + 1,
                max_total_chapters=max_total_chapters, max_batch_chapters=max_chapters, request_id="continue-next:" + request_id,
            )
            with self.store.transaction(immediate=True) as db:
                db.execute(
                    "INSERT INTO writing_runs(id,book_id,proposal_id,mode,target_chapters_json,status,parent_run_id,authorization_id,created_at,document_bundle_digest)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (identifier, parent["book_id"], parent["proposal_id"], "drafting", canonical_json(next_batch), "queued",
                     run_id, auth["id"], timestamp, bundle_digest),
                )
                db.execute("INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                           (parent["book_id"], "writing.run.continued", "writing_run", identifier, "author",
                            canonical_json({"parent_run_id": run_id, "next_chapters": next_batch, "authorization_id": auth["id"]}), timestamp))
        except Exception:
            self._release_run_lock(identifier, parent["book_id"], reason="continue_failed")
            raise
        result = self.get(identifier)
        self.store.save_command_result(request_id, "writing.run.continue_next", payload, result)
        return result

    def request_revision(self, run_id: str, *, instructions: str, request_id: str) -> dict[str, Any]:
        """对已批准批次发起返修：新建 revision run，不覆盖旧版本，不自动继续下一批。"""
        instructions = (instructions or "").strip()
        if not instructions or len(instructions) > 4000:
            raise ValidationError("返修要求不能为空且不超过 4000 字符")
        payload = {"run_id": run_id, "instructions": instructions}
        cached = self.store.run_command(request_id, "writing.run.request_revision", payload)
        if cached is not None:
            return cached
        parent = self.get(run_id)
        if parent["mode"] not in {"drafting", "revision"} or parent["status"] != "approved" or not parent.get("artifact_version_id"):
            raise ConflictError("只有已批准且已有 Gate 版本的正文批次可以发起返修")
        if parent.get("superseded_by_run_id"):
            raise ConflictError("该批次已被返修批次替代，不能再次发起返修")
        with self.store.transaction() as db:
            active = db.execute(
                "SELECT id FROM writing_runs WHERE book_id=? AND status IN ('queued','running') LIMIT 1",
                (parent["book_id"],),
            ).fetchone()
        if active is not None:
            raise ConflictError("本书已有写作任务在进行或排队；请先等待完成或手动终止")
        identifier = new_id("run"); timestamp = now()
        bundle_digest = self.documents.bundle_digest(parent["book_id"])
        self._acquire_run_lock(identifier, parent["book_id"])
        input_data = {
            "revision_of": run_id,
            "revision_instructions": instructions,
            "author_guidance": instructions,
        }
        try:
            with self.store.transaction(immediate=True) as db:
                current = db.execute("SELECT superseded_by_run_id FROM writing_runs WHERE id=?", (run_id,)).fetchone()
                if current is None or current["superseded_by_run_id"]:
                    raise ConflictError("该批次已被返修批次替代，不能再次发起返修")
                db.execute(
                    "INSERT INTO writing_runs(id,book_id,proposal_id,mode,target_chapters_json,status,parent_run_id,"
                    "authorization_id,input_json,created_at,document_bundle_digest) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (identifier, parent["book_id"], parent["proposal_id"], "revision",
                     canonical_json(parent["target_chapters"]), "queued", run_id, None,
                     canonical_json(input_data), timestamp, bundle_digest),
                )
                db.execute(
                    "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                    (parent["book_id"], "writing.revision.requested", "writing_run", identifier, "author",
                     canonical_json({"revision_of": run_id, "target_chapters": parent["target_chapters"]}), timestamp),
                )
        except Exception:
            self._release_run_lock(identifier, parent["book_id"], reason="revision_request_failed")
            raise
        result = self.get(identifier)
        self.store.save_command_result(request_id, "writing.run.request_revision", payload, result)
        self._log("INFO", "writing.revision.requested", book_id=parent["book_id"], run_id=identifier, parent_run_id=run_id)
        return result


class _UnusedGenerator:
    def generate(self, **_kwargs):
        raise RuntimeError("写作服务不生成新的开书建议")
