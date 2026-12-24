"""写作后置 Gate：正文真相来自发布器解析，追踪真相来自固定技能检查。"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Callable

from .errors import ValidationError
from .skills_pin import PinnedSkillSnapshot, sha256_file
from .store import PipelineStore, canonical_json, new_id, now

GATE_VERSION = "writing-gate@3"


class LocalManuscriptFacts:
    """写作模块自己的核验：不导入/启动发布器，只读书目录正文与固定技能追踪。"""

    @staticmethod
    def read(book_dir: Path, *, include_paragraphs: bool = False) -> dict[str, Any]:
        body = book_dir / "正文"
        chapters = []
        if not body.is_dir():
            return {"source": "writing-local-files", "chapters": []}
        for path in sorted(body.rglob("*.md")):
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            lines = text.splitlines()
            heading = next((line.strip() for line in lines if line.strip()), "")
            match = re.match(r"^#\s+第\s*0*(\d+)\s*章[\s：:、._-]*(.*)$", heading)
            if not match:
                stem = re.match(r"^第\s*0*(\d+)\s*章[\s：:、._-]*(.*)$", path.stem)
                if not stem:
                    continue
                number, title = int(stem.group(1)), stem.group(2).strip()
            else:
                number, title = int(match.group(1)), match.group(2).strip()
            paragraphs = [line.strip().strip("\u3000") for line in lines if line.strip() and not line.lstrip().startswith("#")]
            checks = []
            if not paragraphs:
                checks.append({"code": "W_EMPTY", "blocking": True, "message": "正文为空"})
            entry = {
                "number": number, "title": title, "source": str(path.resolve()),
                "digest": sha256_file(path), "paragraph_count": len(paragraphs),
                "han_count": sum("\u4e00" <= char <= "\u9fa5" for p in paragraphs for char in p),
                "issues": checks,
            }
            if include_paragraphs:
                entry["paragraphs"] = paragraphs
            chapters.append(entry)
        return {"source": "writing-local-files", "chapters": chapters}


class PublisherFactsReader:
    def __init__(self, python_bin: Path, publisher_dir: Path, helper: Path):
        self.python_bin, self.publisher_dir, self.helper = map(Path, (python_bin, publisher_dir, helper))

    def read(self, book_dir: Path) -> dict[str, Any]:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(self.publisher_dir)
        env["PYTHONUTF8"] = "1"
        completed = subprocess.run(
            [str(self.python_bin), str(self.helper), str(book_dir)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=env, timeout=60,
        )
        try:
            value = json.loads(completed.stdout.strip().splitlines()[-1])
        except (IndexError, json.JSONDecodeError) as exc:
            raise ValueError(f"发布器解析事实读取失败（退出码 {completed.returncode}）") from exc
        if completed.returncode != 0 or not value.get("ok"):
            raise ValueError(value.get("error") or "发布器解析失败")
        return value


class TrackingFactsChecker:
    def __init__(self, node_bin: str, snapshot: PinnedSkillSnapshot):
        self.node_bin = node_bin
        self.snapshot = snapshot

    def check(self, book_dir: Path) -> dict[str, Any]:
        script = self.snapshot.skill_file("story-long-write", "scripts", "tracking_commit.js")
        completed = subprocess.run(
            [self.node_bin, str(script), "check", "--project", str(book_dir), "--strict"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=self.snapshot.child_environment(), timeout=60,
        )
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()[-1500:]
            raise ValueError(f"固定技能追踪检查阻断（退出码 {completed.returncode}）：{detail}")
        try:
            return json.loads(completed.stdout.strip().splitlines()[-1])
        except (IndexError, json.JSONDecodeError) as exc:
            raise ValueError("固定技能追踪检查没有返回 JSON") from exc


class WritingGate:
    def __init__(self, store: PipelineStore, publisher_facts, tracking_checker):
        self.store = store
        self.publisher_facts = publisher_facts
        self.tracking_checker = tracking_checker

    def evaluate(self, run_id: str) -> dict[str, Any]:
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM writing_runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise ValueError("写作运行不存在")
        run = dict(row)
        if run["status"] != "awaiting_gate":
            raise ValidationError("只有 awaiting_gate 运行可以执行 Gate；旧证据/已完成不可重判覆盖")
        book = self.store.get_book(run["book_id"])
        target = json.loads(run["target_chapters_json"])
        if run["mode"] == "planning":
            return self._evaluate_planning(run, Path(book["directory"]))
        checks: list[dict[str, Any]] = []
        evidence: dict[str, Any] = {}
        try:
            if self.publisher_facts is not None:
                facts = self.publisher_facts.read(Path(book["directory"]))
                facts_source = "publisher_parser"
            else:
                facts = LocalManuscriptFacts.read(Path(book["directory"]))
                facts_source = facts.get("source", "writing-local-files")
            tracking = self.tracking_checker.check(Path(book["directory"]))
            evidence = {"facts_source": facts_source, "manuscript_facts": facts, "tracking_check": tracking}
            if run["mode"] == "planning":
                checks.append({"code": "PLANNING_GATE_NOT_IMPLEMENTED", "status": "block", "message": "规划产物 Gate 尚未接入，规划运行不能越过"})
            by_number: dict[int, list[dict]] = {}
            for chapter in facts.get("chapters", []):
                if isinstance(chapter.get("number"), int):
                    by_number.setdefault(chapter["number"], []).append(chapter)
            state_path = Path(book["directory"]) / "追踪" / "_tracking-state.json"
            state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
            for number in target:
                matches = by_number.get(number, [])
                if len(matches) != 1:
                    checks.append({"code": "CHAPTER_MISSING_OR_DUPLICATE", "status": "block", "message": f"第{number}章在书稿文件中缺失或多候选"})
                    continue
                chapter = matches[0]
                if not chapter.get("paragraph_count") or any(i.get("blocking") for i in chapter.get("issues", [])):
                    checks.append({"code": "PARSER_ISSUE", "status": "block", "message": f"第{number}章正文为空或有阻断 issue"})
                record = (state.get("wordcount_records") or {}).get(str(number)) or {}
                if int(tracking.get("last_committed_chapter") or 0) < number:
                    checks.append({"code": "TRACKING_NOT_COMMITTED", "status": "block", "message": f"第{number}章未提交追踪"})
                source = Path(chapter["source"])
                if not source.is_file():
                    checks.append({"code": "SOURCE_MISSING", "status": "block", "message": f"第{number}章源文件不存在"})
                elif record.get("body_sha256") != sha256_file(source):
                    checks.append({"code": "BODY_HASH_MISMATCH", "status": "block", "message": f"第{number}章追踪 body_sha256 与当前 Markdown 源文件字节不一致"})
        except Exception as exc:
            checks.append({"code": "GATE_READ_FAILED", "status": "block", "message": str(exc)})
        blocking = [c for c in checks if c["status"] == "block"]
        if not blocking and not target and run["mode"] != "planning":
            blocking.append({"code": "EMPTY_SCOPE", "status": "block", "message": "Gate 范围为空"})
        if not blocking and run["mode"] != "planning":
            # 所有目标章的逐一检查都在；显式 PASS 记录便于审计。
            checks.append({"code": "TARGET_RANGE_VERIFIED", "status": "pass", "message": "目标章均由写作模块核对文件与段落，且追踪正文哈希一致"})
        verdict = "pass" if not blocking else "block"
        timestamp = now()
        gate_id = new_id("gate")
        artifact_id = None
        if not blocking:
            manifest = {
                "book_id": run["book_id"], "run_id": run_id,
                "target_chapters": target, "facts_source": facts_source, "manuscript_facts": facts,
                "tracking_check": tracking, "tracking_state_sha256": sha256_file(state_path),
            }
            artifact = self.store.create_artifact_version(run["book_id"], "writing_batch", manifest)
            artifact_id = artifact["id"]
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "INSERT INTO gate_results(id,artifact_version_id,gate_version,verdict,payload_json,created_at)"
                " VALUES(?,?,?,?,?,?)",
                (gate_id, artifact_id, GATE_VERSION, verdict, canonical_json({"checks": checks, "evidence": evidence}), timestamp),
            ) if artifact_id else None
            db.execute(
                "INSERT INTO gate_evaluations(id,run_id,artifact_version_id,gate_version,verdict,payload_json,created_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (gate_id, run_id, artifact_id, GATE_VERSION, verdict,
                 canonical_json({"checks": checks, "evidence": evidence}), timestamp),
            )
            new_status = "awaiting_review" if verdict == "pass" else "check_failed"
            db.execute("UPDATE writing_runs SET status=?,artifact_version_id=?,error=? WHERE id=?",
                       (new_status, artifact_id, None if verdict == "pass" else "; ".join(c["message"] for c in blocking)[:2000], run_id))
            db.execute(
                "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                (run["book_id"], "writing.gate." + verdict, "writing_run", run_id, "gate", canonical_json({"gate_id": gate_id, "checks": checks}), timestamp),
            )
        return {"id": gate_id, "run_id": run_id, "verdict": verdict, "checks": checks, "artifact_version_id": artifact_id}

    def reopen_blocked(self, run_id: str, *, reason: str, actor: str = "gate-maintainer") -> dict[str, Any]:
        """仅允许从未通过的 check_failed run 在检查器修订后重开；历史阻断保留。"""
        if not (reason or "").strip():
            raise ValidationError("重开 Gate 必须记录检查器修订/重开原因")
        with self.store.transaction(immediate=True) as db:
            row = db.execute("SELECT * FROM writing_runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise ValueError("写作运行不存在")
            if row["status"] != "check_failed" or row["artifact_version_id"] is not None:
                raise ValidationError("只有从未通过的 check_failed run 可在修订检查器后重开")
            db.execute("UPDATE writing_runs SET status='awaiting_gate',error=NULL WHERE id=?", (run_id,))
            db.execute(
                "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                (row["book_id"], "writing.gate.reopened", "writing_run", run_id, actor,
                 canonical_json({"reason": reason}), now()),
            )
        return {"run_id": run_id, "status": "awaiting_gate", "reason": reason}

    def _evaluate_planning(self, run: dict[str, Any], book_dir: Path) -> dict[str, Any]:
        """规划 Gate 只认固定技能契约的规划文件，且必须没有正文。"""

        checks: list[dict[str, Any]] = []
        files: dict[str, str] = {}
        required = [
            ("设定/题材定位.md", 200),
            ("大纲/大纲.md", 200),
            ("大纲/卷纲_第1卷.md", 500),
        ] + [(f"大纲/细纲_第{n:03d}章.md", 200) for n in range(1, 11)]
        for relative, minimum in required:
            path = book_dir / relative
            if not path.is_file():
                checks.append({"code": "PLANNING_FILE_MISSING", "status": "block", "message": f"缺少规划产物：{relative}"})
                continue
            if path.stat().st_size < minimum:
                checks.append({"code": "PLANNING_FILE_TOO_SMALL", "status": "block", "message": f"规划产物内容不足：{relative}"})
            files[relative] = sha256_file(path)
        body_dir = book_dir / "正文"
        body_files = [p for p in body_dir.rglob("*.md") if p.is_file()] if body_dir.is_dir() else []
        if body_files:
            checks.append({"code": "BODY_CREATED_DURING_PLANNING", "status": "block", "message": f"规划轮出现了 {len(body_files)} 个正文文件"})
        blocking = [c for c in checks if c["status"] == "block"]
        if not blocking:
            checks.append({"code": "PLANNING_RANGE_VERIFIED", "status": "pass", "message": "设定、全书大纲、第一卷卷纲与前10章细纲齐备，且未生成正文"})
        verdict = "pass" if not blocking else "block"
        timestamp = now()
        gate_id = new_id("gate")
        artifact_id = None
        if not blocking:
            artifact = self.store.create_artifact_version(
                run["book_id"], "planning_bundle", {"run_id": run["id"], "files": files, "first_n_chapters": 10}
            )
            artifact_id = artifact["id"]
        with self.store.transaction(immediate=True) as db:
            db.execute(
                "INSERT INTO gate_evaluations(id,run_id,artifact_version_id,gate_version,verdict,payload_json,created_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (gate_id, run["id"], artifact_id, GATE_VERSION, verdict, canonical_json({"checks": checks}), timestamp),
            )
            new_status = "awaiting_review" if verdict == "pass" else "check_failed"
            db.execute("UPDATE writing_runs SET status=?,artifact_version_id=?,error=? WHERE id=?",
                       (new_status, artifact_id, None if verdict == "pass" else "; ".join(c["message"] for c in blocking)[:2000], run["id"]))
            db.execute(
                "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                (run["book_id"], "writing.gate." + verdict, "writing_run", run["id"], "gate",
                 canonical_json({"gate_id": gate_id, "checks": checks}), timestamp),
            )
        return {"id": gate_id, "run_id": run["id"], "verdict": verdict, "checks": checks, "artifact_version_id": artifact_id}


def project_writing_gate(store: PipelineStore, snapshot: PinnedSkillSnapshot, *, root: Path | None = None) -> WritingGate:
    """写作 Gate 不依赖发布器；只用书稿文件 + 固定技能追踪。"""

    return WritingGate(
        store,
        None,
        TrackingFactsChecker(os.environ.get("NODE_BIN", "node"), snapshot),
    )
