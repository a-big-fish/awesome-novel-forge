"""开书建议、问题回答与作者确认；不依赖任何市场情报实现。"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from .codex_adapter import CodexExecAdapter, CodexRunRequest
from .codex_runtime import load_codex_runtime
from .errors import ConflictError, NotFoundError, ValidationError
from .store import PipelineStore, canonical_json, new_id, now, payload_digest

SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "book_proposal.schema.json"
_QUESTION_ID = re.compile(r"^[a-z][a-z0-9_]{1,47}$")
EMPTY_IDEA_PLACEHOLDER = (
    "（作者尚未提供任何创作想法或书名；请基于可选现状参考/通用长篇市场，"
    "提出可讨论的方向，不要假装作者已决定。）"
)
EMPTY_IDEA_SUMMARY = "（作者尚未提供创作想法）"
_TOP_KEYS = {
    "schema_version", "idea_summary", "directions", "title_candidates", "protagonist",
    "core_conflict", "world_rules", "opening_hook", "style", "content_boundaries",
    "questions", "assumptions",
}


class ProposalGenerationError(RuntimeError):
    pass


def _text(value: Any, label: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValidationError(f"{label} 必须是非空字符串且不超过 {maximum} 字符")
    return value


def _text_list(value: Any, label: str, *, minimum: int, maximum: int, item_max: int) -> list[str]:
    if not isinstance(value, list) or not minimum <= len(value) <= maximum:
        raise ValidationError(f"{label} 必须是 {minimum}–{maximum} 项数组")
    return [_text(item, f"{label}[{index}]", item_max) for index, item in enumerate(value)]


def validate_proposal_draft(value: Any) -> dict[str, Any]:
    """校验 Codex 输出的开书建议；拒绝伪造市场依据的额外字段与空泛结构。"""

    if not isinstance(value, dict) or set(value) != _TOP_KEYS:
        raise ValidationError("开书建议字段集合不符合 schema")
    if value.get("schema_version") != 1:
        raise ValidationError("开书建议 schema_version 必须为 1")
    _text(value["idea_summary"], "idea_summary", 2000)
    directions = value["directions"]
    if not isinstance(directions, list) or not 1 <= len(directions) <= 3:
        raise ValidationError("directions 必须有 1–3 个方向")
    for index, direction in enumerate(directions):
        keys = {"name", "audience", "genre", "hook", "why_it_fits", "risks"}
        if not isinstance(direction, dict) or set(direction) != keys:
            raise ValidationError(f"directions[{index}] 字段无效")
        _text(direction["name"], "direction.name", 120)
        if direction["audience"] not in {"男频", "女频", "不限"}:
            raise ValidationError("direction.audience 无效")
        for key, maximum in (("genre", 80), ("hook", 600), ("why_it_fits", 600), ("risks", 600)):
            _text(direction[key], f"direction.{key}", maximum)
    _text_list(value["title_candidates"], "title_candidates", minimum=1, maximum=8, item_max=80)
    for key, maximum in (("protagonist", 1200), ("core_conflict", 1200), ("world_rules", 1600), ("opening_hook", 1000)):
        _text(value[key], key, maximum)
    style = value["style"]
    style_keys = {"tone", "pov", "pacing", "chapter_hooks", "prose_notes"}
    if not isinstance(style, dict) or set(style) != style_keys:
        raise ValidationError("style 字段无效")
    for key, maximum in (("tone", 300), ("pov", 300), ("pacing", 300), ("chapter_hooks", 400), ("prose_notes", 600)):
        _text(style[key], f"style.{key}", maximum)
    _text_list(value["content_boundaries"], "content_boundaries", minimum=0, maximum=12, item_max=300)
    _text_list(value["assumptions"], "assumptions", minimum=1, maximum=12, item_max=400)
    questions = value["questions"]
    if not isinstance(questions, list) or not 2 <= len(questions) <= 8:
        raise ValidationError("questions 必须有 2–8 个问题")
    seen: set[str] = set()
    for index, question in enumerate(questions):
        keys = {"id", "text", "options", "recommended"}
        if not isinstance(question, dict) or set(question) != keys:
            raise ValidationError(f"questions[{index}] 字段无效")
        qid = question["id"]
        if not isinstance(qid, str) or not _QUESTION_ID.fullmatch(qid) or qid in seen:
            raise ValidationError("问题 id 无效或重复")
        seen.add(qid)
        _text(question["text"], "question.text", 600)
        options = _text_list(question["options"], "question.options", minimum=2, maximum=6, item_max=300)
        if len(set(options)) != len(options):
            raise ValidationError("问题选项不能重复")
        if question["recommended"] not in options:
            # 真实模型常把推荐写成“选项原文：推荐理由”。只在能唯一、明确匹配
            # 某个选项时规范化为选项原文；歧义或完全不匹配仍拒绝。
            matches = [option for option in options if question["recommended"].startswith(option)]
            if len(matches) != 1:
                raise ValidationError("问题 recommended 必须唯一对应一个选项")
            question["recommended"] = matches[0]
    return value


class ProposalGenerator(Protocol):
    def generate(
        self,
        *,
        idea: str,
        answers: list[dict[str, str]],
        request_id: str,
        workdir: Path | None = None,
        previous_draft: dict[str, Any] | None = None,
        instruction: str | None = None,
        market_reference: dict[str, Any] | None = None,
        field_edits: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]: ...


class FakeProposalGenerator:
    """仅供测试的确定性假建议；不得作为真实 Codex 生成证据。"""

    def __init__(self, *, error: str | None = None):
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def generate(self, *, idea: str, answers: list[dict[str, str]], request_id: str, workdir: Path | None = None,
                 previous_draft: dict[str, Any] | None = None, instruction: str | None = None,
                 market_reference: dict[str, Any] | None = None,
                 field_edits: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        self.calls.append({"idea": idea, "answers": answers, "request_id": request_id, "workdir": workdir,
                           "previous_draft": previous_draft, "instruction": instruction, "market_reference": market_reference,
                           "field_edits": field_edits})
        if self.error:
            raise ProposalGenerationError(self.error)
        return validate_proposal_draft(
            {
                "schema_version": 1,
                "idea_summary": idea[:2000] or EMPTY_IDEA_SUMMARY,
                "directions": [
                    {
                        "name": "测试方向：身份反差与主动选择",
                        "audience": "女频",
                        "genre": "现代言情",
                        "hook": "女主在失去旧身份后主动重建生活。",
                        "why_it_fits": "沿用作者输入中的主动选择主题。",
                        "risks": "这是假生成器输出，不能用于判断真实创作质量。",
                    }
                ],
                "title_candidates": ["测试书名·未确认"],
                "protagonist": "有明确目标、会为选择承担代价的主角。",
                "core_conflict": "主角想守住新生活，旧关系持续追索。",
                "world_rules": "现实都市，不引入超自然设定。",
                "opening_hook": "开篇让主角当众作出不可轻易撤回的选择。",
                "style": {
                    "tone": "克制但有情绪张力",
                    "pov": "第三人称限知",
                    "pacing": "快节奏、少铺垫",
                    "chapter_hooks": "每章末留下具体问题或选择",
                    "prose_notes": "短句、动作与对话推进",
                },
                "content_boundaries": ["不写真实人物影射"],
                "questions": [
                    {
                        "id": "pov",
                        "text": "正文采用第几人称叙事？",
                        "options": ["第三人称限知", "第一人称"],
                        "recommended": "第三人称限知",
                    },
                    {
                        "id": "tone",
                        "text": "整体情绪浓度偏哪一种？",
                        "options": ["克制但有张力", "强烈外放"],
                        "recommended": "克制但有张力",
                    },
                ],
                "assumptions": ["测试生成器不调用模型，所有内容均为固定占位建议。"],
            }
        )


class CodexProposalGenerator:
    """用真实 Codex CLI 生成开书建议；只接收作者输入，不接市场报告。"""

    def __init__(
        self,
        *,
        artifact_root: Path,
        adapter: CodexExecAdapter | None = None,
        timeout_seconds: float = 600.0,
        runtime_loader: Callable[[], Any] | None = None,
    ):
        self.artifact_root = Path(artifact_root).resolve()
        self.adapter = adapter or CodexExecAdapter()
        self.timeout_seconds = timeout_seconds
        self.runtime_loader = runtime_loader or load_codex_runtime

    def build_prompt(self, idea: str, answers: list[dict[str, str]], previous_draft: dict[str, Any] | None = None,
                     instruction: str | None = None, market_reference: dict[str, Any] | None = None,
                     field_edits: list[dict[str, Any]] | None = None) -> str:
        answer_text = json.dumps(answers, ensure_ascii=False, indent=2) if answers else "（尚无已回答项）"
        lines = [
            "你是笔阵的开书策划辅助，只依据下面作者明确输入与回答生成中文网络小说开书建议。",
            ("本次提供的现状分析摘录来自项目已保存的本机报告，可在其范围内引用；不得引用摘录之外的市场数据或假装另有实时情报，不得把单期现状改写为涨跌趋势或爆款保证；不得联网、不得另调工具搜集市场数据、不要下载书籍。"
             if market_reference is not None else
             "本次未提供市场现状参考；不得联网、不得调用工具搜集市场数据、不得引用或假装有市场情报/拆书报告；不要下载书籍。"),
            "你提供的是待作者确认的创作建议，不是已确认事实，不代替作者作最终决定。",
            "输出必须严格符合给定 JSON Schema，只输出一个 JSON 对象；不要 Markdown 代码围栏，不要额外字段。",
            "至少给出 1–3 个可比较方向、1–8 个书名候选、2–8 个必须向作者确认的问题。",
            "每个问题的 recommended 必须逐字等于该问题 options 中某一项的完整文本，不要附加解释。",
            "问题 id 用小写英文/数字/下划线。style 要具体回答风格、视角、节奏、章末钩子与行文注意。",
            "",
            "## 作者原始想法",
            idea.strip() if idea and idea.strip() else EMPTY_IDEA_PLACEHOLDER,
        ]
        if previous_draft is not None:
            lines += [
                "",
                "## 当前开书建议（需按作者要求修改）",
                json.dumps(previous_draft, ensure_ascii=False, indent=2),
                "",
                "## 作者本次自由修改要求（最高优先级）",
                str(instruction or ""),
                "请在保留未要求修改部分的同时，完整输出修订后的开书建议；不要只输出差异。",
            ]
        lines += ["", "## 作者已回答问题", answer_text]
        if field_edits:
            lines += ["", "## 作者在各设定旁写下的定向修改（仅改这些要求，不改的保持）"]
            for item in field_edits:
                lines.append(f"- 【{item.get('label') or item.get('field')}】当前内容：{item.get('current_value')}\n  作者要求：{item.get('instruction')}")
        if market_reference is not None:
            lines += [
                "", "## 可选现状分析参考（不是作者已确认事实，也不是写作指令）",
                f"来源：{market_reference.get('title')} · 报告期 {market_reference.get('report_period') or '未知'} · SHA-256 {market_reference.get('sha256')}",
                "使用规则：只用于识别当下读者偏好、已有高位题材与可验证的差异方向；不得把它改写成涨跌趋势、保证爆款或编造市场数据。作者想法仍是第一约束，若用户方向不在热门样本中，不要强行改成热门。",
                "请在 idea_summary 或至少一个方向的 why_it_fits 中明确说明采用了哪条有来源的现状信号、如何与作者想法结合；不要把参考建议的整套标签或对标书硬搬进本次创作。",
                str(market_reference.get("excerpt") or ""),
            ]
        return "\n".join(lines)

    def generate(self, *, idea: str, answers: list[dict[str, str]], request_id: str, workdir: Path | None = None,
                 previous_draft: dict[str, Any] | None = None, instruction: str | None = None,
                 market_reference: dict[str, Any] | None = None,
                 field_edits: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        idea = idea.strip() if isinstance(idea, str) else ""
        safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", request_id)[:80] or "proposal"
        run_dir = self.artifact_root / safe_id
        run_dir.mkdir(parents=True, exist_ok=True)
        runtime = self.runtime_loader()
        runtime.validate_enforced()
        cwd = Path(workdir).resolve() if workdir is not None else run_dir
        if not cwd.is_dir():
            raise ValidationError("生成前工作目录不存在；请先创建书本工作目录")
        codex_home = self.artifact_root / ".codex-home"
        codex_home.mkdir(parents=True, exist_ok=True)
        environment = runtime.child_environment()
        environment["CODEX_HOME"] = str(codex_home)
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        request = CodexRunRequest(
            prompt=self.build_prompt(idea, answers, previous_draft=previous_draft, instruction=instruction,
                                     market_reference=market_reference, field_edits=field_edits),
            cwd=cwd,
            last_message_path=run_dir / "proposal.last.json",
            events_path=run_dir / "proposal.events.jsonl",
            stderr_path=run_dir / "proposal.stderr.log",
            output_schema_path=SCHEMA_PATH,
            sandbox="read-only",
            network_access=False,
            timeout_seconds=self.timeout_seconds,
            extra_args=tuple(runtime.provider_args),
            env=environment,
        )
        outcome = self.adapter.run(request)
        if not outcome.ok:
            raise ProposalGenerationError(f"Codex 开书建议生成未成功：{outcome.error or outcome.state}")
        try:
            raw = json.loads(outcome.last_message or "")
            return validate_proposal_draft(raw)
        except (json.JSONDecodeError, ValidationError) as exc:
            raise ProposalGenerationError(f"开书建议不符合结构契约：{exc}") from exc


class ProposalService:
    def __init__(self, store: PipelineStore, generator: ProposalGenerator, *, before_commit=None):
        self.before_commit = before_commit
        self.store = store
        self.generator = generator

    @staticmethod
    def _record(row: sqlite3.Row) -> dict[str, Any]:
        value = dict(row)
        value["payload"] = json.loads(value.pop("payload_json"))
        value["market_intel_ref"] = json.loads(value.pop("market_intel_ref_json"))
        value["input"] = json.loads(value.pop("input_json"))
        return value

    def get(self, proposal_id: str) -> dict[str, Any]:
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM proposals WHERE id=?", (proposal_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"开书建议不存在：{proposal_id}")
        return self._record(row)

    def list_for_book(self, book_id: str) -> list[dict[str, Any]]:
        self.store.get_book(book_id)
        with self.store.transaction() as db:
            rows = db.execute(
                "SELECT * FROM proposals WHERE book_id=? ORDER BY version DESC", (book_id,)
            ).fetchall()
        return [self._record(row) for row in rows]

    def latest(self, book_id: str) -> dict[str, Any] | None:
        rows = self.list_for_book(book_id)
        return rows[0] if rows else None

    def generate(self, book_id: str, *, idea: str, request_id: str,
                 market_intel_ref: dict[str, Any] | None = None) -> dict[str, Any]:
        self.store.get_book(book_id)
        idea = (idea or "").strip()
        command_payload = {"book_id": book_id, "idea": idea, "market_reference_sha256":
                           market_intel_ref.get("sha256") if market_intel_ref else None}
        cached = self.store.run_command(request_id, "proposal.generate", command_payload)
        if cached is not None:
            return cached
        with self.store.transaction() as db:
            existing = db.execute("SELECT id,input_json FROM proposals WHERE request_id=?", (request_id,)).fetchone()
        if existing is not None:
            if json.loads(existing["input_json"]).get("idea") != idea:
                raise ConflictError("同一请求 ID 对应不同作者想法")
            return self.get(existing["id"])
        book = self.store.get_book(book_id)
        draft = validate_proposal_draft(self.generator.generate(
            idea=idea, answers=[], request_id=request_id, workdir=Path(book["directory"]),
            market_reference=market_intel_ref,
        ))
        identifier = new_id("proposal")
        timestamp = now()
        payload = {"idea": idea, "answers": [], "draft": draft, "market_intel_ref": market_intel_ref}
        digest = payload_digest(payload)
        with self.store.transaction(immediate=True) as db:
            if self.before_commit:
                self.before_commit(db, request_id)
            version = int(db.execute(
                "SELECT COALESCE(MAX(version),0)+1 FROM proposals WHERE book_id=?", (book_id,)
            ).fetchone()[0])
            parent = db.execute(
                "SELECT id FROM proposals WHERE book_id=? ORDER BY version DESC LIMIT 1", (book_id,)
            ).fetchone()
            db.execute(
                "INSERT INTO proposals(id,book_id,version,status,parent_id,market_intel_ref_json,payload_json,digest,"
                "created_at,confirmed_at,request_id,input_json) VALUES(?,?,?,?,?,?,?,?,?,NULL,?,?)",
                (
                    identifier, book_id, version, "draft", parent["id"] if parent else None,
                    canonical_json(market_intel_ref) if market_intel_ref is not None else "null",
                    canonical_json(payload), digest, timestamp, request_id, canonical_json({"idea": idea}),
                ),
            )
            db.execute(
                "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (
                    book_id, "proposal.draft_generated", "proposal", identifier, "codex-proposal-generator",
                    canonical_json({"version": version, "market_intel_ref": ({"title": market_intel_ref.get("title"), "sha256": market_intel_ref.get("sha256")} if market_intel_ref else None), "request_id": request_id}), timestamp,
                ),
            )
        result = self.get(identifier)
        self.store.save_command_result(request_id, "proposal.generate", command_payload, result)
        return result

    def revise(self, book_id: str, *, instruction: str, request_id: str,
               field_edits: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """作者随时用自然语言调整任何方向，生成新草稿；旧确认版本保留为历史。"""
        book = self.store.get_book(book_id)
        instruction = (instruction or "").strip()
        edits: list[dict[str, Any]] = []
        for item in field_edits or []:
            if not isinstance(item, dict):
                raise ValidationError("field_edits 格式无效")
            normalized = {k: str(item.get(k, "")).strip()[:800] for k in ("field", "label", "current_value", "instruction")}
            if normalized["field"] and normalized["instruction"] and len(edits) < 24:
                edits.append(normalized)
        if (not instruction and not edits) or len(instruction) > 4000:
            raise ValidationError("修改要求不能为空且不超过 4000 字；也可在具体设定旁填写定向修改")
        payload_key = {"book_id": book_id, "instruction": instruction, "field_edits": edits}
        cached = self.store.run_command(request_id, "proposal.revise", payload_key)
        if cached is not None:
            return cached
        current = self.latest(book_id)
        if current is None:
            raise ValidationError("尚无开书建议可修改")
        if current["status"] == "superseded":
            raise ConflictError("当前没有可修改的草稿或确认版本")
        draft = validate_proposal_draft(self.generator.generate(
            idea=current["payload"]["idea"], answers=current["payload"].get("answers", []),
            request_id=request_id, workdir=Path(book["directory"]), previous_draft=current["payload"]["draft"],
            instruction=instruction or "按各设定旁的定向修改要求调整，其余保持不变。",
            market_reference=current["payload"].get("market_intel_ref"), field_edits=edits,
        ))
        existing_answers = {a["question_id"]: a["answer"] for a in current["payload"].get("answers", [])}
        valid_answers = [
            {"question_id": q["id"], "answer": existing_answers[q["id"]]}
            for q in draft["questions"] if q["id"] in existing_answers
        ]
        history = list(current["payload"].get("revision_history", []))
        history.append({"from_proposal_id": current["id"], "from_version": current["version"],
                        "instruction": instruction, "field_edits": edits, "created_at": now()})
        payload = {"idea": current["payload"]["idea"], "answers": valid_answers, "draft": draft,
                   "revision_history": history, "market_intel_ref": current["payload"].get("market_intel_ref")}
        identifier = new_id("proposal"); timestamp = now()
        digest = payload_digest(payload)
        with self.store.transaction(immediate=True) as db:
            if self.before_commit:
                self.before_commit(db, request_id)
            version = int(db.execute("SELECT COALESCE(MAX(version),0)+1 FROM proposals WHERE book_id=?", (book_id,)).fetchone()[0])
            db.execute("UPDATE proposals SET status='superseded' WHERE id IN (SELECT id FROM proposals WHERE book_id=? AND status IN ('draft','confirmed'))", (book_id,))
            db.execute(
                "INSERT INTO proposals(id,book_id,version,status,parent_id,market_intel_ref_json,payload_json,digest,created_at,confirmed_at,request_id,input_json) VALUES(?,?,?,?,?,?,?,?,?,NULL,?,?)",
                (identifier, book_id, version, "draft", current["id"],
                 canonical_json(payload["market_intel_ref"]) if payload.get("market_intel_ref") is not None else "null",
                 canonical_json(payload), digest,
                 timestamp, request_id, canonical_json({"idea": current["payload"]["idea"], "instruction": instruction, "field_edits": edits})),
            )
            db.execute("INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                       (book_id, "proposal.revised", "proposal", identifier, "author",
                        canonical_json({"from_version": current["version"], "instruction": instruction, "field_edits": len(edits)}), timestamp))
        result = self.get(identifier); self.store.save_command_result(request_id, "proposal.revise", payload_key, result); return result

    def answer(self, proposal_id: str, *, answers: list[dict[str, str]], request_id: str) -> dict[str, Any]:
        if not isinstance(answers, list) or not answers:
            raise ValidationError("answers 必须是非空数组")
        cleaned: dict[str, str] = {}
        for item in answers:
            if not isinstance(item, dict) or set(item) != {"question_id", "answer"}:
                raise ValidationError("每个回答必须恰含 question_id 与 answer")
            qid, answer = item["question_id"], item["answer"]
            if not isinstance(qid, str) or not isinstance(answer, str) or not answer.strip() or len(answer) > 600:
                raise ValidationError("回答内容无效")
            cleaned[qid] = answer.strip()
        command_payload = {"proposal_id": proposal_id, "answers": cleaned}
        cached = self.store.run_command(request_id, "proposal.answer", command_payload)
        if cached is not None:
            return cached
        current = self.get(proposal_id)
        if current["status"] != "draft":
            raise ConflictError("只能回答最新草稿上的问题")
        known = {q["id"] for q in current["payload"]["draft"]["questions"]}
        unknown = set(cleaned) - known
        if unknown:
            raise ValidationError(f"未知问题 ID：{sorted(unknown)}")
        merged = {item["question_id"]: item["answer"] for item in current["payload"]["answers"]}
        merged.update(cleaned)
        ordered = [
            {"question_id": q["id"], "answer": merged[q["id"]]}
            for q in current["payload"]["draft"]["questions"]
            if q["id"] in merged
        ]
        parent_payload = current["payload"]
        new_payload = {"idea": parent_payload["idea"], "answers": ordered, "draft": parent_payload["draft"],
                       "market_intel_ref": parent_payload.get("market_intel_ref"),
                       "revision_history": parent_payload.get("revision_history", [])}
        identifier = new_id("proposal")
        timestamp = now()
        with self.store.transaction(immediate=True) as db:
            latest = db.execute(
                "SELECT id,status FROM proposals WHERE book_id=? ORDER BY version DESC LIMIT 1",
                (current["book_id"],),
            ).fetchone()
            if latest is None or latest["id"] != proposal_id or latest["status"] != "draft":
                raise ConflictError("该开书建议已不是最新草稿，请刷新后再操作")
            version = int(db.execute(
                "SELECT COALESCE(MAX(version),0)+1 FROM proposals WHERE book_id=?", (current["book_id"],)
            ).fetchone()[0])
            db.execute("UPDATE proposals SET status='superseded' WHERE id=?", (proposal_id,))
            db.execute(
                "INSERT INTO proposals(id,book_id,version,status,parent_id,market_intel_ref_json,payload_json,digest,"
                "created_at,confirmed_at,request_id,input_json) VALUES(?,?,?,?,?,?,?,?,?,NULL,?,?)",
                (
                    identifier, current["book_id"], version, "draft", proposal_id,
                    canonical_json(new_payload["market_intel_ref"]) if new_payload.get("market_intel_ref") is not None else "null",
                    canonical_json(new_payload),
                    payload_digest(new_payload), timestamp, request_id, canonical_json({"idea": new_payload["idea"]}),
                ),
            )
            db.execute(
                "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (
                    current["book_id"], "proposal.answered", "proposal", identifier, "author",
                    canonical_json({"answered": sorted(cleaned), "version": version}), timestamp,
                ),
            )
        result = self.get(identifier)
        self.store.save_command_result(request_id, "proposal.answer", command_payload, result)
        return result

    def confirm(
        self,
        proposal_id: str,
        *,
        request_id: str,
        accept_recommended: bool = False,
        confirmed_by: str = "author",
    ) -> dict[str, Any]:
        command_payload = {
            "proposal_id": proposal_id, "accept_recommended": bool(accept_recommended), "confirmed_by": confirmed_by
        }
        cached = self.store.run_command(request_id, "proposal.confirm", command_payload)
        if cached is not None:
            return cached
        current = self.get(proposal_id)
        if current["status"] != "draft":
            raise ConflictError("只有最新草稿可以确认")
        draft = current["payload"]["draft"]
        answers = {item["question_id"]: item["answer"] for item in current["payload"]["answers"]}
        missing = [q for q in draft["questions"] if q["id"] not in answers]
        if missing and not accept_recommended:
            raise ValidationError("尚有未回答问题；请逐项回答，或明确选择采纳所有已展示的推荐")
        if accept_recommended:
            for q in missing:
                answers[q["id"]] = q["recommended"]
        ordered = [
            {"question_id": q["id"], "answer": answers[q["id"]]}
            for q in draft["questions"]
        ]
        timestamp = now()
        final_payload = {
            "idea": current["payload"]["idea"],
            "answers": ordered,
            "draft": draft,
            "market_intel_ref": current["payload"].get("market_intel_ref"),
            "confirmed_by": confirmed_by,
            "confirmed_at": timestamp,
        }
        with self.store.transaction(immediate=True) as db:
            latest = db.execute(
                "SELECT id,status FROM proposals WHERE book_id=? ORDER BY version DESC LIMIT 1",
                (current["book_id"],),
            ).fetchone()
            if latest is None or latest["id"] != proposal_id or latest["status"] != "draft":
                raise ConflictError("该开书建议已变化，不能确认旧版本")
            db.execute(
                "UPDATE proposals SET status='superseded' WHERE book_id=? AND status='confirmed' AND id!=?",
                (current["book_id"], proposal_id),
            )
            db.execute(
                "UPDATE proposals SET status='confirmed',confirmed_at=?,payload_json=?,digest=? WHERE id=?",
                (timestamp, canonical_json(final_payload), payload_digest(final_payload), proposal_id),
            )
            db.execute(
                "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (
                    current["book_id"], "proposal.confirmed", "proposal", proposal_id, confirmed_by,
                    canonical_json({"version": current["version"], "answers": ordered,
                                    "market_intel_ref": ({"title": (final_payload.get("market_intel_ref") or {}).get("title"),
                                                          "sha256": (final_payload.get("market_intel_ref") or {}).get("sha256")}
                                                         if final_payload.get("market_intel_ref") else None)}),
                    timestamp,
                ),
            )
        result = self.get(proposal_id)
        self.store.save_command_result(request_id, "proposal.confirm", command_payload, result)
        return result
