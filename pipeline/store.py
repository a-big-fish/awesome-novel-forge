"""生产级本地 SQLite 存储：迁移、事件、命令幂等、版本和发布器无关的最小对象。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from .errors import ConflictError, NotFoundError, ValidationError

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "db" / "pipeline.db"
MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
TZ = timezone(timedelta(hours=8), "Asia/Shanghai")


def now() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex}"


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def payload_digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


class PipelineStore:
    """不依赖 UI/HTTP 框架的存储核心；同一时刻每连接一个事务。

    生产库默认 `db/pipeline.db`，与 M0 可重置演示库 `db/ui-demo.db` 分离。
    """

    def __init__(self, path: Path | str | None = None, *, initialize: bool = True):
        self.path = Path(path).resolve() if path else DEFAULT_DB
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if initialize:
            self.initialize()

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=10000")
        return connection

    @contextmanager
    def transaction(self, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            if immediate:
                connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def schema_version(self) -> int:
        with self.transaction() as db:
            return int(db.execute("PRAGMA user_version").fetchone()[0])

    def initialize(self) -> None:
        migrations = sorted(MIGRATIONS_DIR.glob("*.sql"))
        db = self.connect()
        try:
            current = int(db.execute("PRAGMA user_version").fetchone()[0])
            for index, migration in enumerate(migrations, start=1):
                if index <= current:
                    continue
                db.executescript(migration.read_text(encoding="utf-8"))
                db.execute(f"PRAGMA user_version={index}")
                db.commit()
        finally:
            db.close()

    def add_event(
        self,
        kind: str,
        payload: dict[str, Any] | None = None,
        *,
        book_id: str | None = None,
        aggregate_type: str | None = None,
        aggregate_id: str | None = None,
        actor: str | None = None,
    ) -> int:
        if not kind:
            raise ValidationError("事件 kind 不能为空")
        with self.transaction() as db:
            cursor = db.execute(
                "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (
                    book_id,
                    kind,
                    aggregate_type,
                    aggregate_id,
                    actor,
                    canonical_json(payload or {}),
                    now(),
                ),
            )
            return int(cursor.lastrowid)

    def list_events(self, *, book_id: str | None = None, after_id: int = 0, limit: int = 200) -> list[dict[str, Any]]:
        if not (1 <= limit <= 1000):
            raise ValidationError("事件分页 limit 须在 1–1000")
        sql = "SELECT * FROM events WHERE id>?"
        args: list[Any] = [after_id]
        if book_id is not None:
            sql += " AND book_id=?"
            args.append(book_id)
        sql += " ORDER BY id LIMIT ?"
        args.append(limit)
        with self.transaction() as db:
            rows = [dict(row) for row in db.execute(sql, args)]
        for row in rows:
            row["payload"] = json.loads(row.pop("payload_json"))
        return rows

    def create_book(
        self,
        *,
        title: str,
        directory: Path | str,
        platform_target: str = "fanqie-long",
        platform_mode: str = "complete",
        publish_enabled: bool = True,
        book_id: str | None = None,
    ) -> dict[str, Any]:
        title = (title or "").strip()
        if not title:
            raise ValidationError("书名不能为空")
        if platform_mode not in {"complete", "serial"}:
            raise ValidationError("platform_mode 无效")
        directory_path = Path(directory)
        if not directory_path.is_absolute():
            raise ValidationError("书目录必须是绝对路径")
        identifier = book_id or new_id("book")
        timestamp = now()
        try:
            with self.transaction(immediate=True) as db:
                db.execute(
                    "INSERT INTO books(id,title,directory,platform_target,platform_mode,status,created_at,updated_at,publish_enabled)"
                    " VALUES(?,?,?,?,?,?,?,?,?)",
                    (identifier, title, str(directory_path.resolve()), platform_target, platform_mode, "open", timestamp, timestamp, 1 if publish_enabled else 0),
                )
                db.execute(
                    "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (identifier, "book.created", "book", identifier, "local", canonical_json({"title": title, "publish_enabled": publish_enabled}), timestamp),
                )
        except sqlite3.IntegrityError as exc:
            raise ConflictError("书目录或 ID 已登记") from exc
        return self.get_book(identifier)

    def get_book(self, book_id: str) -> dict[str, Any]:
        with self.transaction() as db:
            row = db.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"书不存在：{book_id}")
        return dict(row)

    def list_books(self) -> list[dict[str, Any]]:
        with self.transaction() as db:
            return [dict(row) for row in db.execute("SELECT * FROM books ORDER BY created_at,id")]

    def run_command(self, request_id: str, command_type: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        """查本地命令幂等记录；同键异载荷拒绝。返回已保存结果或 None。"""

        if not request_id or not command_type:
            raise ValidationError("request_id 与 command_type 不能为空")
        digest = payload_digest(payload)
        with self.transaction() as db:
            row = db.execute("SELECT * FROM commands WHERE request_id=?", (request_id,)).fetchone()
        if row is None:
            return None
        if row["command_type"] != command_type or row["payload_digest"] != digest:
            raise ConflictError("同一 request_id 的载荷或命令类型不同")
        return json.loads(row["result_json"])

    def save_command_result(
        self,
        request_id: str,
        command_type: str,
        payload: dict[str, Any],
        result: dict[str, Any],
    ) -> None:
        digest = payload_digest(payload)
        try:
            with self.transaction(immediate=True) as db:
                row = db.execute("SELECT * FROM commands WHERE request_id=?", (request_id,)).fetchone()
                if row is not None:
                    if row["command_type"] != command_type or row["payload_digest"] != digest:
                        raise ConflictError("同一 request_id 的载荷或命令类型不同")
                    return
                db.execute(
                    "INSERT INTO commands(request_id,command_type,payload_digest,result_json,created_at)"
                    " VALUES(?,?,?,?,?)",
                    (request_id, command_type, digest, canonical_json(result), now()),
                )
        except sqlite3.IntegrityError:
            existing = self.run_command(request_id, command_type, payload)
            if existing is None:
                raise

    def create_artifact_version(
        self,
        book_id: str,
        kind: str,
        manifest: dict[str, Any],
        *,
        version_digest: str | None = None,
        artifact_id: str | None = None,
    ) -> dict[str, Any]:
        if not kind or not isinstance(manifest, dict):
            raise ValidationError("artifact kind/manifest 无效")
        self.get_book(book_id)
        digest = version_digest or payload_digest(manifest)
        identifier = artifact_id or new_id("artifact")
        manifest_json = canonical_json(manifest)
        with self.transaction(immediate=True) as db:
            existing = db.execute(
                "SELECT * FROM artifact_versions WHERE book_id=? AND kind=? AND version_digest=?",
                (book_id, kind, digest),
            ).fetchone()
            if existing is not None:
                if existing["manifest_json"] != manifest_json:
                    raise ConflictError("同一版本摘要对应不同 manifest")
                return self._artifact_dict(existing)
            db.execute(
                "INSERT INTO artifact_versions(id,book_id,kind,version_digest,manifest_json,created_at)"
                " VALUES(?,?,?,?,?,?)",
                (identifier, book_id, kind, digest, manifest_json, now()),
            )
        return self.get_artifact_version(identifier)

    @staticmethod
    def _artifact_dict(row: sqlite3.Row) -> dict[str, Any]:
        value = dict(row)
        value["manifest"] = json.loads(value.pop("manifest_json"))
        return value

    def get_artifact_version(self, artifact_id: str) -> dict[str, Any]:
        with self.transaction() as db:
            row = db.execute("SELECT * FROM artifact_versions WHERE id=?", (artifact_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"稿件版本不存在：{artifact_id}")
        return self._artifact_dict(row)

    def record_gate_result(
        self,
        artifact_version_id: str,
        *,
        gate_version: str,
        verdict: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        if verdict not in {"pass", "block"}:
            raise ValidationError("Gate verdict 须为 pass/block")
        self.get_artifact_version(artifact_version_id)
        identifier = new_id("gate")
        timestamp = now()
        with self.transaction(immediate=True) as db:
            db.execute(
                "INSERT INTO gate_results(id,artifact_version_id,gate_version,verdict,payload_json,created_at)"
                " VALUES(?,?,?,?,?,?)",
                (identifier, artifact_version_id, gate_version, verdict, canonical_json(payload), timestamp),
            )
        return {
            "id": identifier,
            "artifact_version_id": artifact_version_id,
            "gate_version": gate_version,
            "verdict": verdict,
            "payload": payload,
            "created_at": timestamp,
        }
