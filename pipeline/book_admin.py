"""安全的书名/书目录重命名。

书名只改本地 `books.title`，随时可改；书目录改名会移动真实文件夹，因此必须
在没有任何写作、审稿、监督、发布器或锁活动时进行，并在数据库更新失败时把
目录移回原位。命令通过 `book.rename` 持久幂等。
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from .book_locks import BookLockService
from .errors import ConflictError, ValidationError
from .store import PipelineStore, canonical_json, now
from .workspaces import validate_folder_name

_ACTIVE_WRITING_STATUSES = ("queued", "running", "awaiting_gate", "awaiting_author", "awaiting_review")
_ACTIVE_GLOBAL_REVIEW_STATUSES = ("queued", "running")
_TERMINAL_PUBLISHER_STATES = ("SUCCEEDED", "FAILED", "CANCELLED", "STOPPED", "DONE")


def _replace_path_text(text: str, old: str, new: str) -> str:
    """只替换真正位于旧目录下的路径，避免误改同前缀的兄弟目录。"""

    if not isinstance(text, str) or not text:
        return text
    old_clean = old.rstrip("\\/")
    new_clean = new.rstrip("\\/")
    if not old_clean or old_clean not in text:
        return text
    pattern = re.escape(old_clean) + r"(?=$|[\\/])"
    return re.sub(pattern, lambda _match: new_clean, text)


def _replace_paths(value: Any, old: str, new: str) -> Any:
    if isinstance(value, str):
        return _replace_path_text(value, old, new)
    if isinstance(value, list):
        return [_replace_paths(item, old, new) for item in value]
    if isinstance(value, dict):
        return {key: _replace_paths(item, old, new) for key, item in value.items()}
    return value


def _replace_json_text(raw: str, old: str, new: str) -> str:
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return _replace_path_text(raw, old, new)
    replaced = _replace_paths(parsed, old, new)
    if replaced == parsed:
        return raw
    return canonical_json(replaced)


class BookAdminService:
    def __init__(self, store: PipelineStore, *, locks: BookLockService | None = None):
        self.store = store
        self.locks = locks or BookLockService(store)

    def rename(
        self,
        book_id: str,
        *,
        title: str | None = None,
        folder_name: str | None = None,
        request_id: str,
        actor: str = "author",
    ) -> dict[str, Any]:
        payload = {"book_id": book_id, "title": title, "folder_name": folder_name}
        cached = self.store.run_command(request_id, "book.rename", payload)
        if cached is not None:
            return cached
        book = self.store.get_book(book_id)
        old_title = book["title"]
        old_directory = book["directory"]
        new_title = old_title
        if title is not None:
            if not isinstance(title, str):
                raise ValidationError("title 必须是字符串")
            new_title = title.strip()
            if not new_title:
                raise ValidationError("书名不能为空")
            if len(new_title) > 80:
                raise ValidationError("书名最多 80 个字符")
        title_changed = new_title != old_title
        old_dir = Path(old_directory)
        target: Path | None = None
        folder_changed = False
        if folder_name is not None:
            if not isinstance(folder_name, str):
                raise ValidationError("folder_name 必须是字符串")
            validated = validate_folder_name(folder_name)
            target = old_dir.parent / validated
            folder_changed = target != old_dir
        if not title_changed and not folder_changed:
            result = {
                "book": book,
                "renamed": {
                    "title": False,
                    "folder": False,
                    "old_title": old_title,
                    "old_directory": old_directory,
                    "new_directory": old_directory,
                },
            }
            self.store.save_command_result(request_id, "book.rename", payload, result)
            return result
        if folder_changed:
            assert target is not None
            self._ensure_folder_rename_allowed(book, old_dir, target)
        new_directory = str(target) if folder_changed else old_directory
        moved = False
        if folder_changed:
            assert target is not None
            try:
                old_dir.rename(target)
            except OSError as exc:
                raise ConflictError(f"无法重命名书目录：{exc.strerror or exc}") from exc
            moved = True
        try:
            timestamp = now()
            with self.store.transaction(immediate=True) as db:
                db.execute(
                    "UPDATE books SET title=?, directory=?, updated_at=? WHERE id=?",
                    (new_title, new_directory, timestamp, book_id),
                )
                if folder_changed:
                    self._update_paths(db, old_directory, new_directory, timestamp)
                db.execute(
                    "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (
                        book_id,
                        "book.renamed",
                        "book",
                        book_id,
                        actor,
                        canonical_json(
                            {
                                "old_title": old_title,
                                "new_title": new_title,
                                "old_directory": old_directory,
                                "new_directory": new_directory,
                                "title_changed": title_changed,
                                "folder_changed": folder_changed,
                            }
                        ),
                        timestamp,
                    ),
                )
        except Exception:
            if moved and target is not None:
                try:
                    target.rename(old_dir)
                except OSError:
                    pass
            raise
        updated_book = self.store.get_book(book_id)
        result = {
            "book": updated_book,
            "renamed": {
                "title": title_changed,
                "folder": folder_changed,
                "old_title": old_title,
                "old_directory": old_directory,
                "new_directory": new_directory,
            },
        }
        self.store.save_command_result(request_id, "book.rename", payload, result)
        return result

    def _ensure_folder_rename_allowed(self, book: dict[str, Any], old_dir: Path, target: Path) -> None:
        if book.get("status") == "directory_missing":
            raise ConflictError("书目录缺失，不能重命名文件夹")
        if old_dir.is_symlink():
            raise ConflictError("书目录是符号链接，不能重命名")
        if not old_dir.exists() or not old_dir.is_dir():
            raise ConflictError("书目录不存在，不能重命名")
        if book.get("platform_book_id"):
            raise ConflictError("已关联平台作品，不能重命名书目录")
        with self.store.transaction() as db:
            active_run = db.execute(
                "SELECT id FROM writing_runs WHERE book_id=? AND status IN"
                " ('queued','running','awaiting_gate','awaiting_author','awaiting_review') LIMIT 1",
                (book["id"],),
            ).fetchone()
            if active_run is not None:
                raise ConflictError("本书有进行中或待处理的写作任务，不能重命名书目录")
            active_review = db.execute(
                "SELECT id FROM global_review_runs WHERE book_id=? AND status IN ('queued','running') LIMIT 1",
                (book["id"],),
            ).fetchone()
            if active_review is not None:
                raise ConflictError("本书有排队或进行中的整书审稿，不能重命名书目录")
            active_supervisor = db.execute(
                "SELECT id FROM supervisor_sessions WHERE book_id=? AND status='active' LIMIT 1",
                (book["id"],),
            ).fetchone()
            if active_supervisor is not None:
                raise ConflictError("本书有活动监督会话，不能重命名书目录")
            active_operation = db.execute(
                "SELECT id FROM publisher_operations WHERE book_id=? AND state NOT IN"
                " ('SUCCEEDED','FAILED','CANCELLED','STOPPED','DONE') LIMIT 1",
                (book["id"],),
            ).fetchone()
            if active_operation is not None:
                raise ConflictError("本书有进行中的发布器操作，不能重命名书目录")
            duplicate = db.execute(
                "SELECT id FROM books WHERE directory=? AND id<>? LIMIT 1",
                (str(target), book["id"]),
            ).fetchone()
            if duplicate is not None:
                raise ConflictError("目标目录已被其他书登记，不能重命名")
        if self.locks.get_active(book["id"]) is not None:
            raise ConflictError("本书有活动锁，不能重命名书目录")
        if target.is_symlink():
            raise ConflictError("目标文件夹是符号链接，不能重命名")
        if target.exists():
            raise ConflictError("目标文件夹已存在，不能重命名")

    def _update_paths(
        self,
        db: sqlite3.Connection,
        old_directory: str,
        new_directory: str,
        timestamp: str,
    ) -> None:
        rows = db.execute("SELECT id, file_path FROM release_profiles").fetchall()
        for row in rows:
            new_path = _replace_path_text(row["file_path"], old_directory, new_directory)
            if new_path != row["file_path"]:
                db.execute("UPDATE release_profiles SET file_path=? WHERE id=?", (new_path, row["id"]))
        operations = db.execute(
            "SELECT id, request_json, result_json, prepared_job FROM publisher_operations"
        ).fetchall()
        for operation in operations:
            updates: dict[str, str] = {}
            for column in ("request_json", "result_json"):
                raw = operation[column]
                if raw:
                    replaced = _replace_json_text(raw, old_directory, new_directory)
                    if replaced != raw:
                        updates[column] = replaced
            raw = operation["prepared_job"]
            if raw:
                replaced = _replace_json_text(raw, old_directory, new_directory)
                if replaced != raw:
                    updates["prepared_job"] = replaced
            if updates:
                assignments = ", ".join(f"{column}=?" for column in updates)
                db.execute(
                    f"UPDATE publisher_operations SET {assignments}, updated_at=? WHERE id=?",
                    (*updates.values(), timestamp, operation["id"]),
                )
