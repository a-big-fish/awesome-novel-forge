"""结构化观测：JSONL 日志、递归脱敏与性能检测点。

本模块只依赖标准库与 `pipeline.store` 的既有辅助函数，不保存正文、路径参数
或凭据。日志写入 `.pipeline-runtime/logs/pipeline.jsonl`，性能检测点写入
`performance_checkpoints` 表（迁移 015）。
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from .errors import ValidationError
from .store import TZ, PipelineStore, canonical_json, now

REDACTED = "[REDACTED]"

# 精确匹配的敏感字段名（大小写不敏感，分隔符归一化后比较）。
_SENSITIVE_EXACT = {
    "api_key",
    "apikey",
    "token",
    "secret",
    "authorization",
    "cookie",
    "password",
    "key",
}
# 复合字段名后缀：access_token、client_secret、x-api-key、set-cookie 等。
_SENSITIVE_SUFFIXES = (
    "_api_key",
    "_apikey",
    "_token",
    "_secret",
    "_authorization",
    "_cookie",
    "_password",
)
# 以 _key 结尾时，只有前缀像凭据才脱敏；避免误伤 sort_key / primary_key。
_SECRET_KEY_QUALIFIERS = {
    "api",
    "app",
    "auth",
    "client",
    "encryption",
    "master",
    "private",
    "secret",
    "session",
    "signing",
    "access",
}
# 字符串中的 sk-* 凭据（OpenAI 等），前面不能紧邻字母数字。
_SECRET_PATTERN = re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_\-]{4,}")
# 自由文本中的 Bearer 令牌（保留 Bearer 前缀，只替换令牌本体）。
_BEARER_PATTERN = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
# 自由文本中的 key=value 凭据（api_key=...、access_token=... 等）。
_ASSIGNMENT_PATTERN = re.compile(
    r"(?i)\b(api[_-]?key|apikey|access[_-]?token|accessToken|refresh[_-]?token|refreshToken"
    r"|client[_-]?secret|clientSecret|token|secret|password)"
    r"\s*=\s*([^\s&;,\"']+)"
)


def _normalize_key(key: Any) -> str:
    text = str(key)
    # camelCase / PascalCase 先拆成 snake_case，再统一小写与分隔符。
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", text)
    text = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", text)
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def _is_sensitive_key(key: Any) -> bool:
    normalized = _normalize_key(key)
    if not normalized:
        return False
    if normalized in _SENSITIVE_EXACT:
        return True
    if normalized.endswith(_SENSITIVE_SUFFIXES):
        return True
    if normalized.endswith("_key"):
        parts = normalized.split("_")
        if any(part in _SECRET_KEY_QUALIFIERS for part in parts[:-1]):
            return True
    return False


def redact(value: Any) -> Any:
    """递归返回脱敏后的安全副本，不修改入参。

    - 敏感字段名（api_key/apikey/token/secret/authorization/cookie/password/key
      及 access_token、client_secret、x-api-key、accessToken 等复合名）的值替换为 `[REDACTED]`。
    - 普通包含 key 的字段（monkey、keyboard、sort_key）不误伤。
    - 任意字符串中的 `sk-*`、Bearer 令牌与 `api_key=...` 等赋值片段替换为 `[REDACTED]`。
    """

    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, dict):
        result: dict[Any, Any] = {}
        for key, item in value.items():
            if _is_sensitive_key(key):
                result[key] = REDACTED
            else:
                result[key] = redact(item)
        return result
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact(item) for item in value)
    if isinstance(value, (set, frozenset)):
        return type(value)(redact(item) for item in value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    # 其他对象转成字符串后再脱敏，避免 repr 泄漏凭据。
    return redact(str(value))


def _redact_text(value: str) -> str:
    value = _SECRET_PATTERN.sub(REDACTED, value)
    value = _BEARER_PATTERN.sub("Bearer " + REDACTED, value)
    return _ASSIGNMENT_PATTERN.sub(lambda match: f"{match.group(1)}={REDACTED}", value)


class StructuredLogger:
    """线程安全的 JSONL 结构化日志，按大小轮转。"""

    def __init__(self, path: Path, *, max_bytes: int = 5_000_000, backups: int = 3):
        self.path = Path(path)
        self.max_bytes = max(1, int(max_bytes))
        self.backups = max(0, int(backups))
        self._lock = threading.RLock()

    def log(self, level: str, event: str, **fields: Any) -> dict[str, Any]:
        """追加一行 JSON；核心字段 ts/level/event 不可被 fields 覆盖。"""

        record: dict[str, Any] = {
            "ts": now(),
            "level": str(level).upper(),
            "event": str(event),
        }
        for key, value in redact(fields).items():
            if key not in record:
                record[key] = value
        line = json.dumps(record, ensure_ascii=False, default=str, separators=(",", ":"))
        data = (line + "\n").encode("utf-8")
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._rotate_if_needed(len(data))
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        return record

    def _rotate_if_needed(self, incoming: int) -> None:
        try:
            size = self.path.stat().st_size
        except OSError:
            return
        if size == 0 or size + incoming <= self.max_bytes:
            return
        if self.backups <= 0:
            try:
                self.path.unlink()
            except OSError:
                pass
            return
        for index in range(self.backups, 0, -1):
            source = self.path if index == 1 else self.path.with_name(f"{self.path.name}.{index - 1}")
            target = self.path.with_name(f"{self.path.name}.{index}")
            if source.exists():
                os.replace(source, target)

    def tail(
        self,
        limit: int = 200,
        level: str | None = None,
        event: str | None = None,
        after_id: int = 0,
    ) -> dict[str, Any]:
        """只读返回最近匹配行；id 为当前文件中的物理行号（1 起）。

        损坏行（非 JSON 或非对象）直接跳过，不抛异常。`truncated` 表示匹配行
        多于 `limit`，此时返回最新的 `limit` 条。
        """

        limit = max(1, int(limit))
        after_id = int(after_id or 0)
        level_filter = str(level).upper() if level else None
        matches: list[dict[str, Any]] = []
        with self._lock:
            try:
                handle = open(self.path, "r", encoding="utf-8", errors="replace")
            except OSError:
                return {"items": [], "truncated": False}
            with handle:
                for line_number, raw in enumerate(handle, start=1):
                    if line_number <= after_id:
                        continue
                    raw = raw.strip()
                    if not raw:
                        continue
                    try:
                        record = json.loads(raw)
                    except (ValueError, TypeError):
                        continue
                    if not isinstance(record, dict):
                        continue
                    if level_filter is not None and str(record.get("level", "")).upper() != level_filter:
                        continue
                    if event is not None and record.get("event") != event:
                        continue
                    item = dict(record)
                    item["id"] = line_number
                    matches.append(item)
        truncated = len(matches) > limit
        items = matches[-limit:] if truncated else matches
        return {"items": items, "truncated": truncated}


class PerformanceRecorder:
    """把性能检测点写入 `performance_checkpoints`，并做只读聚合。"""

    def __init__(
        self,
        store: PipelineStore,
        *,
        max_rows: int = 5000,
        max_age_days: int = 30,
    ):
        if type(max_rows) is not int or max_rows <= 0:
            raise ValidationError("max_rows 必须是正整数")
        if type(max_age_days) is not int or max_age_days <= 0:
            raise ValidationError("max_age_days 必须是正整数")
        self.store = store
        self.max_rows = max_rows
        self.max_age_days = max_age_days

    def _prune(self, db, timestamp: str) -> None:
        """保留最近 max_rows 行，并删除超过 max_age_days 的旧检测点。"""

        try:
            current = datetime.fromisoformat(timestamp)
        except (TypeError, ValueError):
            current = datetime.now(TZ)
        if current.tzinfo is None:
            current = current.replace(tzinfo=TZ)
        cutoff = (current - timedelta(days=self.max_age_days)).isoformat(timespec="seconds")
        db.execute("DELETE FROM performance_checkpoints WHERE created_at < ?", (cutoff,))
        db.execute(
            "DELETE FROM performance_checkpoints WHERE id NOT IN ("
            "SELECT id FROM performance_checkpoints ORDER BY id DESC LIMIT ?)",
            (self.max_rows,),
        )

    def record(
        self,
        name: str,
        duration_ms: float,
        *,
        book_id: str | None = None,
        run_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not name:
            raise ValidationError("性能检测点 name 不能为空")
        try:
            duration = float(duration_ms)
        except (TypeError, ValueError) as exc:
            raise ValidationError("duration_ms 须为数字") from exc
        if duration < 0:
            duration = 0.0
        payload = redact(metadata or {})
        if not isinstance(payload, dict):
            payload = {"value": payload}
        timestamp = now()
        with self.store.transaction(immediate=True) as db:
            cursor = db.execute(
                "INSERT INTO performance_checkpoints(name,duration_ms,book_id,run_id,metadata_json,created_at)"
                " VALUES(?,?,?,?,?,?)",
                (name, duration, book_id, run_id, canonical_json(payload), timestamp),
            )
            identifier = int(cursor.lastrowid)
            self._prune(db, timestamp)
        return {
            "id": identifier,
            "name": name,
            "duration_ms": duration,
            "book_id": book_id,
            "run_id": run_id,
            "metadata": payload,
            "created_at": timestamp,
        }

    @contextmanager
    def timer(
        self,
        name: str,
        *,
        book_id: str | None = None,
        run_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """计时上下文；yield 的可变 dict 供调用方补充 metadata。"""

        details: dict[str, Any] = dict(metadata or {})
        started = time.perf_counter()
        try:
            yield details
        except BaseException as exc:
            details.setdefault("error", type(exc).__name__)
            raise
        finally:
            duration_ms = (time.perf_counter() - started) * 1000.0
            self.record(name, duration_ms, book_id=book_id, run_id=run_id, metadata=details)

    def recent(self, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, int(limit))
        with self.store.transaction() as db:
            rows = [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM performance_checkpoints ORDER BY id DESC LIMIT ?", (limit,)
                )
            ]
        output: list[dict[str, Any]] = []
        for row in rows:
            raw = row.pop("metadata_json", "{}")
            try:
                metadata = json.loads(raw) if raw else {}
            except (ValueError, TypeError):
                metadata = {}
            if not isinstance(metadata, dict):
                metadata = {"value": metadata}
            row["metadata"] = metadata
            output.append(row)
        return output

    def summary(self, limit: int = 500) -> list[dict[str, Any]]:
        rows = self.recent(limit)
        grouped: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            grouped.setdefault(row["name"], []).append(row)
        output: list[dict[str, Any]] = []
        for name, items in grouped.items():
            durations = sorted(float(item["duration_ms"]) for item in items)
            count = len(durations)
            p95 = durations[min(count - 1, int(count * 0.95))]
            output.append(
                {
                    "name": name,
                    "count": count,
                    "avg_ms": round(sum(durations) / count, 1),
                    "p95_ms": round(p95, 1),
                    "max_ms": round(durations[-1], 1),
                    "last_at": max(item["created_at"] for item in items),
                }
            )
        return sorted(output, key=lambda item: item["name"])


def default_logger(root: Path) -> StructuredLogger:
    return StructuredLogger(Path(root) / ".pipeline-runtime" / "logs" / "pipeline.jsonl")
