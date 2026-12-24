"""发布器桥接的稳定业务契约与内存假实现。

真实 HTTP 适配属于 P4；本模块的假实现只用于验证编排层调用方式、持久键语义和
失败分支。它不会模拟浏览器，也不会被生产入口选为发布引擎。
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from typing import Any, Mapping, Protocol, runtime_checkable

from .errors import ConflictError, PipelineError
from .store import new_id, now, payload_digest


class PublisherUnavailable(PipelineError):
    code = "E_PUBLISHER_UNAVAILABLE"


class PublisherBusy(PipelineError):
    code = "E_PUBLISHER_BUSY"


class PublisherConflict(ConflictError):
    code = "E_IDEMPOTENCY_CONFLICT"


class PublisherNotFound(PipelineError):
    code = "E_PUBLISHER_JOB_NOT_FOUND"


OPERATIONS = {
    "plan",
    "book_setup_prepare",
    "book_create",
    "book_create_check",
    "execute_batch",
    "batch_refresh",
    "stop_job",
}


@dataclass(frozen=True)
class PublisherCapabilities:
    name: str
    version: str
    modes: tuple[str, ...]
    platform_auto_cover: bool
    persistent_idempotency: bool
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "modes": list(self.modes),
            "platform_auto_cover": self.platform_auto_cover,
            "persistent_idempotency": self.persistent_idempotency,
            "note": self.note,
        }


@dataclass(frozen=True)
class PublisherSubmission:
    job_id: str
    replayed: bool


@runtime_checkable
class PublisherGateway(Protocol):
    def capabilities(self) -> PublisherCapabilities: ...

    def submit(
        self,
        operation: str,
        payload: Mapping[str, Any],
        *,
        idempotency_key: str,
    ) -> PublisherSubmission: ...

    def get_job(self, job_id: str) -> dict[str, Any]: ...

    def find_by_request(self, idempotency_key: str) -> dict[str, Any] | None: ...


class InMemoryPublisherGateway:
    """只用于单元验收的假网关；数据不持久化，不代表发布器真实行为。"""

    def __init__(self, *, auto_cover: bool = True, persistent_idempotency: bool = True):
        self._capabilities = PublisherCapabilities(
            name="in-memory-fake-publisher",
            version="test",
            modes=("complete",),
            platform_auto_cover=auto_cover,
            persistent_idempotency=persistent_idempotency,
            note="仅供测试；不能作为真实发布证据",
        )
        self._jobs: dict[str, dict[str, Any]] = {}
        self._by_key: dict[str, str] = {}
        self._active: str | None = None
        self.calls: list[dict[str, Any]] = []

    def capabilities(self) -> PublisherCapabilities:
        return self._capabilities

    def submit(
        self,
        operation: str,
        payload: Mapping[str, Any],
        *,
        idempotency_key: str,
    ) -> PublisherSubmission:
        if operation not in OPERATIONS:
            raise ValueError(f"不支持的测试操作：{operation}")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("真实动作必须带持久 Idempotency-Key")
        key = idempotency_key.strip()
        data = copy.deepcopy(dict(payload))
        digest = payload_digest({"operation": operation, "payload": data})
        existing_id = self._by_key.get(key)
        if existing_id is not None:
            existing = self._jobs[existing_id]
            if existing["operation"] != operation or existing["digest"] != digest:
                raise PublisherConflict("同一幂等键用于不同操作或载荷")
            self.calls.append({"operation": operation, "payload": data, "key": key, "replayed": True})
            return PublisherSubmission(existing_id, True)
        if self._active is not None and self._jobs[self._active]["state"] in {
            "RUNNING",
            "WAITING_LOGIN",
            "WAITING_REVIEW",
            "STOPPING",
        }:
            raise PublisherBusy("假发布器已有活动任务；未创建第二个任务")
        identifier = new_id("fakejob")
        self._jobs[identifier] = {
            "id": identifier,
            "operation": operation,
            "request": data,
            "digest": digest,
            "idempotency_key": key,
            "state": "RUNNING",
            "created_at": now(),
            "result": None,
            "error": None,
        }
        self._by_key[key] = identifier
        self._active = identifier
        self.calls.append({"operation": operation, "payload": data, "key": key, "replayed": False})
        return PublisherSubmission(identifier, False)

    def finish(self, job_id: str, *, state: str = "SUCCEEDED", result: dict[str, Any] | None = None, error: str | None = None) -> None:
        if job_id not in self._jobs:
            raise PublisherNotFound("假任务不存在")
        self._jobs[job_id].update({"state": state, "result": result, "error": error})
        if self._active == job_id:
            self._active = None

    def get_job(self, job_id: str) -> dict[str, Any]:
        if job_id not in self._jobs:
            raise PublisherNotFound("假任务不存在")
        return copy.deepcopy(self._jobs[job_id])

    def find_by_request(self, idempotency_key: str) -> dict[str, Any] | None:
        identifier = self._by_key.get(idempotency_key.strip())
        return self.get_job(identifier) if identifier else None
