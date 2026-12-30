"""P3 发布资料：20,000 字门、独立 story-publish、字段/封面提示词与作者确认。"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from .codex_adapter import CodexExecAdapter, CodexRunRequest
from .codex_runtime import load_codex_runtime
from .contracts import SCHEMA_PATH as TASK_SCHEMA_PATH, parse_task_envelope
from .errors import ConflictError, NotFoundError, ValidationError
from .skills_pin import PinnedSkillSnapshot, sha256_file
from .store import PipelineStore, canonical_json, new_id, now


class ReleaseProfileNotDue(ValidationError):
    pass


def _split_tags(value: str) -> list[str]:
    return [item.strip() for item in re.split(r"[、,，]", value or "") if item.strip()]


def validate_tags_against_options(fields: dict[str, Any], options: dict[str, Any]) -> list[str]:
    """用发布器返回的候选核对作者已确认标签；不复制平台候选字典。"""
    errors: list[str] = []
    limits = {"reading_tags": {"主分类": 1, "主题": 2, "角色": 2, "情节": 2},
              "content_tags": {"情节": 4, "情感": 2, "人设": 4, "世界观": 1}}
    for section in ("reading_tags", "content_tags"):
        groups = fields.get(section) or {}
        choices = options.get("reading" if section == "reading_tags" else "content") or {}
        for group, raw in groups.items():
            selected = _split_tags(raw)
            if len(selected) > limits[section].get(group, 0):
                errors.append(f"{section}.{group} 超过平台上限 {limits[section].get(group, 0)}")
            allowed = set(choices.get(group) or [])
            for tag in selected:
                if tag not in allowed:
                    errors.append(f"{section}.{group} 标签不在当前平台候选：{tag}")
    return errors


def _field_lines(lines: list[str]) -> dict[str, str]:
    fields: dict[str, str] = {}
    current: str | None = None
    for raw in lines:
        match = re.match(r"^\s*[-*]\s*([^：:]+?)[：:]\s*(.*)$", raw)
        if match:
            current = match.group(1).strip()
            fields[current] = match.group(2).strip()
        elif current is not None and raw.strip():
            fields[current] = (fields[current] + "\n" + raw.strip()).strip()
    return fields


def parse_release_material(text: str) -> dict[str, Any]:
    text = text.lstrip("\ufeff \t\r\n")
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if not text.startswith("> 格式版本："):
        raise ValidationError("发布资料缺少 story-publish 四行元信息头")
    title_match = re.search(r"^# 书本名称[：:][ \t]*(.*)$", text, re.M)
    if not title_match:
        raise ValidationError("发布资料缺少 书本名称")
    title = title_match.group(1).strip()
    if not title or title.startswith("<"):
        raise ValidationError("发布资料书名尚未确认")
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in lines:
        heading = re.match(r"^##\s+(.+?)\s*$", line)
        if heading:
            current = heading.group(1).strip(); sections[current] = []
        elif current:
            sections[current].append(line)
    basic_lines = []
    for line in lines:
        if line.startswith("## "):
            break
        if re.match(r"^\s*-\s+", line):
            basic_lines.append(line)
    basics = _field_lines(basic_lines)
    cover = _field_lines(sections.get("封面", []))
    reading = _field_lines(sections.get("阅读标签", []))
    content = _field_lines(sections.get("内容标签", []))
    synopsis = "\n".join(sections.get("作品简介", [])).strip()
    prompt = cover.get("提示词", "").strip()
    fields = {
        "book_title": title, "pen_name": basics.get("作者/笔名", ""), "mode": basics.get("签约模式", ""),
        "audience": basics.get("目标读者", ""), "protagonist1": basics.get("主角1", ""),
        "protagonist2": basics.get("主角2", ""), "synopsis": synopsis,
        "reading_tags": reading, "content_tags": content,
        "pending_author": "\n".join(sections.get("待作者确认", [])).strip(),
        "pending_platform": "\n".join(sections.get("待平台核实", [])).strip(),
    }
    states = {}
    for key, value in fields.items():
        if key in {"pending_author", "pending_platform"}: continue
        if isinstance(value, dict):
            states[key] = {k: ("suggested" if v.strip() else "pending") for k, v in value.items()}
        else:
            states[key] = "suggested" if str(value).strip() else "pending"
    return {"fields": fields, "field_states": states, "cover_prompt": prompt,
            "cover_mode": cover.get("模式", ""), "cover_strategy": "platform_auto_cover"}


class ReleaseProfileService:
    def __init__(self, store: PipelineStore, snapshot: PinnedSkillSnapshot, *, adapter: CodexExecAdapter | None = None,
                 artifact_root: Path, codex_home: Path, timeout_seconds: float = 900):
        self.store, self.snapshot = store, snapshot
        self.adapter = adapter or CodexExecAdapter(); self.artifact_root, self.codex_home = Path(artifact_root), Path(codex_home)
        self.timeout_seconds = timeout_seconds

    def _require_publish_enabled(self, book_id: str) -> None:
        book = self.store.get_book(book_id)
        if not int(book.get("publish_enabled", 0)):
            raise ValidationError("本书选择了“仅写作”，未启用发布模块；如需发布请先在发布页启用")

    def _threshold_status(self, book_id: str) -> dict[str, Any]:
        book = self.store.get_book(book_id)
        with self.store.transaction() as db:
            rows = [dict(r) for r in db.execute(
                "SELECT target_chapters_json FROM writing_runs WHERE book_id=? AND status='approved' "
                "AND artifact_version_id IS NOT NULL AND superseded_by_run_id IS NULL",
                (book_id,),
            )]
        approved = sorted({int(n) for row in rows for n in json.loads(row["target_chapters_json"])})
        state_path = Path(book["directory"]) / "追踪" / "_tracking-state.json"
        if not state_path.is_file():
            return {"due": False, "total": 0, "approved": approved, "reason": "尚无固定技能追踪状态"}
        state = json.loads(state_path.read_text(encoding="utf-8"))
        records = state.get("wordcount_records") or {}
        total = sum(int((records.get(str(n)) or {}).get("actual") or 0) for n in approved)
        first_ten = all(n in approved for n in range(1, 11))
        return {"due": first_ten and total >= 20000, "total": total, "approved": approved,
                "first_ten": first_ten, "unit": "visible_chars_v1"}

    def existing(self, book_id: str) -> dict[str, Any] | None:
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM release_profiles WHERE book_id=? ORDER BY version DESC LIMIT 1", (book_id,)).fetchone()
        return self._record(row) if row else None

    @staticmethod
    def _record(row: sqlite3.Row) -> dict[str, Any]:
        value = dict(row); value["fields"] = json.loads(value.pop("fields_json")); return value

    def get(self, profile_id: str) -> dict[str, Any]:
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM release_profiles WHERE id=?", (profile_id,)).fetchone()
        if row is None: raise NotFoundError("发布资料不存在")
        return self._record(row)

    def refresh_from_file(self, profile_id: str) -> dict[str, Any]:
        """解析器修订后，从同一未确认草稿文件重读字段；不调用模型、不改变文件。"""
        profile = self.get(profile_id)
        self._require_publish_enabled(profile["book_id"])
        if profile["status"] != "draft":
            raise ConflictError("只有草稿可从文件重解析")
        path = Path(profile["file_path"])
        if not path.is_file() or sha256_file(path) != profile["raw_sha256"]:
            raise ConflictError("发布资料文件已变化，需要重新生成/核验")
        text = path.read_text(encoding="utf-8")
        # 未填写的空书名是合法的“待作者处理”状态；重解析允许保留空值并重新交给作者。
        patched = re.sub(r"^# 书本名称[：:][ \t]*.*$", "# 书本名称：未定", text, count=1, flags=re.M)
        parsed = parse_release_material(patched)
        if not text.lstrip().startswith(">"):
            raise ValidationError("发布资料格式无效")
        parsed["fields"]["book_title"] = ""
        with self.store.transaction(immediate=True) as db:
            db.execute("UPDATE release_profiles SET fields_json=? WHERE id=?",
                       (canonical_json({"fields": parsed["fields"], "field_states": parsed["field_states"]}), profile_id))
        return self.get(profile_id)

    def update_draft(self, profile_id: str, *, fields: dict[str, Any], cover_prompt: str, request_id: str) -> dict[str, Any]:
        """作者手动补全/修改草稿字段；不调用模型、不改原始生成文件。"""
        payload = {"profile_id": profile_id, "fields": fields, "cover_prompt": cover_prompt}
        cached = self.store.run_command(request_id, "release_profile.update_draft", payload)
        if cached is not None:
            return cached
        profile = self.get(profile_id)
        self._require_publish_enabled(profile["book_id"])
        if profile["status"] != "draft":
            raise ConflictError("只有草稿可编辑")
        raw_path = Path(profile["file_path"])
        if not raw_path.is_file() or sha256_file(raw_path) != profile["raw_sha256"]:
            raise ConflictError("原始发布资料文件已变化，需重新生成后再编辑")
        required_keys = {"book_title", "pen_name", "mode", "audience", "protagonist1", "protagonist2", "synopsis", "reading_tags", "content_tags", "pending_author", "pending_platform"}
        if not isinstance(fields, dict) or set(fields) != required_keys:
            raise ValidationError("发布资料字段结构无效")
        for key in ("reading_tags", "content_tags"):
            if not isinstance(fields[key], dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in fields[key].items()):
                raise ValidationError(f"{key} 结构无效")
        if len(str(fields.get("synopsis", ""))) > 500:
            raise ValidationError("作品简介不能超过 500 字")
        if not isinstance(cover_prompt, str) or len(cover_prompt) > 4000:
            raise ValidationError("封面提示词无效")
        states: dict[str, Any] = {}
        for key, value in fields.items():
            if key in {"pending_author", "pending_platform"}:
                continue
            if isinstance(value, dict):
                states[key] = {k: ("confirmed" if v.strip() else "pending") for k, v in value.items()}
            else:
                states[key] = "confirmed" if str(value).strip() else "pending"
        with self.store.transaction(immediate=True) as db:
            db.execute("UPDATE release_profiles SET fields_json=?,cover_prompt=? WHERE id=?",
                       (canonical_json({"fields": fields, "field_states": states}), cover_prompt.strip(), profile_id))
            db.execute("INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                       (profile["book_id"], "release_profile.draft_updated", "release_profile", profile_id, "author", "{}", now()))
        result = self.get(profile_id)
        self.store.save_command_result(request_id, "release_profile.update_draft", payload, result)
        return result

    def revise(self, profile_id: str, *, fields: dict[str, Any], cover_prompt: str, request_id: str) -> dict[str, Any]:
        """从已确认版本创建新草稿；旧确认保持未改，确认新稿时才 supersede。"""
        payload = {"source_profile_id": profile_id, "fields": fields, "cover_prompt": cover_prompt}
        cached = self.store.run_command(request_id, "release_profile.revise", payload)
        if cached is not None:
            return cached
        source = self.get(profile_id)
        self._require_publish_enabled(source["book_id"])
        if source["status"] != "confirmed":
            raise ConflictError("只有已确认版本可据此创建修订草稿")
        identifier = new_id("release"); timestamp = now()
        with self.store.transaction(immediate=True) as db:
            version = int(db.execute("SELECT COALESCE(MAX(version),0)+1 FROM release_profiles WHERE book_id=?", (source["book_id"],)).fetchone()[0])
            db.execute(
                "INSERT INTO release_profiles(id,book_id,version,status,file_path,raw_sha256,fields_json,cover_prompt,created_at,request_id)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (identifier, source["book_id"], version, "draft", source["file_path"], source["raw_sha256"],
                 source["fields"] if isinstance(source["fields"], str) else canonical_json(source["fields"]), source["cover_prompt"], timestamp, request_id),
            )
            db.execute("INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                       (source["book_id"], "release_profile.revision_draft_created", "release_profile", identifier, "author",
                        canonical_json({"source_profile_id": profile_id, "version": version}), timestamp))
        # update_draft 要求纯 draft；以不同命令键调用，事务外缓存。
        result = self.update_draft(identifier, fields=fields, cover_prompt=cover_prompt, request_id="revise-edit:" + request_id)
        self.store.save_command_result(request_id, "release_profile.revise", payload, result)
        return result

    def generate(self, book_id: str, *, request_id: str) -> dict[str, Any]:
        book = self.store.get_book(book_id)
        self._require_publish_enabled(book_id)
        payload = {"book_id": book_id}
        cached = self.store.run_command(request_id, "release_profile.generate", payload)
        if cached is not None: return cached
        existing = self.existing(book_id)
        if existing is not None and existing["status"] in {"draft", "confirmed"}:
            return existing
        with self.store.transaction() as db:
            active = db.execute(
                "SELECT id,status FROM writing_runs WHERE book_id=? AND status IN ('queued','running') LIMIT 1",
                (book_id,),
            ).fetchone()
        if active is not None:
            raise ConflictError("本书有写作/返修任务正在进行或排队；请等待完成并审阅后再生成发布资料")
        threshold = self._threshold_status(book_id)
        if not threshold["due"]:
            if not threshold.get("first_ten"):
                raise ReleaseProfileNotDue(f"必须先完成并批准前10章正文，才能生成发布资料；当前已通过章 {threshold['approved']}")
            raise ReleaseProfileNotDue(f"前10章已通过但尚未达到发布资料门槛：当前固定技能计数 {threshold['total']} / 20000 字")
        run_dir = self.artifact_root / "release-profile" / request_id.replace("/", "_")[:100]
        run_dir.mkdir(parents=True, exist_ok=True); self.codex_home.mkdir(parents=True, exist_ok=True)
        skill = self.snapshot.skill_dir("story-publish")
        prompt = "\n".join([
            "【笔阵协调说明】", f"固定技能：{self.snapshot.label()}；本轮只读并执行唯一技能目录 {skill} 的 SKILL.md。",
            "禁止读取全局 skills、skills/oh-story 或其他同名副本；不要联网。",
            f"书目录：{Path(book['directory']).resolve()}。使用 story-publish 为番茄长篇现有正文生成并保存 发布资料-番茄小说.md。",
            "签约模式必须是完本模式；目标平台番茄小说。封面策略为平台自动生成，不要生成/上传图片；在封面小节保存可用提示词。",
            "缺失字段留空并列出待作者确认，建议不能冒充已确认；不要平台开书或发布。",
            "最终回复仅为符合给定 schema 的结果信封 JSON，不附加 Markdown 围栏。",
        ])
        runtime = load_codex_runtime(); env = runtime.child_environment(); env["CODEX_HOME"] = str(self.codex_home); env["PYTHONDONTWRITEBYTECODE"] = "1"
        req = CodexRunRequest(prompt=prompt, cwd=Path(book["directory"]), last_message_path=run_dir/"last.json",
                              events_path=run_dir/"events.jsonl", stderr_path=run_dir/"stderr.log", output_schema_path=TASK_SCHEMA_PATH,
                              sandbox="workspace-write", network_access=False, timeout_seconds=self.timeout_seconds,
                              extra_args=tuple(runtime.provider_args)+("--add-dir", str(self.snapshot.skills_root)), env=env)
        outcome = self.adapter.run(req)
        if not outcome.ok:
            raise ValidationError(f"发布资料 Codex 运行未成功：{outcome.error or outcome.state}")
        envelope = parse_task_envelope(outcome.last_message or "")
        if envelope["outcome"] in {"blocked", "needs_author"}:
            raise ValidationError(f"发布资料需要作者处理：{envelope['summary']}")
        target = Path(book["directory"]) / "发布资料-番茄小说.md"
        if not target.is_file():
            raise ValidationError("Codex 未写出 发布资料-番茄小说.md")
        parsed = parse_release_material(target.read_text(encoding="utf-8"))
        if not parsed["cover_prompt"]:
            raise ValidationError("发布资料未给出封面提示词，不能进入确认")
        identifier = new_id("release"); timestamp = now()
        with self.store.transaction(immediate=True) as db:
            version = int(db.execute("SELECT COALESCE(MAX(version),0)+1 FROM release_profiles WHERE book_id=?", (book_id,)).fetchone()[0])
            db.execute("INSERT INTO release_profiles(id,book_id,version,status,file_path,raw_sha256,fields_json,cover_prompt,created_at,request_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (identifier, book_id, version, "draft", str(target.resolve()), sha256_file(target), canonical_json({"fields": parsed["fields"], "field_states": parsed["field_states"]}), parsed["cover_prompt"], timestamp, request_id))
            db.execute("INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                       (book_id, "release_profile.draft_generated", "release_profile", identifier, "codex-story-publish",
                        canonical_json({"version": version, "threshold_total": threshold["total"], "cover_strategy": "platform_auto_cover"}), timestamp))
        result = self.get(identifier); self.store.save_command_result(request_id, "release_profile.generate", payload, result); return result

    def confirm(self, profile_id: str, *, request_id: str, confirmed_by: str = "author") -> dict[str, Any]:
        payload = {"profile_id": profile_id, "confirmed_by": confirmed_by}
        cached = self.store.run_command(request_id, "release_profile.confirm", payload)
        if cached is not None: return cached
        profile = self.get(profile_id)
        self._require_publish_enabled(profile["book_id"])
        if profile["status"] != "draft": raise ConflictError("只有草稿可确认")
        if not Path(profile["file_path"]).is_file() or sha256_file(Path(profile["file_path"])) != profile["raw_sha256"]:
            raise ConflictError("发布资料文件已变化，需刷新草案并重新确认")
        fields = profile["fields"]["fields"]
        if not fields.get("book_title") or len(fields.get("synopsis", "")) < 50 or fields.get("mode") != "完本模式" or not fields.get("audience") or not fields.get("reading_tags", {}).get("主分类"):
            raise ValidationError("发布资料缺书名/至少50字简介/完本模式/目标读者/主分类等必填")
        if not profile["cover_prompt"].strip(): raise ValidationError("缺少封面提示词")
        timestamp = now()
        with self.store.transaction(immediate=True) as db:
            db.execute("UPDATE release_profiles SET status='superseded' WHERE book_id=? AND status='confirmed' AND id!=?", (profile["book_id"], profile_id))
            db.execute("UPDATE release_profiles SET status='confirmed',confirmed_at=?,confirmed_by=? WHERE id=?", (timestamp, confirmed_by, profile_id))
            db.execute("INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                       (profile["book_id"], "release_profile.confirmed", "release_profile", profile_id, confirmed_by,
                        canonical_json({"version": profile["version"], "cover_strategy": "platform_auto_cover"}), timestamp))
        result = self.get(profile_id); self.store.save_command_result(request_id, "release_profile.confirm", payload, result); return result

    def record_publisher_validation(self, profile_id: str, options: dict[str, Any]) -> dict[str, Any]:
        """真实只读候选核对通过后记录事件；不把缓存冒称实时平台已确认。"""
        profile = self.get(profile_id)
        self._require_publish_enabled(profile["book_id"])
        errors = validate_tags_against_options(profile["fields"]["fields"], options)
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                (profile["book_id"], "release_profile.publisher_options_checked", "release_profile", profile_id, "publisher-gateway",
                 canonical_json({"ok": not errors, "errors": errors, "options_updated_at": options.get("updated_at")}), now()),
            )
        if errors:
            raise ValidationError("；".join(errors))
        return {"ok": True, "options_updated_at": options.get("updated_at")}
