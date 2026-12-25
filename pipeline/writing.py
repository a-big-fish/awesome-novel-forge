"""P2 写作任务包与真实 Codex 运行记录；文件 Gate 与审阅推进由后续模块接入。"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .codex_adapter import CodexExecAdapter, CodexRunOutcome, CodexRunRequest
from .codex_runtime import load_codex_runtime
from .authorizations import ContinueAuthorizationService
from .contracts import SCHEMA_PATH as TASK_SCHEMA_PATH, parse_task_envelope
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
    ):
        self.store = store
        self.snapshot = snapshot
        self.artifact_root = Path(artifact_root).resolve()
        self.codex_home = Path(codex_home).resolve()
        self.adapter = adapter or CodexExecAdapter()
        self.timeout_seconds = timeout_seconds
        self.proposals = ProposalService(store, generator=_UnusedGenerator())
        self._active_lock = threading.Lock()
        self._cancel_events: dict[str, threading.Event] = {}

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
        scope = "仅规划：设定、大纲、前 10 章细纲；停在细纲交付，不写正文" if mode == "planning" else f"仅第 {target[0]}–{target[-1]} 章正文（共 {len(target)} 章），完成即停"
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
                    "parent_run_id,authorization_id,input_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (identifier, book_id, proposal_id, mode, canonical_json(target), "queued",
                     parent_run_id, authorization_id,
                     canonical_json({"author_guidance": author_guidance.strip()}) if author_guidance.strip() else "{}", timestamp),
                )
                db.execute(
                    "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (book_id, "writing.run.queued", "writing_run", identifier, "author",
                     canonical_json({"mode": mode, "target_chapters": target}), timestamp),
                )
        except sqlite3.IntegrityError as exc:
            raise ConflictError("写作运行关联无效") from exc
        result = self.get(identifier)
        self.store.save_command_result(request_id, "writing.run.submit", command_payload, result)
        return result

    def execute(self, run_id: str) -> dict[str, Any]:
        run = self.get(run_id)
        if run["status"] != "queued":
            raise ConflictError("只有 queued 写作运行可以启动；不会自动重跑已完成/中断任务")
        book = self.store.get_book(run["book_id"])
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
        elif followup.get("author_guidance"):
            package = WritingTaskPackage(**{**package.__dict__, "prompt": package.prompt + "\n\n" + "\n".join([
                "【作者对上一轮开书问题的补充要求（新会话，但仍须遵守）】",
                str(followup.get("author_guidance") or ""),
                "这是作者明确回答过的偏好，不要重复问同一问题；按此完成本轮规划，仍须遵守停点、范围和最终结果信封契约。",
            ])})
        try:
            runtime = load_codex_runtime()
        except ValidationError as exc:
            with self.store.transaction(immediate=True) as db:
                db.execute("UPDATE writing_runs SET status='failed',error=?,finished_at=? WHERE id=?",
                           (str(exc), now(), run_id))
                db.execute(
                    "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                    (run["book_id"], "writing.run.gateway_refused", "writing_run", run_id, "coordinator",
                     canonical_json({"reason": str(exc)}), now()),
                )
            return self.get(run_id)
        cancel_event = threading.Event()
        with self._active_lock:
            with self.store.transaction(immediate=True) as db:
                changed = db.execute("UPDATE writing_runs SET status='running',started_at=? WHERE id=? AND status='queued'", (now(), run_id)).rowcount
                if changed != 1:
                    raise ConflictError("写作运行已被其他执行者受理或已取消")
                db.execute(
                    "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                    (run["book_id"], "writing.run.started", "writing_run", run_id, "coordinator", "{}", now()),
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
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "UPDATE writing_runs SET status=?,session_id=?,exit_state=?,tokens=?,envelope_json=?,"
                "last_message_path=?,events_path=?,error=?,finished_at=?,first_event_seconds=?,first_agent_message_seconds=? WHERE id=?",
                (status, outcome.session_id, outcome.state, outcome.tokens,
                 canonical_json(envelope) if envelope else None, str(outcome.last_message_path),
                 str(outcome.events_path),
                 outcome.error or envelope_error or (None if envelope else "最后消息不是有效结果信封"),
                 now(), outcome.first_event_seconds, outcome.first_agent_message_seconds, run_id),
            )
            db.execute(
                "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                (run["book_id"], "writing.run.finished", "writing_run", run_id, "coordinator",
                 canonical_json({"status": status, "exit_state": outcome.state, "tokens": outcome.tokens}), now()),
            )
        return self.get(run_id)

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
        with self.store.transaction(immediate=True) as db:
            active = db.execute(
                "SELECT id FROM writing_runs WHERE book_id=? AND status IN ('queued','running') LIMIT 1",
                (parent["book_id"],),
            ).fetchone()
            if active is not None:
                raise ConflictError("本书已有写作任务在进行或排队；请先等待完成或手动终止")
            db.execute(
                "INSERT INTO writing_runs(id,book_id,proposal_id,mode,target_chapters_json,status,parent_run_id,"
                "authorization_id,input_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (identifier, parent["book_id"], parent["proposal_id"], parent["mode"], canonical_json(parent["target_chapters"]),
                 "queued", parent_run_id, parent.get("authorization_id"), canonical_json(input_data), timestamp),
            )
            db.execute("UPDATE writing_runs SET status='changes_requested' WHERE id=?", (parent_run_id,))
            db.execute(
                "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                (parent["book_id"], "writing.run.followup_queued", "writing_run", identifier, "author",
                 canonical_json({"parent_run_id": parent_run_id, "session_id": parent["session_id"]}), timestamp),
            )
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
            result = self.get(run_id); result["review_result"] = "changes_requested"
            self.store.save_command_result(request_id, "writing.run.review", payload, result)
            return result
        if next_batch:
            if run["mode"] == "planning":
                raise ValidationError("规划通过后请用独立的 start_drafting 明确授权正文范围")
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
        with self.store.transaction(immediate=True) as db:
            changed = db.execute("UPDATE writing_runs SET status='approved' WHERE id=? AND status='awaiting_review'", (run_id,)).rowcount
            if changed != 1:
                raise ConflictError("运行审阅状态已变化")
            db.execute(
                "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                (run["book_id"], "writing.review.approved", "writing_run", run_id, actor,
                 canonical_json({"reason": reason, "next_chapters": next_batch}), timestamp),
            )
            if next_batch:
                child_id = new_id("run")
                db.execute(
                    "INSERT INTO writing_runs(id,book_id,proposal_id,mode,target_chapters_json,status,parent_run_id,"
                    "authorization_id,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (child_id, run["book_id"], run["proposal_id"], run["mode"], canonical_json(next_batch), "queued",
                     run_id, authorization_id, timestamp),
                )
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
        with self.store.transaction(immediate=True) as db:
            active = db.execute(
                "SELECT id FROM writing_runs WHERE book_id=? AND status IN ('queued','running') LIMIT 1",
                (parent["book_id"],),
            ).fetchone()
            if active is not None:
                raise ConflictError("本书已有写作任务在进行或排队；请先等待完成或手动终止")
            db.execute(
                "INSERT INTO writing_runs(id,book_id,proposal_id,mode,target_chapters_json,status,parent_run_id,created_at)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (identifier, parent["book_id"], parent["proposal_id"], "drafting", canonical_json(target),
                 "queued", plan_run_id, timestamp),
            )
            db.execute(
                "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                (parent["book_id"], "writing.run.drafting_authorized", "writing_run", identifier, "author",
                 canonical_json({"plan_run_id": plan_run_id, "target_chapters": target}), timestamp),
            )
        result = self.get(identifier)
        self.store.save_command_result(request_id, "writing.start_drafting", payload, result)
        return result

    def continue_next(self, run_id: str, *, request_id: str) -> dict[str, Any]:
        """仅写作书在已批准批次后显式继续下一批；不自动循环，不用于启用发布的十章验收。"""
        payload = {"run_id": run_id}
        cached = self.store.run_command(request_id, "writing.run.continue_next", payload)
        if cached is not None: return cached
        parent = self.get(run_id); book = self.store.get_book(parent["book_id"])
        if parent["mode"] != "drafting" or parent["status"] != "approved":
            raise ConflictError("只有已批准的正文批次可以继续下一批")
        if int(book.get("publish_enabled", 0)):
            raise ConflictError("启用发布的书请在前10章完成发布资料；超十章仅对仅写作书开放")
        last = max(parent.get("target_chapters") or [0]); next_batch = [last + 1, last + 2, last + 3]
        with self.store.transaction() as db:
            active = db.execute("SELECT id FROM writing_runs WHERE book_id=? AND status IN ('queued','running') LIMIT 1", (parent["book_id"],)).fetchone()
        if active is not None: raise ConflictError("本书已有写作任务在进行或排队；请先等待完成或手动终止")
        auth = ContinueAuthorizationService(self.store).grant(
            book_id=parent["book_id"], granted_by="author", delegate="dev-agent", start_chapter=last + 1,
            max_total_chapters=1000, max_batch_chapters=3, request_id="continue-next:" + request_id,
        )
        identifier = new_id("run"); timestamp = now()
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "INSERT INTO writing_runs(id,book_id,proposal_id,mode,target_chapters_json,status,parent_run_id,authorization_id,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (identifier, parent["book_id"], parent["proposal_id"], "drafting", canonical_json(next_batch), "queued",
                 run_id, auth["id"], timestamp),
            )
            db.execute("INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                       (parent["book_id"], "writing.run.continued", "writing_run", identifier, "author",
                        canonical_json({"parent_run_id": run_id, "next_chapters": next_batch, "authorization_id": auth["id"]}), timestamp))
        result = self.get(identifier)
        self.store.save_command_result(request_id, "writing.run.continue_next", payload, result)
        return result


class _UnusedGenerator:
    def generate(self, **_kwargs):
        raise RuntimeError("写作服务不生成新的开书建议")
