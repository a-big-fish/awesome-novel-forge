"""书级租约锁：同书单活动锁、过期可回收、释放须匹配 owner。

锁只保证互斥，不执行写作/审稿，也不授权平台动作。时间统一使用带时区的
ISO 字符串；默认时钟是 `pipeline.store.now`，测试可注入 `clock` 以确定性
地推进租约。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any, Callable

from .errors import AuthorizationError, ConflictError, NotFoundError, ValidationError
from .store import PipelineStore, canonical_json, new_id, now as store_now

LOCK_KINDS = ("write", "global_review", "supervisor")
LEASE_EXPIRED = "lease_expired"


class BookLockService:
    """书级互斥锁服务；所有写操作在 BEGIN IMMEDIATE 事务内完成。"""

    def __init__(
        self,
        store: PipelineStore,
        *,
        default_ttl_seconds: int = 120,
        clock: Callable[[], str] | None = None,
    ):
        if type(default_ttl_seconds) is not int or default_ttl_seconds <= 0:
            raise ValidationError("default_ttl_seconds 必须是正整数")
        self.store = store
        self.default_ttl_seconds = default_ttl_seconds
        # 默认使用 store 模块的 now()；若调用方给 store 注入了 now 方法则优先使用。
        injected = getattr(store, "now", None)
        self._clock = clock or (injected if callable(injected) else store_now)

    # ---- 时间与校验 ----

    def _now_text(self) -> str:
        value = self._clock()
        if not isinstance(value, str) or not value:
            raise ValidationError("锁时钟必须返回 ISO 时间字符串")
        return value

    @staticmethod
    def _parse(value: str, label: str) -> datetime:
        try:
            parsed = datetime.fromisoformat(value)
        except (TypeError, ValueError) as exc:
            raise ValidationError(f"{label} 不是有效 ISO 时间") from exc
        if parsed.tzinfo is None:
            raise ValidationError(f"{label} 必须带时区")
        return parsed

    def _resolve_ttl(self, ttl_seconds: int | None) -> int:
        ttl = self.default_ttl_seconds if ttl_seconds is None else ttl_seconds
        if type(ttl) is not int or ttl <= 0:
            raise ValidationError("ttl_seconds 必须是正整数")
        return ttl

    @staticmethod
    def _expires_at(current: datetime, ttl_seconds: int) -> str:
        return (current + timedelta(seconds=ttl_seconds)).isoformat()

    def _is_expired(self, expires_at: str, current: datetime) -> bool:
        return current >= self._parse(expires_at, "expires_at")

    @staticmethod
    def _owner(owner_id: str, *, required: bool) -> str | None:
        if owner_id is None:
            if required:
                raise ValidationError("锁 owner_id 不能为空")
            return None
        if not isinstance(owner_id, str) or not owner_id.strip():
            raise ValidationError("锁 owner_id 不能为空")
        return owner_id.strip()

    @staticmethod
    def _insert_event(
        db: sqlite3.Connection,
        *,
        book_id: str,
        kind: str,
        lock_id: str,
        actor: str,
        payload: dict[str, Any],
        timestamp: str,
    ) -> None:
        db.execute(
            "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (book_id, kind, "book_lock", lock_id, actor, canonical_json(payload), timestamp),
        )

    # ---- 查询 ----

    def get(self, lock_id: str) -> dict[str, Any]:
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM book_locks WHERE id=?", (lock_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"书锁不存在：{lock_id}")
        return dict(row)

    def get_active(self, book_id: str) -> dict[str, Any] | None:
        """返回当前活动锁；先回收该书的过期锁。"""

        self.recover_expired(book_id)
        with self.store.transaction() as db:
            row = db.execute(
                "SELECT * FROM book_locks WHERE book_id=? AND released_at IS NULL",
                (book_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    def list_for_book(self, book_id: str, limit: int = 50) -> list[dict[str, Any]]:
        if type(limit) is not int or not (1 <= limit <= 1000):
            raise ValidationError("锁列表 limit 须在 1–1000")
        with self.store.transaction() as db:
            rows = db.execute(
                "SELECT * FROM book_locks WHERE book_id=?"
                " ORDER BY acquired_at DESC,rowid DESC LIMIT ?",
                (book_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def is_available(self, book_id: str) -> bool:
        return self.get_active(book_id) is None

    # ---- 获取/续期/释放 ----

    def acquire(
        self,
        book_id: str,
        owner_id: str,
        kind: str,
        *,
        ttl_seconds: int | None = None,
    ) -> dict[str, Any]:
        if kind not in LOCK_KINDS:
            raise ValidationError("锁 kind 须为 write/global_review/supervisor")
        owner = self._owner(owner_id, required=True)
        ttl = self._resolve_ttl(ttl_seconds)
        self.store.get_book(book_id)
        current_text = self._now_text()
        current = self._parse(current_text, "当前时间")
        expires_at = self._expires_at(current, ttl)
        identifier = new_id("lock")
        try:
            with self.store.transaction(immediate=True) as db:
                active = db.execute(
                    "SELECT * FROM book_locks WHERE book_id=? AND released_at IS NULL",
                    (book_id,),
                ).fetchone()
                if active is not None:
                    if not self._is_expired(active["expires_at"], current):
                        raise ConflictError(
                            f"书 {book_id} 已有活动锁：kind={active['kind']} owner={active['owner_id']}"
                        )
                    # 过期锁在同一事务内回收，随后插入新锁；部分唯一索引保证单活动锁。
                    db.execute(
                        "UPDATE book_locks SET released_at=?,release_reason=?"
                        " WHERE id=? AND released_at IS NULL",
                        (current_text, LEASE_EXPIRED, active["id"]),
                    )
                    self._insert_event(
                        db,
                        book_id=book_id,
                        kind="book_lock.expired",
                        lock_id=active["id"],
                        actor="system",
                        payload={
                            "lock_id": active["id"],
                            "owner_id": active["owner_id"],
                            "kind": active["kind"],
                            "reason": LEASE_EXPIRED,
                        },
                        timestamp=current_text,
                    )
                db.execute(
                    "INSERT INTO book_locks(id,book_id,owner_id,kind,acquired_at,heartbeat_at,expires_at)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (identifier, book_id, owner, kind, current_text, current_text, expires_at),
                )
                self._insert_event(
                    db,
                    book_id=book_id,
                    kind="book_lock.acquired",
                    lock_id=identifier,
                    actor=owner,
                    payload={
                        "lock_id": identifier,
                        "owner_id": owner,
                        "kind": kind,
                        "expires_at": expires_at,
                    },
                    timestamp=current_text,
                )
        except sqlite3.IntegrityError as exc:
            raise ConflictError(f"书 {book_id} 锁写入冲突") from exc
        return self.get(identifier)

    def heartbeat(
        self,
        lock_id: str,
        owner_id: str,
        *,
        ttl_seconds: int | None = None,
    ) -> dict[str, Any]:
        owner = self._owner(owner_id, required=True)
        ttl = self._resolve_ttl(ttl_seconds)
        current_text = self._now_text()
        current = self._parse(current_text, "当前时间")
        expires_at = self._expires_at(current, ttl)
        with self.store.transaction(immediate=True) as db:
            row = db.execute("SELECT * FROM book_locks WHERE id=?", (lock_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"书锁不存在：{lock_id}")
            if row["owner_id"] != owner:
                raise AuthorizationError("只有锁的 owner 可以续期")
            if row["released_at"] is not None:
                raise ConflictError("书锁已释放，不能续期")
            if self._is_expired(row["expires_at"], current):
                raise ConflictError("书锁已过期，不能续期")
            db.execute(
                "UPDATE book_locks SET heartbeat_at=?,expires_at=?"
                " WHERE id=? AND released_at IS NULL",
                (current_text, expires_at, lock_id),
            )
        return self.get(lock_id)

    def release(
        self,
        lock_id: str,
        *,
        owner_id: str | None = None,
        reason: str = "released",
    ) -> dict[str, Any]:
        owner = self._owner(owner_id, required=False)
        current_text = self._now_text()
        with self.store.transaction(immediate=True) as db:
            row = db.execute("SELECT * FROM book_locks WHERE id=?", (lock_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"书锁不存在：{lock_id}")
            if owner is not None and row["owner_id"] != owner:
                raise AuthorizationError("只有锁的 owner 可以释放")
            if row["released_at"] is not None:
                return dict(row)
            db.execute(
                "UPDATE book_locks SET released_at=?,release_reason=?"
                " WHERE id=? AND released_at IS NULL",
                (current_text, reason, lock_id),
            )
            self._insert_event(
                db,
                book_id=row["book_id"],
                kind="book_lock.released",
                lock_id=lock_id,
                actor=owner or "system",
                payload={
                    "lock_id": lock_id,
                    "owner_id": row["owner_id"],
                    "kind": row["kind"],
                    "reason": reason,
                },
                timestamp=current_text,
            )
        return self.get(lock_id)

    def release_owner(self, owner_id: str, *, reason: str = "released") -> int:
        owner = self._owner(owner_id, required=True)
        current_text = self._now_text()
        with self.store.transaction(immediate=True) as db:
            rows = db.execute(
                "SELECT * FROM book_locks WHERE owner_id=? AND released_at IS NULL",
                (owner,),
            ).fetchall()
            for row in rows:
                db.execute(
                    "UPDATE book_locks SET released_at=?,release_reason=?"
                    " WHERE id=? AND released_at IS NULL",
                    (current_text, reason, row["id"]),
                )
                self._insert_event(
                    db,
                    book_id=row["book_id"],
                    kind="book_lock.released",
                    lock_id=row["id"],
                    actor=owner,
                    payload={
                        "lock_id": row["id"],
                        "owner_id": row["owner_id"],
                        "kind": row["kind"],
                        "reason": reason,
                    },
                    timestamp=current_text,
                )
            return len(rows)

    def recover_expired(self, book_id: str | None = None) -> int:
        current_text = self._now_text()
        current = self._parse(current_text, "当前时间")
        with self.store.transaction(immediate=True) as db:
            if book_id is None:
                rows = db.execute(
                    "SELECT * FROM book_locks WHERE released_at IS NULL"
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM book_locks WHERE book_id=? AND released_at IS NULL",
                    (book_id,),
                ).fetchall()
            recovered = 0
            for row in rows:
                if not self._is_expired(row["expires_at"], current):
                    continue
                db.execute(
                    "UPDATE book_locks SET released_at=?,release_reason=?"
                    " WHERE id=? AND released_at IS NULL",
                    (current_text, LEASE_EXPIRED, row["id"]),
                )
                self._insert_event(
                    db,
                    book_id=row["book_id"],
                    kind="book_lock.expired",
                    lock_id=row["id"],
                    actor="system",
                    payload={
                        "lock_id": row["id"],
                        "owner_id": row["owner_id"],
                        "kind": row["kind"],
                        "reason": LEASE_EXPIRED,
                    },
                    timestamp=current_text,
                )
                recovered += 1
            return recovered
