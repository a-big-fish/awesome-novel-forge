from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from pipeline.gates import LocalManuscriptFacts, WritingGate
from pipeline.skills_pin import sha256_file
from pipeline.store import PipelineStore, new_id, now


class StaticFacts:
    def __init__(self, value): self.value = value
    def read(self, book_dir): return self.value


class StaticTracking:
    def __init__(self, value): self.value = value
    def check(self, book_dir): return self.value


class WritingGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.book_dir = root / "book"
        (self.book_dir / "追踪").mkdir(parents=True)
        (self.book_dir / "正文").mkdir()
        self.source = self.book_dir / "正文" / "第001章_开始.md"
        self.source.write_text("正文", encoding="utf-8")
        self.store = PipelineStore(root / "db.sqlite")
        self.book = self.store.create_book(title="测试", directory=self.book_dir)
        with self.store.transaction() as db:
            db.execute(
                "INSERT INTO proposals(id,book_id,version,status,payload_json,digest,created_at) VALUES(?,?,?,?,?,?,?)",
                ("proposal-placeholder", self.book["id"], 1, "confirmed", "{}", "digest", now()),
            )
        self.digest = hashlib.sha256(b"body").hexdigest()
        self.source_sha = sha256_file(self.source)
        self.state = {"last_committed_chapter": 1, "wordcount_records": {"1": {"body_sha256": self.source_sha}}}
        (self.book_dir / "追踪" / "_tracking-state.json").write_text(json.dumps(self.state), encoding="utf-8")
        self.facts = {"chapters": [{"number": 1, "title": "开始", "source": str(self.source), "digest": self.digest, "paragraph_count": 2, "issues": []}]}
        self.tracking = {"last_committed_chapter": 1}
        self.run_id = new_id("run")
        with self.store.transaction() as db:
            db.execute(
                "INSERT INTO writing_runs(id,book_id,proposal_id,mode,target_chapters_json,status,created_at) VALUES(?,?,?,?,?,?,?)",
                (self.run_id, self.book["id"], "proposal-placeholder", "drafting", "[1]", "awaiting_gate", now()),
            )

    def tearDown(self):
        self.tmp.cleanup()

    def gate(self, facts=None, tracking=None):
        return WritingGate(self.store, StaticFacts(facts or self.facts), StaticTracking(tracking or self.tracking))

    def test_matching_parser_and_tracking_hash_move_to_awaiting_review(self):
        result = self.gate().evaluate(self.run_id)
        self.assertEqual(result["verdict"], "pass")
        self.assertIsNotNone(result["artifact_version_id"])
        run = self.store.get_artifact_version(result["artifact_version_id"])
        self.assertEqual(run["manifest"]["target_chapters"], [1])
        with self.store.transaction() as db:
            stored = db.execute("SELECT * FROM writing_runs WHERE id=?", (self.run_id,)).fetchone()
            gate_rows = db.execute("SELECT * FROM gate_results").fetchall()
            evaluations = db.execute("SELECT * FROM gate_evaluations").fetchall()
        self.assertEqual(stored["status"], "awaiting_review")
        self.assertEqual(stored["artifact_version_id"], result["artifact_version_id"])
        self.assertEqual(len(gate_rows), 1)
        self.assertEqual(len(evaluations), 1)

    def test_body_hash_mismatch_or_missing_tracking_blocks_and_never_reviews(self):
        self.source.write_text("正文已被改动", encoding="utf-8")
        result = self.gate().evaluate(self.run_id)
        self.assertEqual(result["verdict"], "block")
        self.assertTrue(any(c["code"] == "BODY_HASH_MISMATCH" for c in result["checks"]))
        with self.store.transaction() as db:
            run = db.execute("SELECT * FROM writing_runs WHERE id=?", (self.run_id,)).fetchone()
            evaluations = db.execute("SELECT * FROM gate_evaluations").fetchall()
        self.assertEqual(run["status"], "check_failed")
        self.assertIsNone(run["artifact_version_id"])
        self.assertEqual(len(evaluations), 1)
        self.assertEqual(evaluations[0]["verdict"], "block")
        self.assertIsNone(evaluations[0]["artifact_version_id"])
        # 检查器口径错误可从 check_failed 重开，但历史阻断保留且只能从未批准状态。
        reopened = self.gate().reopen_blocked(self.run_id, reason="检查器哈希口径修订")
        self.assertEqual(reopened["status"], "awaiting_gate")
        with self.assertRaises(Exception):
            self.gate().reopen_blocked(self.run_id, reason="重复")

    def test_duplicate_or_missing_chapter_blocks(self):
        facts = {"chapters": []}
        result = self.gate(facts=facts).evaluate(self.run_id)
        self.assertEqual(result["verdict"], "block")
        self.assertTrue(any(c["code"] == "CHAPTER_MISSING_OR_DUPLICATE" for c in result["checks"]))

    def test_cannot_evaluate_twice(self):
        gate = self.gate()
        gate.evaluate(self.run_id)
        with self.assertRaises(Exception):
            gate.evaluate(self.run_id)

    def test_planning_gate_requires_skill_contract_files_and_no_body(self):
        (self.book_dir / "正文" / "第001章_开始.md").unlink()
        (self.book_dir / "追踪" / "_tracking-state.json").unlink()
        for relative, size in (
            ("设定/题材定位.md", 240), ("大纲/大纲.md", 240), ("大纲/卷纲_第1卷.md", 550),
        ):
            p = self.book_dir / relative
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("# 规划\n\n" + "规划内容。" * (size // 5), encoding="utf-8")
        for n in range(1, 11):
            p = self.book_dir / "大纲" / f"细纲_第{n:03d}章.md"
            p.write_text("# 细纲\n\n" + "本章细纲。" * 50, encoding="utf-8")
        rid = new_id("planrun")
        with self.store.transaction() as db:
            db.execute(
                "INSERT INTO writing_runs(id,book_id,proposal_id,mode,target_chapters_json,status,created_at) VALUES(?,?,?,?,?,?,?)",
                (rid, self.book["id"], "proposal-placeholder", "planning", "[]", "awaiting_gate", now()),
            )
        result = WritingGate(self.store, StaticFacts({}), StaticTracking({})).evaluate(rid)
        self.assertEqual(result["verdict"], "pass")
        self.assertTrue(any(c["code"] == "PLANNING_RANGE_VERIFIED" for c in result["checks"]))
        self.assertEqual(self.store.get_artifact_version(result["artifact_version_id"])["kind"], "planning_bundle")
        # 规划阶段不得夹带正文。
        (self.book_dir / "正文").mkdir(exist_ok=True)
        (self.book_dir / "正文" / "第001章_开始.md").write_text("正文", encoding="utf-8")
        rid2 = new_id("planrun")
        with self.store.transaction() as db:
            db.execute(
                "INSERT INTO writing_runs(id,book_id,proposal_id,mode,target_chapters_json,status,created_at) VALUES(?,?,?,?,?,?,?)",
                (rid2, self.book["id"], "proposal-placeholder", "planning", "[]", "awaiting_gate", now()),
            )
        blocked = WritingGate(self.store, StaticFacts({}), StaticTracking({})).evaluate(rid2)
        self.assertEqual(blocked["verdict"], "block")
        self.assertTrue(any(c["code"] == "BODY_CREATED_DURING_PLANNING" for c in blocked["checks"]))

    def test_writing_gate_verifies_local_manuscript_without_publisher_installed(self):
        self.source.write_text("# 第1章 开始\n\n　　第一段正文。\n\n　　第二段正文。\n", encoding="utf-8")
        state_path = self.book_dir / "追踪" / "_tracking-state.json"
        self.state["wordcount_records"]["1"]["body_sha256"] = sha256_file(self.source)
        state_path.write_text(json.dumps(self.state), encoding="utf-8")
        facts = LocalManuscriptFacts.read(self.book_dir)
        self.assertEqual(facts["source"], "writing-local-files")
        self.assertEqual(len(facts["chapters"]), 1)
        chapter = facts["chapters"][0]
        self.assertEqual((chapter["number"], chapter["title"]), (1, "开始"))
        self.assertEqual(chapter["paragraph_count"], 2)
        self.assertEqual(chapter["digest"], sha256_file(self.source))
        result = WritingGate(self.store, None, StaticTracking(self.tracking)).evaluate(self.run_id)
        self.assertEqual(result["verdict"], "pass")
        artifact = self.store.get_artifact_version(result["artifact_version_id"])
        self.assertEqual(artifact["manifest"]["facts_source"], "writing-local-files")
        self.assertNotIn("publisher_facts", artifact["manifest"])

    def test_project_gate_factory_has_no_publisher_dependency(self):
        from unittest.mock import patch
        from pipeline.gates import project_writing_gate
        from pipeline.skills_pin import load_project_snapshot
        seen = {}
        with patch.dict("os.environ", {"FANQIE_PUBLISHER_DIR": "Z:/missing-publisher", "FANQIE_PUBLISHER_PYTHON": "Z:/missing/python.exe"}):
            try:
                gate = project_writing_gate(self.store, load_project_snapshot())
                seen["publisher_facts"] = gate.publisher_facts
            except ValueError:
                seen["error"] = True
        self.assertNotIn("error", seen)
        self.assertIsNone(seen["publisher_facts"])


if __name__ == "__main__":
    unittest.main()
