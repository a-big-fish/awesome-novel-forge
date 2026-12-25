"""有界继续授权：作者授权代理逐批签认，Gate 通过且累计/范围不越界。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any

from .errors import AuthorizationError, ConflictError, NotFoundError, ValidationError
from .store import PipelineStore, canonical_json, new_id, now


class ContinueAuthorizationService:
    """只处理继续审批，不执行 Codex，也不授权平台动作。"""

    def __init__(self, store: PipelineStore):
        self.store = store

    def grant(
        self,
        *,
        book_id: str,
        granted_by: str,
        delegate: str,
        max_total_chapters: int = 10,
        max_batch_chapters: int = 3,
        start_chapter: int = 1,
        expires_at: str | None = None,
        conditions: dict[str, Any] | None = None,
        request_id: str,
    ) -> dict[str, Any]:
        book = self.store.get_book(book_id)
        if not granted_by.strip() or not delegate.strip() or granted_by.strip() == delegate.strip():
            raise ValidationError("授权人与代理必须是不同的明确主体")
        if not (1 <= max_batch_chapters <= 3):
            raise ValidationError("每批上限只允许 1–3 章")
        if start_chapter < 1 or max_total_chapters < max_batch_chapters:
            raise ValidationError("授权范围无效")
        if max_total_chapters > 10 and int(book.get("publish_enabled", 0)):
            raise ValidationError("启用发布的书仍需在前 10 章完成发布资料；仅写作的书可以继续超过十章")
        default_conditions = {
            "gate_passed": True,
            "unresolved_hard_issues": False,
            "stop_at_total_chapters": max_total_chapters,
            "platform_actions_allowed": False,
        }
        conditions = {**default_conditions, **(conditions or {})}
        if conditions["gate_passed"] is not True or conditions["unresolved_hard_issues"] is not False:
            raise ValidationError("授权条件必须要求 Gate 通过且无未决硬问题")
        if conditions["platform_actions_allowed"] is not False:
            raise ValidationError("继续授权不得包含平台开书/发布")
        if conditions.get("stop_at_total_chapters") != max_total_chapters:
            raise ValidationError("授权停止章数不一致")
        payload = locals().copy()
        payload.pop("self")
        existing = self.store.run_command(request_id, "continue_authorization.grant", payload)
        if existing is not None:
            return existing
        identifier = new_id("continue")
        created = now()
        try:
            with self.store.transaction(immediate=True) as db:
                db.execute(
                    "INSERT INTO continue_authorizations(id,book_id,granted_by,delegate,start_chapter,"
                    "max_batch_chapters,max_total_chapters,conditions_json,created_at,expires_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        identifier,
                        book_id,
                        granted_by.strip(),
                        delegate.strip(),
                        start_chapter,
                        max_batch_chapters,
                        max_total_chapters,
                        canonical_json(conditions),
                        created,
                        expires_at,
                    ),
                )
                db.execute(
                    "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (
                        book_id,
                        "continue_authorization.granted",
                        "continue_authorization",
                        identifier,
                        granted_by.strip(),
                        canonical_json(
                            {
                                "delegate": delegate.strip(),
                                "start_chapter": start_chapter,
                                "max_batch_chapters": max_batch_chapters,
                                "max_total_chapters": max_total_chapters,
                                "conditions": conditions,
                            }
                        ),
                        created,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise ConflictError("授权写入冲突") from exc
        result = self.get(identifier)
        self.store.save_command_result(request_id, "continue_authorization.grant", payload, result)
        return result

    def revoke(self, authorization_id: str, *, revoked_by: str, reason: str = "") -> dict[str, Any]:
        with self.store.transaction(immediate=True) as db:
            row = db.execute(
                "SELECT * FROM continue_authorizations WHERE id=?", (authorization_id,)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"继续授权不存在：{authorization_id}")
            if row["granted_by"] != revoked_by.strip():
                raise AuthorizationError("只有授权人可撤销该授权")
            timestamp = now()
            db.execute(
                "UPDATE continue_authorizations SET revoked_at=?,revoked_by=?,revoke_reason=?"
                " WHERE id=? AND revoked_at IS NULL",
                (timestamp, revoked_by.strip(), reason, authorization_id),
            )
            db.execute(
                "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (
                    row["book_id"],
                    "continue_authorization.revoked",
                    "continue_authorization",
                    authorization_id,
                    revoked_by.strip(),
                    canonical_json({"reason": reason}),
                    timestamp,
                ),
            )
        return self.get(authorization_id)

    def get(self, authorization_id: str) -> dict[str, Any]:
        with self.store.transaction() as db:
            row = db.execute(
                "SELECT * FROM continue_authorizations WHERE id=?", (authorization_id,)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"继续授权不存在：{authorization_id}")
            decisions = [
                dict(item)
                for item in db.execute(
                    "SELECT * FROM review_decisions WHERE authorization_id=? ORDER BY created_at,rowid",
                    (authorization_id,),
                )
            ]
        value = dict(row)
        value["conditions"] = json.loads(value.pop("conditions_json"))
        approved: list[int] = []
        for item in decisions:
            item["batch_chapters"] = json.loads(item.pop("batch_chapters_json"))
            item["next_chapters"] = json.loads(item.pop("next_chapters_json"))
            item["gate_passed"] = bool(item["gate_passed"])
            if item["decision"] == "approved_continue":
                approved.extend(item["batch_chapters"])
        value["approved_chapters"] = approved
        value["approved_count"] = len(approved)
        value["remaining"] = max(0, value["max_total_chapters"] - len(approved))
        value["exhausted"] = len(approved) >= value["max_total_chapters"]
        value["decisions"] = decisions
        return value

    def _validate_grant_active(self, row: sqlite3.Row, at: str) -> None:
        if row["revoked_at"] is not None:
            raise AuthorizationError("继续授权已撤销")
        expires = row["expires_at"]
        if expires is not None:
            try:
                deadline = datetime.fromisoformat(expires)
                current = datetime.fromisoformat(at)
            except ValueError as exc:
                raise AuthorizationError("授权到期时间格式无效") from exc
            if deadline.tzinfo is None or current.tzinfo is None:
                raise AuthorizationError("授权到期时间必须带时区")
            if current >= deadline:
                raise AuthorizationError("继续授权已过期")

    @staticmethod
    def _contiguous(numbers: Any, *, label: str) -> list[int]:
        if not isinstance(numbers, (list, tuple)):
            raise ValidationError(f"{label}必须是章号列表")
        values = list(numbers)
        if not values:
            return []
        if any(type(value) is not int or value < 1 for value in values):
            raise ValidationError(f"{label}包含无效章号")
        if len(values) != len(set(values)) or values != list(range(values[0], values[0] + len(values))):
            raise ValidationError(f"{label}必须唯一且连续")
        return values

    def record_review(
        self,
        authorization_id: str,
        *,
        request_id: str,
        actor: str,
        authority: str,
        decision: str,
        batch_chapters: list[int],
        next_chapters: list[int] | None = None,
        gate_passed: bool = False,
        unresolved_hard_issues: bool = False,
        reason: str = "",
        artifact_version_id: str | None = None,
    ) -> dict[str, Any]:
        """在有效授权内记录一次审阅/继续决定。

        `approved_continue` 才消耗累计额度；`approved_stop` 与 `changes_requested` 不消耗。
        `next_chapters` 仅在批准继续时作为下一批范围；达到上限时不得再指定下一批。
        """

        if authority not in {"manual", "delegated"}:
            raise ValidationError("authority 须为 manual/delegated")
        if decision not in {"approved_continue", "approved_stop", "changes_requested"}:
            raise ValidationError("decision 无效")
        batch = self._contiguous(batch_chapters, label="batch_chapters")
        next_batch = self._contiguous(next_chapters or [], label="next_chapters")
        payload = {
            "authorization_id": authorization_id,
            "actor": actor,
            "authority": authority,
            "decision": decision,
            "batch_chapters": batch,
            "next_chapters": next_batch,
            "gate_passed": bool(gate_passed),
            "unresolved_hard_issues": bool(unresolved_hard_issues),
            "reason": reason,
            "artifact_version_id": artifact_version_id,
        }
        existing = self.store.run_command(request_id, "continue_review.record", payload)
        if existing is not None:
            return existing
        with self.store.transaction(immediate=True) as db:
            row = db.execute(
                "SELECT * FROM continue_authorizations WHERE id=?", (authorization_id,)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"继续授权不存在：{authorization_id}")
            current_time = now()
            self._validate_grant_active(row, current_time)
            if actor.strip() != row["delegate"] and actor.strip() != row["granted_by"]:
                raise AuthorizationError("决定人不是授权人或已登记代理")
            if authority == "delegated":
                if actor.strip() != row["delegate"]:
                    raise AuthorizationError("只有已登记的代理可使用 delegated 决定")
                if decision == "approved_continue" and not gate_passed:
                    raise AuthorizationError("Gate 未通过不能继续下一批")
                if unresolved_hard_issues:
                    raise AuthorizationError("存在未决硬问题不能继续")
                if "platform_actions_allowed" in json.loads(row["conditions_json"]):
                    if json.loads(row["conditions_json"])["platform_actions_allowed"]:
                        raise AuthorizationError("继续授权不包含平台动作")
            elif actor.strip() != row["granted_by"]:
                raise AuthorizationError("作者手动决定须由授权人作出")
            prior = [
                json.loads(item[0])
                for item in db.execute(
                    "SELECT batch_chapters_json FROM review_decisions"
                    " WHERE authorization_id=? AND decision='approved_continue' ORDER BY created_at,rowid",
                    (authorization_id,),
                )
            ]
            approved = [number for numbers in prior for number in numbers]
            if len(batch) > row["max_batch_chapters"]:
                raise AuthorizationError("本批超过三章/授权批次上限")
            if decision == "approved_continue":
                if approved:
                    expected_start = max(approved) + 1
                else:
                    expected_start = row["start_chapter"]
                if batch[0] != expected_start:
                    raise AuthorizationError("批准批次必须从下一未批准章连续开始，不能跳过或重复")
                new_total = len(approved) + len(batch)
                limit = row["max_total_chapters"]
                if new_total > limit:
                    raise AuthorizationError("累计批准超过授权上限，已拒绝自动扩章")
                if new_total >= limit and next_batch:
                    raise AuthorizationError("累计达到十章/授权上限后不得再指定下一批")
                if new_total < limit and next_batch:
                    if next_batch[0] != batch[-1] + 1:
                        raise AuthorizationError("下一批必须紧接已批准范围")
                    if len(next_batch) > row["max_batch_chapters"]:
                        raise AuthorizationError("下一批超过三章/授权批次上限")
                    if next_batch[-1] > start_limit(row):
                        raise AuthorizationError("下一批超出授权上限")
            elif next_batch:
                raise ValidationError("非继续决定不得指定下一批")
            identifier = new_id("decision")
            try:
                db.execute(
                    "INSERT INTO review_decisions(id,request_id,authorization_id,book_id,artifact_version_id,"
                    "batch_chapters_json,next_chapters_json,decision,authority,decided_by,reason,gate_passed,created_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        identifier,
                        request_id,
                        authorization_id,
                        row["book_id"],
                        artifact_version_id,
                        canonical_json(batch),
                        canonical_json(next_batch),
                        decision,
                        authority,
                        actor.strip(),
                        reason,
                        1 if gate_passed else 0,
                        current_time,
                    ),
                )
                db.execute(
                    "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (
                        row["book_id"],
                        "writing.review." + decision,
                        "continue_authorization",
                        authorization_id,
                        actor.strip(),
                        canonical_json(payload),
                        current_time,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ConflictError("审阅决定请求冲突") from exc
        result = self.get(authorization_id)
        result["decision_id"] = identifier
        self.store.save_command_result(request_id, "continue_review.record", payload, result)
        return result


def start_limit(row: sqlite3.Row) -> int:
    return int(row["start_chapter"]) + int(row["max_total_chapters"]) - 1
