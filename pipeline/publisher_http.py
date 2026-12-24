"""现有 auto-publish 本机 HTTP 服务的薄客户端（不读写其数据库/Cookie）。"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Mapping

from .publisher import (
    PublisherCapabilities, PublisherConflict, PublisherNotFound, PublisherSubmission, PublisherUnavailable,
)

OPERATION_PATHS = {
    "plan": "/api/plan",
    "book_setup_prepare": "/api/book-setup/prepare",
    "book_create": "/api/book-setup/create",
    "book_create_check": "/api/book-setup/check-created",
    "volume_create": "/api/volumes/create",
    "platform_chapters": "/api/platform/chapters",
    "execute_batch": "/api/execute/batch",
    "batch_refresh": "/api/batch/status",
    "stop_job": "/api/jobs/{job_id}/stop",
}


class HttpPublisherGateway:
    def __init__(self, base_url: str = "http://127.0.0.1:8770", *, timeout: float = 10.0):
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("发布器客户端只允许连接本机 HTTP 服务")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._session: str | None = None

    def _request(self, method: str, path: str, body: Mapping[str, Any] | None = None, *, key: str | None = None) -> Any:
        headers: dict[str, str] = {}
        data = None
        if body is not None:
            data = json.dumps(dict(body), ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if key is not None:
            headers["Idempotency-Key"] = key
        if method != "GET":
            if not self._session:
                self._bootstrap()
            headers["X-Fanqie-Session"] = self._session or ""
        request = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8")
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read().decode("utf-8"))
            except Exception:
                detail = {"detail": f"HTTP {exc.code}"}
            code = detail.get("code", "")
            message = detail.get("detail") or detail.get("error") or f"发布器请求失败 HTTP {exc.code}"
            if code == "E_IDEMPOTENCY_CONFLICT":
                raise PublisherConflict(str(message)) from exc
            if exc.code == 404:
                raise PublisherNotFound(str(message)) from exc
            raise PublisherUnavailable(f"{code + ': ' if code else ''}{message}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise PublisherUnavailable(f"发布器不可达：{exc}") from exc

    def _bootstrap(self) -> dict[str, Any]:
        value = self._request("GET", "/api/bootstrap")
        self._session = value.get("session")
        return value

    def capabilities(self) -> PublisherCapabilities:
        try:
            boot = self._bootstrap()
        except PublisherUnavailable:
            raise
        caps = boot.get("capabilities") or {}
        return PublisherCapabilities(
            name="fanqie-auto-publish", version=str(boot.get("version", "unknown")),
            modes=("serial", "complete"), platform_auto_cover=bool(caps.get("platform_auto_cover", False)),
            persistent_idempotency=bool(caps.get("persistent_idempotency", False)),
            note="能力来自正在运行发布器的 bootstrap；旧进程可能未加载新幂等代码，需按其返回值为准",
        )

    def read_book_setup_options(self, audience: str) -> dict[str, Any]:
        if audience not in {"男频", "女频"}:
            raise ValueError("audience 只允许男频/女频")
        value = self._request("GET", "/api/book-setup/options?audience=" + urllib.parse.quote(audience))
        return value or {}

    def connection(self) -> dict[str, Any]:
        """只读连接缓存；不启动浏览器、不触发登录。"""
        return self._request("GET", "/api/connection")

    def submit(self, operation: str, payload: Mapping[str, Any], *, idempotency_key: str) -> PublisherSubmission:
        if operation not in OPERATION_PATHS:
            raise ValueError(f"不支持的发布器操作：{operation}")
        if not idempotency_key.strip():
            raise ValueError("发布器写操作必须带 Idempotency-Key")
        path = OPERATION_PATHS[operation]
        if "{job_id}" in path:
            path = path.format(job_id=urllib.parse.quote(str(payload.get("job_id", ""))))
        value = self._request("POST", path, payload, key=idempotency_key)
        job_id = value.get("job_id") if isinstance(value, dict) else None
        if not job_id: raise PublisherUnavailable("发布器响应缺少 job_id")
        return PublisherSubmission(str(job_id), False)

    def get_job(self, job_id: str) -> dict[str, Any]:
        return self._request("GET", "/api/jobs/" + urllib.parse.quote(job_id))

    def find_by_request(self, idempotency_key: str) -> dict[str, Any] | None:
        try:
            return self._request("GET", "/api/jobs/by-request?client_request_id=" + urllib.parse.quote(idempotency_key))
        except PublisherNotFound:
            return None
