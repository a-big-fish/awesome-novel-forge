"""书本目录内容快照：检测手动修改/删除，并可从项目私有备份恢复。"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Any

from .errors import ConflictError, ValidationError
from .store import ROOT, PipelineStore, canonical_json, new_id, now


def _ignore(directory: str, names: list[str]) -> set[str]:
    return {name for name in names if name in {".git", "__pycache__"}}


class WorkspaceIntegrity:
    def __init__(self, store: PipelineStore, *, snapshot_root: Path | None = None):
        self.store = store
        self.root = Path(snapshot_root or ROOT / ".pipeline-runtime" / "snapshots")

    def _manifest(self, base: Path) -> dict[str, str]:
        values = {}
        if not base.is_dir(): return values
        for directory, dirs, names in os.walk(base):
            dirs[:] = [d for d in dirs if d not in {".git", "__pycache__"}]
            for name in names:
                path = Path(directory) / name
                if path.is_symlink() or not path.is_file(): continue
                rel = path.relative_to(base).as_posix()
                values[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
        return values

    def _latest(self, book_id: str) -> dict[str, Any] | None:
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM workspace_snapshots WHERE book_id=? ORDER BY created_at DESC,rowid DESC LIMIT 1", (book_id,)).fetchone()
        if row is None: return None
        value = dict(row); value["manifest"] = json.loads(value.pop("manifest_json")); return value

    def capture(self, book_id: str, *, reason: str) -> dict[str, Any]:
        book = self.store.get_book(book_id); base = Path(book["directory"])
        if not base.is_dir(): raise ValidationError("工作目录不存在，无法建立快照")
        identifier = new_id("snap"); target = self.root / book_id / identifier
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(base, target, ignore=_ignore)
        manifest = self._manifest(target)
        with self.store.transaction(immediate=True) as db:
            db.execute("INSERT INTO workspace_snapshots(id,book_id,reason,manifest_json,snapshot_dir,created_at) VALUES(?,?,?,?,?,?)",
                       (identifier, book_id, reason, canonical_json(manifest), str(target.resolve()), now()))
            db.execute("INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                       (book_id, "workspace.snapshot_saved", "book", book_id, "integrity",
                        canonical_json({"snapshot_id": identifier, "reason": reason, "files": len(manifest)}), now()))
        return {"id": identifier, "files": len(manifest), "created_at": now()}

    def check(self, book_id: str) -> dict[str, Any]:
        book = self.store.get_book(book_id); base = Path(book["directory"]); latest = self._latest(book_id)
        if not base.is_dir():
            if book["status"] != "directory_missing":
                with self.store.transaction(immediate=True) as db:
                    db.execute("UPDATE books SET status='directory_missing',updated_at=? WHERE id=?", (now(), book_id))
                    db.execute("INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                               (book_id, "workspace.directory_missing", "book", book_id, "integrity", canonical_json({"directory": book["directory"]}), now()))
            return {"status": "missing", "directory": book["directory"], "can_restore": bool(latest), "snapshot_id": latest["id"] if latest else None}
        if latest is None:
            snap = self.capture(book_id, reason="initial-baseline")
            return {"status": "initialized", "snapshot_id": snap["id"], "files": snap["files"], "can_restore": True}
        current = self._manifest(base); saved = latest["manifest"]
        modified = sorted(k for k in saved.keys() & current.keys() if saved[k] != current[k])
        deleted = sorted(k for k in saved.keys() - current.keys())
        added = sorted(k for k in current.keys() - saved.keys())
        if not (modified or deleted or added):
            if book["status"] != "open":
                with self.store.transaction() as db: db.execute("UPDATE books SET status='open',updated_at=? WHERE id=?", (now(), book_id))
            return {"status": "clean", "snapshot_id": latest["id"], "files": len(current)}
        return {"status": "changed", "snapshot_id": latest["id"], "modified": modified[:30], "deleted": deleted[:30], "added": added[:30],
                "changed_count": len(modified) + len(deleted) + len(added), "can_restore": True}

    def keep(self, book_id: str, *, request_id: str) -> dict[str, Any]:
        book = self.store.get_book(book_id); base = Path(book["directory"])
        if not base.is_dir():
            with self.store.transaction() as db:
                db.execute("UPDATE books SET status='directory_missing',updated_at=? WHERE id=?", (now(), book_id))
            return self.check(book_id)
        latest = self._latest(book_id); current = self._manifest(base)
        if latest and current == latest["manifest"]: return self.check(book_id)
        snapshot = self.capture(book_id, reason="author-kept-current-files")
        with self.store.transaction() as db: db.execute("UPDATE books SET status='open',updated_at=? WHERE id=?", (now(), book_id))
        return {"status": "clean", "snapshot_id": snapshot["id"], "files": snapshot["files"]}

    def restore(self, book_id: str, *, request_id: str) -> dict[str, Any]:
        latest = self._latest(book_id)
        if latest is None: raise ValidationError("没有可恢复的文件快照")
        book = self.store.get_book(book_id); base = Path(book["directory"]); snap = Path(latest["snapshot_dir"])
        if not snap.is_dir() or self._manifest(snap) != latest["manifest"]:
            raise ConflictError("备份快照自身不完整，不能恢复")
        base.mkdir(parents=True, exist_ok=True)
        keep = set(latest["manifest"])
        for directory, dirs, names in os.walk(base, topdown=False):
            dirs[:] = [d for d in dirs if d not in {".git", "__pycache__"}]
            for name in names:
                path = Path(directory) / name
                if path.is_symlink(): continue
                rel = path.relative_to(base).as_posix()
                if rel not in keep and path.is_file(): path.unlink()
            for name in dirs:
                child = Path(directory) / name
                if child.name not in {".git", "__pycache__"} and child.is_dir():
                    try: child.rmdir()
                    except OSError: pass
        for rel in sorted(keep):
            source, target = snap / rel, base / rel
            target.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(source, target)
        if self._manifest(base) != latest["manifest"]:
            raise ConflictError("恢复后文件校验不一致，请人工检查")
        with self.store.transaction(immediate=True) as db:
            db.execute("UPDATE books SET status='open',updated_at=? WHERE id=?", (now(), book_id))
            db.execute("INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                       (book_id, "workspace.restored", "book", book_id, "author", canonical_json({"snapshot_id": latest["id"]}), now()))
        return self.check(book_id)
