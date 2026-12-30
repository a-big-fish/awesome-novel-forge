"""P4 桥接：已确认 ReleaseProfile → 发布器开书草案/持久幂等准备作业。"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from .errors import ConflictError, ValidationError
from .publisher_setup import current_book_share as _current_book_share
from .store import PipelineStore, canonical_json, new_id, now


def _tags(value: str) -> list[str]:
    return [item.strip() for item in value.replace("，", "、").replace(",", "、").split("、") if item.strip()]


def book_draft_from_profile(profile: dict[str, Any]) -> dict[str, Any]:
    if profile.get("status") != "confirmed":
        raise ValidationError("只有已确认的发布资料可映射为开书草案")
    if profile.get("cover_strategy") != "platform_auto_cover":
        raise ValidationError("MVP 只接受平台自动封面策略")
    value = profile["fields"]["fields"]
    if value.get("mode") != "完本模式" or not value.get("book_title") or len(value.get("synopsis", "")) < 50:
        raise ValidationError("已确认发布资料缺书名/简介/完本模式")
    reading = {key: _tags(value["reading_tags"].get(key, "")) for key in ("主分类", "主题", "角色", "情节")}
    content = {key: _tags(value["content_tags"].get(key, "")) for key in ("情节", "情感", "人设", "世界观")}
    if len(reading["主分类"]) != 1:
        raise ValidationError("已确认发布资料必须恰有一个阅读主分类")
    return {
        "title": value["book_title"], "synopsis": value["synopsis"],
        "protagonist1": value.get("protagonist1", ""), "protagonist2": value.get("protagonist2", ""),
        "mode": "完本模式", "audience": value["audience"], "reading": reading, "content": content,
        "cover_mode": "platform_auto", "cover_id": "",
    }


class PublishingBridge:
    def __init__(self, store: PipelineStore, gateway):
        self.store, self.gateway = store, gateway

    def _operation(self, operation_id: str) -> dict[str, Any]:
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM publisher_operations WHERE id=?", (operation_id,)).fetchone()
        if row is None: raise ValidationError("发布器桥接操作不存在")
        value = dict(row); value["request"] = json.loads(value.pop("request_json"))
        value["result"] = json.loads(value["result_json"]) if value.get("result_json") else None
        return value

    def prepare_book(self, book_id: str, *, request_id: str) -> dict[str, Any]:
        """从最新已确认资料构造草案；相同书/资料版本只用同一持久键，不自动创建。"""
        book = self.store.get_book(book_id)
        if not int(book.get("publish_enabled", 0)):
            raise ConflictError("本书选择了仅写作，发布模块未启用")
        if book.get("platform_book_id"):
            raise ConflictError("这本书已关联平台作品，不能再次准备/创建；请使用发布器原生工作台继续发布")
        with self.store.transaction() as db:
            profile_row = db.execute(
                "SELECT * FROM release_profiles WHERE book_id=? AND status='confirmed' ORDER BY version DESC LIMIT 1", (book_id,)
            ).fetchone()
        if profile_row is None: raise ValidationError("尚无已确认发布资料")
        profile = dict(profile_row); profile["fields"] = json.loads(profile["fields_json"])
        draft = book_draft_from_profile(profile)
        connection = self.gateway.connection()
        if not connection.get("connected"):
            raise ValidationError("发布器未连接/未登录，不能准备开书")
        account = str(connection.get("account_name") or "")
        if not account or profile["fields"]["fields"].get("pen_name") != account:
            raise ValidationError("已确认笔名与发布器当前账号不一致，请先修订资料，不能带错笔名开书")
        existing_books = connection.get("books") or []
        if any(isinstance(b, dict) and b.get("title") == draft["title"] for b in existing_books):
            raise ConflictError("平台上已有同名作品；请人工核对，不自动重复建书")
        key_digest = hashlib.sha256(f"{book_id}:{profile['id']}".encode()).hexdigest()[:32]
        key = "penzhen:book-prepare:" + key_digest
        attempt = new_id("pubop"); identifier = hashlib.sha256(f"book-prepare:{key}".encode()).hexdigest()[:32]
        payload = {"identifier": identifier, "draft": draft, "operation": "fill", "background_refresh": False, "ignore_duplicate": False}
        timestamp = now()
        with self.store.transaction() as db:
            row = db.execute("SELECT id FROM publisher_operations WHERE idempotency_key=?", (key,)).fetchone()
        if row is not None:
            # 同键重查发布器原任务，不新发任务；发布器若丢失该键会明确报错。
            found = self.gateway.find_by_request(key)
            if not found: raise ConflictError("本地已有准备操作，但发布器按该键查不到原任务；不自动重发")
            with self.store.transaction(immediate=True) as db:
                db.execute("UPDATE publisher_operations SET job_id=?,updated_at=? WHERE idempotency_key=?", (found["id"], timestamp, key))
            return self._operation(row["id"])
        submission = self.gateway.submit("book_setup_prepare", payload, idempotency_key=key)
        try:
            with self.store.transaction(immediate=True) as db:
                db.execute(
                    "INSERT INTO publisher_operations(id,book_id,profile_id,operation,idempotency_key,request_identifier,request_json,job_id,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (attempt, book_id, profile["id"], "book_setup_prepare", key, identifier, canonical_json(payload), submission.job_id, "submitted", timestamp, timestamp),
                )
                db.execute("INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                           (book_id, "publisher.prepare_submitted", "publisher_operation", attempt, "coordinator",
                            canonical_json({"job_id": submission.job_id, "profile_version": profile["version"], "idempotency_key": key}), timestamp))
        except Exception:
            # 本地写失败时发布器任务仍能被同键查回；不重发，由重试/恢复查询原任务。
            raise
        return self._operation(attempt)

    def refresh_operation(self, operation_id: str) -> dict[str, Any]:
        operation = self._operation(operation_id)
        job = self.gateway.get_job(operation["job_id"])
        result = job.get("result") if isinstance(job.get("result"), dict) else None
        prepared_job = (result or {}).get("prepared_job") if isinstance(result, dict) else None
        with self.store.transaction(immediate=True) as db:
            db.execute("UPDATE publisher_operations SET state=?,result_json=?,prepared_job=?,updated_at=? WHERE id=?",
                       (str(job.get("state") or "unknown"), canonical_json(job) if job else None, prepared_job, now(), operation_id))
            db.execute("INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                       (operation["book_id"], "publisher.operation_refreshed", "publisher_operation", operation_id, "coordinator",
                       canonical_json({"state": job.get("state"), "ready_to_create": (result or {}).get("ready_to_create")}), now()))
        if operation["operation"] == "book_setup_create" and job.get("state") == "SUCCEEDED":
            result = job.get("result") if isinstance(job.get("result"), dict) else {}
            if result.get("state") == "CREATED" and not self.store.get_book(operation["book_id"]).get("platform_book_id"):
                self.sync_created_book(operation["book_id"], operation["job_id"])
        return self._operation(operation_id)

    def get_operation(self, operation_id: str) -> dict[str, Any]:
        return self._operation(operation_id)

    def list_operations(self, book_id: str) -> list[dict[str, Any]]:
        with self.store.transaction() as db:
            rows = db.execute(
                "SELECT * FROM publisher_operations WHERE book_id=? ORDER BY created_at DESC,rowid DESC", (book_id,)
            ).fetchall()
        values = []
        for row in rows:
            item = dict(row)
            item["request"] = json.loads(item.pop("request_json"))
            raw = json.loads(item["result_json"]) if item.get("result_json") else None
            item["result"] = raw
            item.pop("result_json", None)
            values.append(item)
        return values

    def publication_overview(self, book_id: str) -> dict[str, Any]:
        """给笔阵工作台投影真实本地关联/发布器状态；不启动浏览器或平台任务。"""
        book = self.store.get_book(book_id)
        profile = None
        with self.store.transaction() as db:
            row = db.execute(
                "SELECT id,version,status,cover_strategy,confirmed_at,fields_json FROM release_profiles "
                "WHERE book_id=? ORDER BY version DESC LIMIT 1", (book_id,)
            ).fetchone()
        if row is not None:
            profile = dict(row)
            fields = json.loads(profile.pop("fields_json"))["fields"]
            profile["book_title"] = fields.get("book_title")
            profile["pen_name"] = fields.get("pen_name")
        gateway = {"available": False, "connected": False, "account_name": None, "platform_auto_cover": False,
                   "persistent_idempotency": False, "message": None}
        try:
            caps = self.gateway.capabilities()
            conn = self.gateway.connection()
            gateway = {
                "available": True, "connected": bool(conn.get("connected")), "account_name": conn.get("account_name"),
                "platform_auto_cover": bool(caps.platform_auto_cover),
                "persistent_idempotency": bool(caps.persistent_idempotency),
                "version": caps.version, "message": conn.get("message"),
            }
        except Exception as exc:
            gateway["message"] = str(exc)
        operations = [
            {**{k: op.get(k) for k in ("id", "operation", "state", "job_id", "prepared_job", "created_at", "updated_at")},
             "result": op.get("result")}
            for op in self.list_operations(book_id)[:8]
        ]
        return {
            "book": {"id": book["id"], "title": book["title"], "directory": book["directory"]},
            "platform_book": {
                "id": book.get("platform_book_id"), "title": book.get("platform_title"),
                "mode": book.get("platform_book_mode"),
            },
            "publish_enabled": bool(book.get("publish_enabled", 0)),
            "profile": profile, "gateway": gateway, "operations": operations,
        }

    def current_book_share(self, book_id: str, *, include_diagnostics: bool = True) -> dict[str, Any]:
        """只共享当前书允许字段；不含其它书、模型配置、Key、Cookie 或原始日志。"""
        book = self.store.get_book(book_id)
        with self.store.transaction() as db:
            profile_row = db.execute(
                "SELECT * FROM release_profiles WHERE book_id=? AND status='confirmed' "
                "ORDER BY version DESC LIMIT 1", (book_id,)
            ).fetchone()
            approved_rows = db.execute(
                "SELECT target_chapters_json FROM writing_runs WHERE book_id=? AND status='approved' "
                "AND artifact_version_id IS NOT NULL AND superseded_by_run_id IS NULL", (book_id,)
            ).fetchall()
            pending_rows = db.execute(
                "SELECT target_chapters_json FROM writing_runs WHERE book_id=? AND status='awaiting_review'",
                (book_id,),
            ).fetchall()
        profile = None
        if profile_row is not None:
            profile = dict(profile_row)
            profile["fields"] = json.loads(profile["fields_json"])
        approved = sorted({
            int(chapter) for row in approved_rows
            for chapter in json.loads(row["target_chapters_json"] or "[]")
        })
        pending = sorted({
            int(chapter) for row in pending_rows
            for chapter in json.loads(row["target_chapters_json"] or "[]")
        })
        return _current_book_share(
            book_id,
            book,
            release_profile=profile,
            platform={
                "book_id": book.get("platform_book_id"),
                "title": book.get("platform_title"),
                "mode": book.get("platform_book_mode"),
            },
            gate={"approved_chapters": approved, "pending": pending},
            diagnostics=self._share_diagnostics() if include_diagnostics else {
                "summary": "diagnostics omitted in book detail; use /publisher/share",
                "warnings": [],
            },
        )

    def _share_diagnostics(self) -> dict[str, Any]:
        """只给安全布尔值与版本；不返回账号名、Key、Cookie 或原始日志。"""
        try:
            caps = self.gateway.capabilities()
            conn = self.gateway.connection()
        except Exception:
            return {"summary": "publisher unavailable", "warnings": ["发布器网关不可用"]}
        connected = bool(conn.get("connected"))
        login = conn.get("login")
        logged_in = connected and (login == "LOGGED_IN" if login is not None else True)
        parts = [
            "online=true",
            f"connected={str(connected).lower()}",
            f"logged_in={str(logged_in).lower()}",
        ]
        version = getattr(caps, "version", None)
        if version:
            parts.append(f"version={version}")
        return {"summary": "; ".join(parts), "warnings": []}

    def _insert_operation(self, *, book_id: str, profile_id: str | None, operation: str, key: str,
                          identifier: str | None, payload: dict[str, Any], job_id: str) -> dict[str, Any]:
        attempt = new_id("pubop"); timestamp = now()
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "INSERT INTO publisher_operations(id,book_id,profile_id,operation,idempotency_key,request_identifier,request_json,job_id,state,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (attempt, book_id, profile_id, operation, key, identifier, canonical_json(payload), job_id, "submitted", timestamp, timestamp),
            )
            db.execute(
                "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                (book_id, "publisher." + operation + ".submitted", "publisher_operation", attempt, "coordinator",
                 canonical_json({"job_id": job_id, "idempotency_key": key}), timestamp),
            )
        return self._operation(attempt)

    def _operation_by_key(self, key: str) -> dict[str, Any] | None:
        with self.store.transaction() as db:
            row = db.execute("SELECT id FROM publisher_operations WHERE idempotency_key=?", (key,)).fetchone()
        return self._operation(row["id"]) if row else None

    def create_book(self, book_id: str, *, confirmation: str, request_id: str) -> dict[str, Any]:
        """作者明确确认后，从 SUCCEEDED 的 prepare 任务创建；不猜准备是否完成。"""
        book = self.store.get_book(book_id)
        if not int(book.get("publish_enabled", 0)):
            raise ConflictError("本书选择了仅写作，发布模块未启用")
        if book.get("platform_book_id"):
            raise ConflictError("本书已关联平台作品，不会重复创建")
        with self.store.transaction() as db:
            row = db.execute(
                "SELECT id FROM publisher_operations WHERE book_id=? AND operation='book_setup_prepare' AND state='SUCCEEDED' "
                "ORDER BY updated_at DESC,rowid DESC LIMIT 1", (book_id,),
            ).fetchone()
        if row is None:
            raise ValidationError("还没有成功完成的开书准备；请先准备并等待 ready_to_create=true")
        prepared = self.refresh_operation(row["id"])
        raw = prepared.get("result") or {}; result = raw.get("result") if isinstance(raw, dict) else {}
        if not isinstance(result, dict) or result.get("ready_to_create") is not True or not result.get("prepared_job"):
            raise ValidationError("开书准备尚未 ready_to_create；不能创建")
        draft = prepared["request"]["draft"]
        expected = f"确认创建《{draft['title']}》"
        if confirmation != expected:
            raise ValidationError("创建确认与当前书名不匹配；请重新核对已确认发布资料")
        key = "penzhen:book-create:" + prepared["id"]
        existing = self._operation_by_key(key)
        if existing:
            return self.refresh_operation(existing["id"])
        payload = {"identifier": prepared["request_identifier"], "prepared_job": result["prepared_job"],
                   "draft": draft, "confirmation": expected, "ignore_duplicate": False}
        submission = self.gateway.submit("book_create", payload, idempotency_key=key)
        return self._insert_operation(book_id=book_id, profile_id=prepared["profile_id"], operation="book_setup_create",
                                      key=key, identifier=prepared["request_identifier"], payload=payload, job_id=submission.job_id)

    def plan_book(self, book_id: str, *, volume: str | None = None, start: int = 1, end: int = 10,
                  request_id: str) -> dict[str, Any]:
        """用已关联平台新作生成完本前 10 章计划；只创建计划，不提交章节。"""
        book = self.store.get_book(book_id)
        if not int(book.get("publish_enabled", 0)):
            raise ConflictError("本书选择了仅写作，发布模块未启用")
        if not book.get("platform_book_id"):
            raise ValidationError("尚未创建并关联平台作品，不能生成发布计划")
        if start != 1 or end not in {3, 6, 9, 10}:
            raise ValidationError("统一工作台只开放验收新作前 1–3、6、9、10 章的完本计划")
        with self.store.transaction() as db:
            pr = db.execute("SELECT * FROM release_profiles WHERE book_id=? AND status='confirmed' ORDER BY version DESC LIMIT 1", (book_id,)).fetchone()
        if pr is None:
            raise ValidationError("需要已确认发布资料")
        profile_fields = json.loads(pr["fields_json"])["fields"]
        volume = volume or "第一卷：默认"
        key = "penzhen:plan:" + hashlib.sha256(f"{book_id}:{book['platform_book_id']}:{pr['id']}:{volume}:{start}-{end}".encode()).hexdigest()[:32]
        existing = self._operation_by_key(key)
        if existing:
            return self.refresh_operation(existing["id"])
        settings = {"platform_title": book.get("platform_title") or profile_fields["book_title"], "volume": volume,
                    "publish_mode": "complete", "daily_chapters": 0, "daily_overrides": {}, "start_date": None,
                    "publish_time": None, "paragraph_mode": "auto", "strip_indent": True, "remove_tail_notes": True}
        payload = {"path": book["directory"], "book_id": book["platform_book_id"], "settings": settings, "start": start, "end": end,
                   "overwrite_drafts": False, "overwrite_ack": "", "debug_capture": False, "auto_range": False}
        submission = self.gateway.submit("plan", payload, idempotency_key=key)
        return self._insert_operation(book_id=book_id, profile_id=pr["id"], operation="plan", key=key,
                                      identifier=None, payload=payload, job_id=submission.job_id)

    def submit_batch(self, book_id: str, *, plan_id: str, chapters: list[int], confirmation: str,
                     request_id: str) -> dict[str, Any]:
        """只提交该计划内最早连续前 10 章；串行提交由发布器执行并持久记账。"""
        book = self.store.get_book(book_id)
        if not int(book.get("publish_enabled", 0)):
            raise ConflictError("本书选择了仅写作，发布模块未启用")
        if not book.get("platform_book_id"):
            raise ValidationError("尚未关联平台作品")
        if not chapters or chapters != list(range(1, len(chapters) + 1)) or len(chapters) > 10:
            raise ValidationError("只允许从第 1 章连续提交到最多第 10 章")
        ops = [op for op in self.list_operations(book_id) if op["operation"] == "plan" and op["state"] == "SUCCEEDED"]
        plan_op = next((op for op in ops if ((op.get("result") or {}).get("result") or {}).get("web_plan_id") == plan_id), None)
        if plan_op is None:
            raise ValidationError("没有找到本机发布器为本书生成的有效计划，请刷新并重新生成")
        plan_result = plan_op["result"]["result"]
        if plan_result.get("blocked"):
            raise ValidationError("计划存在阻断项，请先解决并重新生成计划")
        action_numbers = {a.get("chapter_no") for a in plan_result.get("actions", []) if a.get("kind") == "CREATE"}
        if not set(chapters).issubset(action_numbers):
            raise ValidationError("所选章节不都在计划的可提交范围")
        expected = f"串行提交 {len(chapters)} 章：" + "、".join(map(str, chapters))
        if confirmation != expected:
            raise ValidationError("批次确认文字与章节清单不一致")
        key = "penzhen:batch:" + hashlib.sha256(f"{book_id}:{plan_id}:{','.join(map(str, chapters))}".encode()).hexdigest()[:32]
        existing = self._operation_by_key(key)
        if existing:
            return self.refresh_operation(existing["id"])
        payload = {"plan_id": plan_id, "chapters": chapters, "confirmation": expected, "foreground": False}
        submission = self.gateway.submit("execute_batch", payload, idempotency_key=key)
        return self._insert_operation(book_id=book_id, profile_id=plan_op.get("profile_id"), operation="execute_batch", key=key,
                                      identifier=None, payload=payload, job_id=submission.job_id)

    def sync_created_book(self, book_id: str, job_id: str) -> dict[str, Any]:
        """从明确创建回执回读真实作品号并持久关联；只接受 CREATED，不猜 ID。"""
        job = self.gateway.get_job(job_id)
        book = self.store.get_book(book_id)
        if not int(book.get("publish_enabled", 0)):
            raise ValidationError("本书选择了仅写作，不能写入平台作品关联")
        result = job.get("result") if isinstance(job, dict) else None
        if job.get("state") != "SUCCEEDED" or not isinstance(result, dict) or result.get("state") != "CREATED":
            raise ValidationError("创建回执尚未明确 CREATED，不写入平台作品关联")
        platform_id = str(result.get("book_id") or "")
        if not platform_id.isdigit() or not result.get("title") or result.get("created") is not True:
            raise ValidationError("创建回执缺少真实作品号/书名/created=true")
        if book.get("platform_book_id") == platform_id:
            return book
        timestamp = now()
        with self.store.transaction(immediate=True) as db:
            db.execute("UPDATE books SET platform_book_id=?,platform_title=?,platform_book_mode=? WHERE id=?",
                       (platform_id, result["title"], "完本模式", book_id))
            db.execute("INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                       (book_id, "publisher.book_created", "book", book_id, "coordinator",
                        canonical_json({"job_id": job_id, "platform_book_id": platform_id, "platform_title": result["title"], "book_mode": "完本模式", "created": True}), timestamp))
        return self.store.get_book(book_id)
