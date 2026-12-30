"""应用级设置：持久化在 `app_settings` 表，供新流水线读取。

当前只有发布器开关 `publisher_enabled`（默认关闭）。设置写入与事件记录在
同一个 `BEGIN IMMEDIATE` 事务里完成，避免出现“值已改但事件缺失”的半状态。
"""

from __future__ import annotations

import json
from typing import Any

from .errors import ValidationError
from .store import PipelineStore, canonical_json, now

PUBLISHER_ENABLED_KEY = "publisher_enabled"
PUBLISHER_ENABLED_EVENT = "settings.publisher_enabled"


class AppSettingsService:
    """读写 `app_settings`；不依赖 UI/HTTP 框架。"""

    def __init__(self, store: PipelineStore):
        self.store = store

    def get(self, key: str, default: Any = None) -> Any:
        key = self._key(key)
        with self.store.transaction() as db:
            row = db.execute("SELECT value_json FROM app_settings WHERE key=?", (key,)).fetchone()
        if row is None:
            return default
        try:
            return _decode(row["value_json"])
        except (TypeError, ValueError):
            return default

    def set(self, key: str, value: Any) -> Any:
        key = self._key(key)
        encoded = _encode(value)
        timestamp = now()
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "INSERT INTO app_settings(key,value_json,updated_at) VALUES(?,?,?)"
                " ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json,"
                " updated_at=excluded.updated_at",
                (key, encoded, timestamp),
            )
        return value

    def publisher_enabled(self) -> bool:
        value = self.get(PUBLISHER_ENABLED_KEY, False)
        return value if isinstance(value, bool) else False

    def set_publisher_enabled(self, enabled: bool) -> dict[str, Any]:
        if type(enabled) is not bool:
            raise ValidationError("publisher_enabled 必须是布尔值")
        timestamp = now()
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "INSERT INTO app_settings(key,value_json,updated_at) VALUES(?,?,?)"
                " ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json,"
                " updated_at=excluded.updated_at",
                (PUBLISHER_ENABLED_KEY, canonical_json(enabled), timestamp),
            )
            db.execute(
                "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (
                    None,
                    PUBLISHER_ENABLED_EVENT,
                    "settings",
                    PUBLISHER_ENABLED_KEY,
                    "author",
                    canonical_json({"publisher_enabled": enabled}),
                    timestamp,
                ),
            )
        return {"publisher_enabled": enabled, "updated_at": timestamp}

    @staticmethod
    def _key(key: Any) -> str:
        if not isinstance(key, str) or not key.strip():
            raise ValidationError("设置 key 不能为空")
        return key.strip()


def _encode(value: Any) -> str:
    try:
        return canonical_json(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError("设置值必须是可序列化的 JSON") from exc


def _decode(raw: str) -> Any:
    return json.loads(raw)
