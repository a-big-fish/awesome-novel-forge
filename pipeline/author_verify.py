"""新工作台的作者端正文可读核验：只读打开预览，不在平台写任何东西。"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .errors import ConflictError, ValidationError
from .gates import LocalManuscriptFacts
from .store import ROOT, PipelineStore, canonical_json, new_id, now


class AuthorPreviewVerifier:
    def __init__(self, store: PipelineStore, gateway, *, publisher_dir: Path, artifact_root: Path,
                 cdp_url: str = "http://127.0.0.1:9222", base_url: str = "https://fanqienovel.com"):
        self.store, self.gateway = store, gateway
        self.publisher_dir, self.artifact_root = Path(publisher_dir), Path(artifact_root)
        self.python = self.publisher_dir / ".venv" / "Scripts" / "python.exe"
        self.script = ROOT / "scripts" / "author_preview_verify.py"
        self.cdp_url, self.base_url = cdp_url, base_url

    def verify(self, book_id: str, *, request_id: str) -> dict[str, Any]:
        book = self.store.get_book(book_id)
        if not int(book.get("publish_enabled", 0)):
            raise ConflictError("本书选择了仅写作，未启用发布模块")
        if not book.get("platform_book_id"):
            raise ValidationError("尚未关联平台作品，无法做作者端核验")
        if not self.python.is_file():
            raise ValidationError("发布器虚拟环境不存在，不能运行作者端预览核验")
        connection = self.gateway.connection()
        if not connection.get("connected") or connection.get("login") != "LOGGED_IN":
            raise ValidationError("发布器浏览器未连接或未登录；请先由作者本人完成登录")
        operation_id = new_id("pubop")
        key = "penzhen:author-verify:" + hashlib.sha256(f"{book_id}:{request_id}".encode()).hexdigest()[:40]
        with self.store.transaction() as db:
            existing = db.execute("SELECT id FROM publisher_operations WHERE idempotency_key=?", (key,)).fetchone()
        if existing:
            return self._operation(existing["id"])
        facts = LocalManuscriptFacts.read(Path(book["directory"]), include_paragraphs=True)
        local = {int(c["number"]): c for c in facts.get("chapters", [])}
        timestamp = now()
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "INSERT INTO publisher_operations(id,book_id,operation,idempotency_key,request_json,state,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (operation_id, book_id, "author_verify", key, canonical_json({"request_id": request_id, "read_only": True}), "RUNNING", timestamp, timestamp),
            )
        try:
            key_read = "penzhen:platform-read:" + hashlib.sha256(f"{book_id}:{request_id}".encode()).hexdigest()[:40]
            sub = self.gateway.submit("platform_chapters", {
                "platform_title": book.get("platform_title") or "", "book_id": book["platform_book_id"],
                "foreground": False, "debug_capture": False,
            }, idempotency_key=key_read)
            job = None
            for _ in range(90):
                job = self.gateway.get_job(sub.job_id)
                if job.get("state") not in {"QUEUED", "RUNNING", "WAITING_LOGIN", "WAITING_REVIEW", "STOPPING"}:
                    break
                time.sleep(1)
            result = (job or {}).get("result") or {}
            if not isinstance(result, dict) or not result.get("chapters"):
                raise ValidationError(f"未能从作者端读取章节列表（{((job or {}).get('state') or 'unknown')}）")
            chapters = []
            for item in result["chapters"]:
                try: number = int(item.get("number"))
                except (TypeError, ValueError): continue
                if number not in range(1, 11):
                    continue
                local_chapter = local.get(number)
                if not local_chapter:
                    raise ValidationError(f"本地缺少第 {number} 章，无法比较作者端正文")
                chapters.append({"chapter_no": number, "title": item.get("title") or local_chapter.get("title"),
                                 "remote_id": str(item.get("remote_id") or ""), "paragraphs": local_chapter.get("paragraphs", [])})
            if len(chapters) != 10:
                raise ValidationError(f"作者端前 10 章不齐全（读到 {len(chapters)} 章），未判通过")
            artifact_dir = self.artifact_root / "author-verify" / operation_id
            artifact_dir.mkdir(parents=True, exist_ok=True)
            input_path = artifact_dir / "request.json"
            input_path.write_text(json.dumps({
                "book_id": book["platform_book_id"], "base_url": self.base_url, "cdp_url": self.cdp_url,
                "artifact_dir": str(artifact_dir), "chapters": sorted(chapters, key=lambda x: x["chapter_no"]),
            }, ensure_ascii=False), encoding="utf-8")
            kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
            completed = subprocess.run(
                [str(self.python), str(self.script), "--input", str(input_path)],
                cwd=str(self.publisher_dir), capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=240, env={**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}, **kwargs,
            )
            try:
                output = json.loads(completed.stdout.strip().splitlines()[-1])
            except (IndexError, json.JSONDecodeError) as exc:
                raise ValidationError("作者端核验脚本未返回有效结果：" + (completed.stderr.strip()[-500:] or "无错误输出")) from exc
            output["returncode"] = completed.returncode
            state = "SUCCEEDED" if completed.returncode == 0 and output.get("ok") else "FAILED"
            with self.store.transaction(immediate=True) as db:
                db.execute("UPDATE publisher_operations SET state=?,result_json=?,updated_at=? WHERE id=?",
                           (state, canonical_json(output), now(), operation_id))
                db.execute("INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                           (book_id, "publisher.author_verified", "publisher_operation", operation_id, "verifier",
                            canonical_json({"ok": output.get("ok"), "chapters": len(output.get("checks", [])), "screenshot": output.get("screenshot")}), now()))
            return self._operation(operation_id)
        except Exception as exc:
            with self.store.transaction(immediate=True) as db:
                db.execute("UPDATE publisher_operations SET state='FAILED',result_json=?,updated_at=? WHERE id=?",
                           (canonical_json({"ok": False, "error": str(exc)[:1200]}), now(), operation_id))
                db.execute("INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                           (book_id, "publisher.author_verification_failed", "publisher_operation", operation_id, "verifier",
                            canonical_json({"error": str(exc)[:800]}), now()))
            raise ValidationError(f"作者端核验未通过：{exc}") from exc

    def _operation(self, operation_id: str) -> dict[str, Any]:
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM publisher_operations WHERE id=?", (operation_id,)).fetchone()
        if row is None: raise ValidationError("核验操作不存在")
        value = dict(row); value["request"] = json.loads(value.pop("request_json"))
        value["result"] = json.loads(value["result_json"]) if value.get("result_json") else None
        return value
