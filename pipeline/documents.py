"""版本化设定/大纲文档：不可变版本、diff、恢复、影响提示与整书摘要。

只允许书目录下 `设定/**/*.md` 与 `大纲/**/*.md`；`正文` 只读扫描，不在此编辑。
版本行只增不改；首次读取/保存把现有文件登记为 `initial`，写作运行结束用
`capture_changes` 登记 `run` 版本。所有写操作在 BEGIN IMMEDIATE 事务内完成。
"""

from __future__ import annotations

import difflib
import hashlib
import os
import re
import sqlite3
import stat
from itertools import zip_longest
from pathlib import Path
from typing import Any, Iterable

from .book_locks import BookLockService
from .errors import ConflictError, NotFoundError, ValidationError
from .store import PipelineStore, canonical_json, new_id, now

ALLOWED_ROOTS = ("设定", "大纲")
SCAN_ROOTS = ("设定", "大纲", "正文")
SAVE_SOURCES = ("manual", "run")
MAX_BYTES = 1_000_000

_NAME_LABEL = re.compile(r"(?:姓名|名字|别名|曾用名|昵称|称号|外号|角色名)\s*[:：]\s*(.+)")
_HEADING = re.compile(r"^#{1,6}\s*(.+?)\s*$")
_CHAPTER = re.compile(r"第\s*0*(\d+)\s*章")
_FILENAME_CHAPTER = re.compile(r"细纲[_\-\s]*第?\s*0*(\d+)\s*章?")
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _is_link(path: Path) -> bool:
    """符号链接、NTFS junction 或其他重解析点都视为链接，避免目录逃逸。"""

    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if getattr(info, "st_file_attributes", 0) & _REPARSE_POINT:
        return True
    try:
        os.readlink(path)
    except (OSError, ValueError):
        return False
    return True


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _normalize_text(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _diff_rows(before: str, after: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    old, new = before.splitlines(), after.splitlines()
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new).get_opcodes():
        if tag == "equal":
            rows.extend({"left": line, "right": line, "kind": "same"} for line in old[i1:i2])
        elif tag == "replace":
            for left, right in zip_longest(old[i1:i2], new[j1:j2]):
                kind = "changed" if left is not None and right is not None else ("removed" if right is None else "added")
                rows.append({"left": left, "right": right, "kind": kind})
        elif tag == "delete":
            rows.extend({"left": line, "right": None, "kind": "removed"} for line in old[i1:i2])
        elif tag == "insert":
            rows.extend({"left": None, "right": line, "kind": "added"} for line in new[j1:j2])
    return rows


def _tokens(value: str) -> list[str]:
    cleaned = [token.strip("。.（）()[]【】") for token in re.split(r"[、,，/;；\s]+", value)]
    return [token for token in cleaned if token]


def _extract_names(text: str) -> set[str]:
    names: set[str] = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        match = _NAME_LABEL.search(stripped)
        if match:
            names.update(token for token in _tokens(match.group(1)) if 1 <= len(token) <= 20)
        heading = _HEADING.match(stripped)
        if heading:
            value = re.sub(r"^(人物卡|角色卡|人物|角色)\s*[:：]?\s*", "", heading.group(1))
            names.update(token for token in _tokens(value) if 1 <= len(token) <= 20 and not token.endswith("卡"))
    return names


def _content_chapters(text: str) -> set[int]:
    return {int(match.group(1)) for match in _CHAPTER.finditer(text)}


def _filename_chapters(rel: str) -> set[int]:
    return {int(match.group(1)) for match in _FILENAME_CHAPTER.finditer(Path(rel).name)}


def _removed_lines(old: str, new: str) -> list[str]:
    new_lines = {line.strip() for line in new.splitlines() if line.strip()}
    result: list[str] = []
    for line in old.splitlines():
        stripped = line.strip()
        if len(stripped) < 4 or stripped in new_lines or stripped.startswith("#"):
            continue
        if stripped not in result:
            result.append(stripped)
        if len(result) >= 20:
            break
    return result


class DocumentService:
    """书目录内 设定/大纲 Markdown 的版本化服务；不触碰发布器。"""

    def __init__(
        self,
        store: PipelineStore,
        *,
        max_bytes: int = MAX_BYTES,
        locks: BookLockService | None = None,
    ):
        if type(max_bytes) is not int or max_bytes <= 0:
            raise ValidationError("max_bytes 必须是正整数")
        self.store = store
        self.max_bytes = max_bytes
        self.locks = locks if locks is not None else BookLockService(store)

    # ---- 路径与文件 ----

    @staticmethod
    def _normalize(path: str) -> str:
        if not isinstance(path, str) or not path.strip():
            raise ValidationError("文档路径不能为空")
        raw = path.strip().replace("\\", "/")
        if any(ord(ch) < 32 for ch in raw):
            raise ValidationError("文档路径包含控制字符")
        if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
            raise ValidationError("文档路径必须是书目录内的相对路径")
        parts = raw.split("/")
        if any(part in ("", ".", "..") for part in parts):
            raise ValidationError("文档路径不能包含 ..、. 或空段")
        if parts[0] not in ALLOWED_ROOTS:
            raise ValidationError("只能编辑 设定/ 或 大纲/ 下的 Markdown 文档")
        if len(parts) < 2 or parts[-1] == ".md" or not parts[-1].lower().endswith(".md"):
            raise ValidationError("只能编辑 Markdown 文档")
        return "/".join(parts)

    @staticmethod
    def _resolve(book_dir: Path, rel: str) -> Path:
        base = book_dir.resolve()
        current = base
        for part in rel.split("/"):
            current = current / part
            if _is_link(current):
                raise ValidationError("文档路径不能经过符号链接或联接点")
        resolved = current.resolve()
        if resolved != base and base not in resolved.parents:
            raise ValidationError("文档路径逃逸出书目录")
        return current

    def _book_dir(self, book_id: str) -> Path:
        return Path(self.store.get_book(book_id)["directory"]).resolve()

    def _read_text(self, path: Path) -> str:
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise ValidationError("文档无法读取") from exc
        if size > self.max_bytes:
            raise ValidationError(f"文档超过 {self.max_bytes} 字节上限")
        data = path.read_bytes()
        if len(data) > self.max_bytes:
            raise ValidationError(f"文档超过 {self.max_bytes} 字节上限")
        try:
            return _normalize_text(data.decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise ValidationError("文档不是有效 UTF-8 文本") from exc

    @staticmethod
    def _write_text(path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{new_id('tmp')}.tmp")
        try:
            temporary.write_bytes(content.encode("utf-8"))
            os.replace(temporary, path)
        finally:
            if temporary.exists():
                temporary.unlink()

    @staticmethod
    def _iter_docs(book_dir: Path, roots: Iterable[str] = ALLOWED_ROOTS):
        base_resolved = book_dir.resolve()
        for root in roots:
            base = book_dir / root
            if _is_link(base) or not base.is_dir():
                continue
            for directory, dirs, names in os.walk(base):
                dirs[:] = sorted(d for d in dirs if not _is_link(Path(directory) / d))
                for name in sorted(names):
                    path = Path(directory) / name
                    if _is_link(path) or not path.is_file() or path.suffix.lower() != ".md":
                        continue
                    try:
                        resolved = path.resolve()
                    except OSError:
                        continue
                    if resolved != base_resolved and base_resolved not in resolved.parents:
                        continue
                    yield path.relative_to(book_dir).as_posix(), path

    # ---- 版本行 ----

    @staticmethod
    def _latest_row(db: sqlite3.Connection, book_id: str, rel: str):
        return db.execute("SELECT * FROM document_versions WHERE book_id=? AND path=? ORDER BY version DESC LIMIT 1",
                          (book_id, rel)).fetchone()

    @staticmethod
    def _insert_version(db, book_id, rel, content, *, source, actor, note, source_run_id=None, restored_from_id=None):
        row = db.execute("SELECT COALESCE(MAX(version),0) AS version FROM document_versions WHERE book_id=? AND path=?",
                         (book_id, rel)).fetchone()
        version = int(row["version"]) + 1
        identifier, timestamp, sha = new_id("doc"), now(), _sha256(content)
        db.execute(
            "INSERT INTO document_versions(id,book_id,path,version,sha256,content,created_at,created_by,source,source_run_id,note,restored_from_id)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (identifier, book_id, rel, version, sha, content, timestamp, actor, source, source_run_id, note, restored_from_id),
        )
        return {"id": identifier, "book_id": book_id, "path": rel, "version": version, "sha256": sha,
                "content": content, "created_at": timestamp, "created_by": actor, "source": source,
                "source_run_id": source_run_id, "note": note, "restored_from_id": restored_from_id}

    @staticmethod
    def _event(db, book_id, kind, rel, actor, payload):
        db.execute(
            "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (book_id, kind, "document", rel, actor, canonical_json(payload), now()),
        )

    def _ensure_initial_for(self, book_id: str, rel: str, target: Path):
        with self.store.transaction() as db:
            existing = db.execute("SELECT 1 FROM document_versions WHERE book_id=? AND path=? LIMIT 1",
                                  (book_id, rel)).fetchone()
        if existing is not None:
            return None
        content = self._read_text(target)
        try:
            with self.store.transaction(immediate=True) as db:
                existing = db.execute("SELECT 1 FROM document_versions WHERE book_id=? AND path=? LIMIT 1",
                                      (book_id, rel)).fetchone()
                if existing is not None:
                    return None
                return self._insert_version(db, book_id, rel, content, source="initial", actor="system", note="初始文件")
        except sqlite3.IntegrityError:
            return None

    @staticmethod
    def _document_result(row: dict[str, Any]) -> dict[str, Any]:
        return {"book_id": row["book_id"], "path": row["path"], "content": row["content"], "sha256": row["sha256"],
                "version": row["version"], "version_id": row["id"], "source": row["source"],
                "source_run_id": row["source_run_id"], "note": row["note"], "restored_from_id": row["restored_from_id"],
                "created_at": row["created_at"], "created_by": row["created_by"]}

    @staticmethod
    def _command_result(result: dict[str, Any]) -> dict[str, Any]:
        """命令幂等记录只存元数据；正文从不可变版本行回填，避免重复存大段正文。"""

        stored = dict(result)
        stored.pop("content", None)
        return stored

    def _rehydrate(self, result: dict[str, Any]) -> dict[str, Any]:
        if "content" in result:
            return result
        version_id = result.get("version_id")
        content = None
        if isinstance(version_id, str) and version_id:
            with self.store.transaction() as db:
                row = db.execute("SELECT content FROM document_versions WHERE id=?", (version_id,)).fetchone()
            if row is not None:
                content = row["content"]
        if content is None:
            raise NotFoundError("命令记录对应的文档版本不存在，无法回放")
        restored = dict(result)
        restored["content"] = content
        return restored

    def _ensure_unlocked(self, book_id: str) -> None:
        """写作/审稿锁持有期间禁止手工改设定/大纲；capture_changes 不调用此检查。"""

        if self.locks.get_active(book_id) is not None:
            raise ConflictError("本书有写作/审稿任务进行中，不能同时修改设定/大纲；请等待完成或先取消")

    # ---- 查询 ----

    def list_documents(self, book_id: str) -> list[dict[str, Any]]:
        book_dir = self._book_dir(book_id)
        if not book_dir.is_dir():
            return []
        documents: list[dict[str, Any]] = []
        for rel, target in self._iter_docs(book_dir):
            try:
                content = self._read_text(target)
            except ValidationError:
                continue
            self._ensure_initial_for(book_id, rel, target)
            with self.store.transaction() as db:
                latest = self._latest_row(db, book_id, rel)
            if latest is not None:
                documents.append({"path": rel, "sha256": _sha256(content), "version": latest["version"],
                                  "size": len(content.encode("utf-8"))})
        return sorted(documents, key=lambda item: item["path"])

    def get_document(self, book_id: str, path: str) -> dict[str, Any]:
        rel = self._normalize(path)
        target = self._resolve(self._book_dir(book_id), rel)
        if not target.is_file():
            raise NotFoundError(f"文档不存在：{rel}")
        content = self._read_text(target)
        self._ensure_initial_for(book_id, rel, target)
        with self.store.transaction() as db:
            latest = self._latest_row(db, book_id, rel)
        sha = _sha256(content)
        return {"book_id": book_id, "path": rel, "content": content, "sha256": sha, "version": latest["version"],
                "version_id": latest["id"], "version_sha256": latest["sha256"], "source": latest["source"],
                "created_at": latest["created_at"], "size": len(content.encode("utf-8")), "dirty": sha != latest["sha256"]}

    def history(self, book_id: str, path: str) -> list[dict[str, Any]]:
        rel = self._normalize(path)
        target = self._resolve(self._book_dir(book_id), rel)
        if target.is_file():
            self._ensure_initial_for(book_id, rel, target)
        with self.store.transaction() as db:
            rows = db.execute(
                "SELECT id,book_id,path,version,sha256,created_at,created_by,source,source_run_id,note,restored_from_id"
                " FROM document_versions WHERE book_id=? AND path=? ORDER BY version DESC", (book_id, rel)).fetchall()
        if not rows:
            raise NotFoundError(f"文档不存在：{rel}")
        return [dict(row) for row in rows]

    def diff(self, book_id: str, path: str, from_version: int, to_version: int) -> list[dict[str, Any]]:
        rel = self._normalize(path)
        self.store.get_book(book_id)
        if type(from_version) is not int or type(to_version) is not int or from_version < 1 or to_version < 1:
            raise ValidationError("版本号必须是正整数")
        with self.store.transaction() as db:
            left = db.execute("SELECT content FROM document_versions WHERE book_id=? AND path=? AND version=?",
                              (book_id, rel, from_version)).fetchone()
            right = db.execute("SELECT content FROM document_versions WHERE book_id=? AND path=? AND version=?",
                               (book_id, rel, to_version)).fetchone()
        if left is None or right is None:
            raise NotFoundError("指定文档版本不存在")
        return _diff_rows(left["content"], right["content"])

    # ---- 写入 ----

    def save(self, book_id: str, path: str, content: str, *, request_id: str, actor: str = "author", note: str = "",
             expected_sha256: str | None = None, source: str = "manual", source_run_id: str | None = None) -> dict[str, Any]:
        if not isinstance(content, str):
            raise ValidationError("文档内容必须是文本")
        content = _normalize_text(content)
        rel = self._normalize(path)
        if source not in SAVE_SOURCES:
            raise ValidationError("source 须为 manual 或 run")
        if len(content.encode("utf-8")) > self.max_bytes:
            raise ValidationError(f"文档超过 {self.max_bytes} 字节上限")
        payload = {"book_id": book_id, "path": rel, "content": content, "actor": actor, "note": note,
                   "expected_sha256": expected_sha256, "source": source, "source_run_id": source_run_id}
        cached = self.store.run_command(request_id, "document.save", payload)
        if cached is not None:
            return self._rehydrate(cached)
        self._ensure_unlocked(book_id)
        target = self._resolve(self._book_dir(book_id), rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        with self.store.transaction(immediate=True) as db:
            existing = db.execute("SELECT 1 FROM document_versions WHERE book_id=? AND path=? LIMIT 1",
                                  (book_id, rel)).fetchone()
            current_sha = None
            current_row = None
            if target.is_file():
                current_content = self._read_text(target)
                current_sha = _sha256(current_content)
                if existing is None:
                    current_row = self._insert_version(db, book_id, rel, current_content, source="initial",
                                                       actor="system", note="初始文件")
            if expected_sha256 is not None and (current_sha is None or current_sha.lower() != str(expected_sha256).lower()):
                raise ConflictError("文档已被修改，请刷新后重试")
            latest = current_row if current_row is not None else (
                dict(self._latest_row(db, book_id, rel)) if existing is not None else None
            )
            new_sha = _sha256(content)
            if current_sha is not None and current_sha == new_sha and latest is not None and latest["sha256"] == new_sha:
                # 文件与当前版本内容都未变化：返回当前版本，不新增版本、不改写文件、不改变 bundle 摘要。
                row = latest
            else:
                row = self._insert_version(db, book_id, rel, content, source=source, actor=actor, note=note,
                                           source_run_id=source_run_id)
                self._write_text(target, content)
                self._event(db, book_id, "document.saved", rel, actor,
                            {"path": rel, "version": row["version"], "sha256": row["sha256"], "source": source,
                             "note": note, "source_run_id": source_run_id})
        result = self._document_result(row)
        self.store.save_command_result(request_id, "document.save", payload, self._command_result(result))
        return result

    def restore(self, book_id: str, path: str, version_id: str, *, request_id: str, actor: str = "author",
                note: str = "") -> dict[str, Any]:
        rel = self._normalize(path)
        payload = {"book_id": book_id, "path": rel, "version_id": version_id, "actor": actor, "note": note}
        cached = self.store.run_command(request_id, "document.restore", payload)
        if cached is not None:
            return self._rehydrate(cached)
        self._ensure_unlocked(book_id)
        target = self._resolve(self._book_dir(book_id), rel)
        with self.store.transaction(immediate=True) as db:
            source = db.execute("SELECT * FROM document_versions WHERE id=? AND book_id=? AND path=?",
                                (version_id, book_id, rel)).fetchone()
            if source is None:
                raise NotFoundError(f"文档版本不存在：{version_id}")
            row = self._insert_version(db, book_id, rel, source["content"], source="restore", actor=actor,
                                       note=note or f"恢复自版本 {source['version']}", restored_from_id=version_id)
            self._write_text(target, source["content"])
            self._event(db, book_id, "document.restored", rel, actor,
                        {"path": rel, "version": row["version"], "restored_from_id": version_id,
                         "source_version": source["version"]})
        result = self._document_result(row)
        self.store.save_command_result(request_id, "document.restore", payload, self._command_result(result))
        return result

    # ---- 影响提示 ----

    def impact(self, book_id: str, path: str, old_content: str, new_content: str) -> dict[str, Any]:
        rel = self._normalize(path)
        if not isinstance(old_content, str) or not isinstance(new_content, str):
            raise ValidationError("影响分析需要旧/新文本")
        old_content, new_content = _normalize_text(old_content), _normalize_text(new_content)
        book_dir, name = self._book_dir(book_id), Path(rel).name
        removed_names: list[str] = []
        if "人物" in name or "角色" in name:
            removed_names = sorted(_extract_names(old_content) - _extract_names(new_content))
        removed_chapters: list[int] = []
        if "细纲" in name:
            removed_chapters = sorted((_content_chapters(old_content) | _filename_chapters(rel)) - _content_chapters(new_content))
        removed_lines = _removed_lines(old_content, new_content)
        affected: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        seen: set[tuple[str, str, str]] = set()
        for scan_rel, scan_path in self._iter_docs(book_dir, SCAN_ROOTS):
            if scan_rel == rel:
                continue
            try:
                text = self._read_text(scan_path)
            except ValidationError:
                continue
            lines = text.splitlines()
            for value in removed_names:
                if value in text and (scan_rel, "name", value) not in seen:
                    seen.add((scan_rel, "name", value))
                    excerpt = next((line.strip() for line in lines if value in line), value)[:200]
                    affected.append({"path": scan_rel, "reason": f"仍引用旧人物名：{value}", "excerpt": excerpt})
                    conflicts.append({"kind": "name", "value": value, "path": scan_rel})
            for number in removed_chapters:
                pattern = re.compile(rf"第\s*0*{number}\s*章")
                match = pattern.search(text)
                if match is not None and (scan_rel, "chapter", str(number)) not in seen:
                    seen.add((scan_rel, "chapter", str(number)))
                    excerpt = next((line.strip() for line in lines if pattern.search(line)), match.group(0))[:200]
                    affected.append({"path": scan_rel, "reason": f"仍引用旧章号：第{number}章", "excerpt": excerpt})
                    conflicts.append({"kind": "chapter", "value": number, "path": scan_rel})
            for line in removed_lines:
                if line in text and (scan_rel, "line", line) not in seen:
                    seen.add((scan_rel, "line", line))
                    affected.append({"path": scan_rel, "reason": "仍引用旧文本关键行", "excerpt": line[:200]})
                    conflicts.append({"kind": "line", "value": line[:80], "path": scan_rel})
        return {"affected": affected, "conflicts": conflicts, "note": "仅提示可能受影响，不自动改稿；请人工核对。"}

    # ---- 整书摘要与运行捕获 ----

    def current_bundle(self, book_id: str) -> dict[str, Any]:
        manifest = [{"path": item["path"], "sha256": item["sha256"], "version": item["version"]}
                    for item in self.list_documents(book_id)]
        manifest.sort(key=lambda item: item["path"])
        digest = hashlib.sha256(canonical_json(manifest).encode("utf-8")).hexdigest()
        return {"book_id": book_id, "digest": digest, "documents": manifest, "count": len(manifest)}

    def bundle_digest(self, book_id: str) -> str:
        return self.current_bundle(book_id)["digest"]

    def check_bundle(self, book_id: str, digest: str) -> bool:
        if not isinstance(digest, str) or not digest:
            return False
        return self.bundle_digest(book_id) == digest

    def ensure_initial(self, book_id: str) -> int:
        book_dir = self._book_dir(book_id)
        if not book_dir.is_dir():
            return 0
        created = 0
        for rel, target in self._iter_docs(book_dir):
            try:
                content = self._read_text(target)
            except ValidationError:
                continue
            try:
                with self.store.transaction(immediate=True) as db:
                    existing = db.execute("SELECT 1 FROM document_versions WHERE book_id=? AND path=? LIMIT 1",
                                          (book_id, rel)).fetchone()
                    if existing is None:
                        self._insert_version(db, book_id, rel, content, source="initial", actor="system", note="初始文件")
                        created += 1
            except sqlite3.IntegrityError:
                continue
        return created

    def capture_changes(self, book_id: str, run_id: str, *, actor: str = "coordinator") -> list[dict[str, Any]]:
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValidationError("run_id 不能为空")
        book_dir = self._book_dir(book_id)
        if not book_dir.is_dir():
            return []
        created: list[dict[str, Any]] = []
        for rel, target in self._iter_docs(book_dir):
            try:
                content = self._read_text(target)
            except ValidationError:
                continue
            sha = _sha256(content)
            with self.store.transaction(immediate=True) as db:
                latest = self._latest_row(db, book_id, rel)
                if latest is not None and latest["sha256"] == sha:
                    continue
                row = self._insert_version(db, book_id, rel, content, source="run", actor=actor,
                                           note="写作运行产出", source_run_id=run_id)
                self._event(db, book_id, "document.captured", rel, actor,
                            {"path": rel, "version": row["version"], "sha256": sha, "run_id": run_id})
            created.append({"path": rel, "version": row["version"], "sha256": sha, "source": "run"})
        return created
