from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from pipeline.errors import NotFoundError
from pipeline.proposals import FakeProposalGenerator
from pipeline.server import create_server
from pipeline.store import now


class PipelineP0ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.server = create_server(
            port=0, db_path=Path(self.tmp.name) / "pipeline.db", quiet=True
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.tmp.cleanup()

    def get_json(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as response:
            return response.status, json.loads(response.read().decode("utf-8")), response.headers

    def test_health_reports_verified_personal_fork_and_readonly_phase(self):
        status, value, _ = self.get_json("/api/pipeline/health")
        self.assertEqual(status, 200)
        self.assertTrue(value["ok"])
        self.assertEqual(value["current_phase"], "MVP_ACCEPTED")
        self.assertFalse(value["read_only"])
        self.assertTrue(value["write_api_enabled"])
        self.assertIn("无平台动作", value["write_scope"])
        skills = value["skills"]
        self.assertEqual(skills["file_count"], 359)
        self.assertTrue(skills["personal_fork"])
        self.assertIn("非上游原版", skills["upstream_notice"])
        self.assertIn("个人定制基线", skills["label"])
        self.assertEqual(skills["integrity"], "verified")
        self.assertEqual(value["database"]["schema_version"], 16)

    def test_overview_empty_state_is_real_and_books_appear_after_store_insert(self):
        _, empty, _ = self.get_json("/api/pipeline/overview")
        self.assertEqual(empty["books"], [])
        self.assertEqual(empty["counts"]["books"], 0)
        self.assertIn("不创建示例书", empty["empty_message"])
        book_dir = Path(self.tmp.name) / "book-one"
        book_dir.mkdir()
        book = self.server.store.create_book(title="真实空书", directory=book_dir)
        _, populated, _ = self.get_json("/api/pipeline/overview")
        self.assertEqual(populated["counts"]["books"], 1)
        self.assertEqual(populated["books"][0]["id"], book["id"])
        self.assertEqual(populated["books"][0]["platform_mode"], "complete")

    def test_capabilities_marks_future_stages_planned_and_has_no_market_action(self):
        _, value, _ = self.get_json("/api/pipeline/capabilities")
        self.assertEqual(value["current_phase"], "MVP_ACCEPTED")
        states = {item["id"]: item["state"] for item in value["phases"]}
        self.assertEqual(states["P0"], "complete")
        self.assertEqual(states["P1"], "complete")
        self.assertEqual(states["P2"], "complete")
        self.assertEqual(states["P3"], "complete")
        self.assertEqual(states["P4"], "complete")
        self.assertEqual(states["P5"], "complete")
        self.assertEqual(value["features"]["market.integrate"], "later")
        self.assertEqual(value["features"]["platform.publish"], "P4")

    def test_static_shell_is_local_and_has_no_mock_actions(self):
        with urllib.request.urlopen(self.base + "/", timeout=10) as response:
            html = response.read().decode("utf-8")
            self.assertEqual(response.status, 200)
            self.assertIn("text/html", response.headers["Content-Type"])
            self.assertIn("default-src 'self'", response.headers["Content-Security-Policy"])
        self.assertIn("笔阵", html)
        self.assertIn("建立工作目录并登记", html)
        self.assertIn("发布资料", html)
        self.assertNotIn("尚未开放", html)
        self.assertNotIn("确认发布成功", html)
        for script in ("app.js", "style.css"):
            with urllib.request.urlopen(self.base + "/" + script, timeout=10) as response:
                self.assertEqual(response.status, 200)
                self.assertGreater(len(response.read()), 100)
        self.assertFalse((self.server.web_dir / "app.js").read_text(encoding="utf-8").find("mock") >= 0)

    def test_unknown_api_is_json_404_and_post_is_not_a_write_surface(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(self.base + "/api/pipeline/no-such", timeout=10)
        self.assertEqual(caught.exception.code, 404)
        self.assertEqual(json.loads(caught.exception.read())["error"], "not found")
        request = urllib.request.Request(
            self.base + "/api/pipeline/health", data=b"{}", method="POST",
            headers={"Content-Type": "application/json"},
        )
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=10)
        self.assertEqual(caught.exception.code, 403)
        self.assertEqual(json.loads(caught.exception.read())["code"], "E_AUTHORIZATION")

    def test_non_loopback_bind_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "回环地址"):
            create_server(host="0.0.0.0", port=0, db_path=Path(self.tmp.name) / "x.db")


class _PipelineServerHarness(unittest.TestCase):
    def server_kwargs(self):
        return {}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.book_dir = self.root / "book"
        self.book_dir.mkdir()
        self.server = create_server(
            port=0, db_path=self.root / "pipeline.db", quiet=True, **self.server_kwargs()
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        with urllib.request.urlopen(self.base + "/api/pipeline/bootstrap", timeout=10) as response:
            self.session = json.loads(response.read().decode("utf-8"))["session"]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.tmp.cleanup()

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=20) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def post(self, path, body, key):
        request = urllib.request.Request(
            self.base + path,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Pipeline-Session": self.session,
                "Idempotency-Key": key,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def create_book(self, key="book-key"):
        status, book = self.post(
            "/api/pipeline/books", {"title": "测试书", "directory": str(self.book_dir)}, key
        )
        self.assertEqual(status, 201, book)
        return book


class PipelineDocumentsServerTests(_PipelineServerHarness):
    def server_kwargs(self):
        return {"proposal_generator": FakeProposalGenerator()}

    def setUp(self):
        super().setUp()
        (self.book_dir / "设定").mkdir()
        (self.book_dir / "大纲").mkdir()
        (self.book_dir / "设定" / "人物卡.md").write_text(
            "# 人物卡：林舟\n姓名：林舟\n别名：小舟\n", encoding="utf-8"
        )
        (self.book_dir / "大纲" / "细纲.md").write_text(
            "# 细纲\n第1章：小舟登场\n", encoding="utf-8"
        )

    def test_documents_list_content_save_impact_restore_and_book_detail(self):
        book = self.create_book()
        book_id = book["id"]
        status, documents = self.get(f"/api/pipeline/books/{book_id}/documents")
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["path"] for item in documents], ["大纲/细纲.md", "设定/人物卡.md"]
        )
        status, document = self.get(
            f"/api/pipeline/books/{book_id}/documents/content?path="
            + urllib.parse.quote("设定/人物卡.md")
        )
        self.assertEqual(status, 200)
        self.assertEqual(document["version"], 1)
        self.assertIn("小舟", document["content"])

        new_content = "# 人物卡：林舟\n姓名：林舟\n"
        status, impact = self.post(
            f"/api/pipeline/books/{book_id}/documents/impact",
            {"path": "设定/人物卡.md", "content": new_content},
            "doc-impact-1",
        )
        self.assertEqual(status, 200, impact)
        self.assertTrue(
            any(item["path"] == "大纲/细纲.md" for item in impact["affected"]), impact
        )

        status, saved = self.post(
            f"/api/pipeline/books/{book_id}/documents/save",
            {
                "path": "设定/人物卡.md",
                "content": new_content,
                "expected_sha256": document["sha256"],
                "note": "删除别名",
            },
            "doc-save-1",
        )
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved["version"], 2)
        self.assertEqual(saved["source"], "manual")

        status, history = self.get(
            f"/api/pipeline/books/{book_id}/documents/history?path="
            + urllib.parse.quote("设定/人物卡.md")
        )
        self.assertEqual(status, 200)
        self.assertEqual([item["version"] for item in history], [2, 1])

        status, restored = self.post(
            f"/api/pipeline/books/{book_id}/documents/restore",
            {"path": "设定/人物卡.md", "version_id": history[-1]["id"], "note": "恢复初始"},
            "doc-restore-1",
        )
        self.assertEqual(status, 200, restored)
        self.assertEqual(restored["version"], 3)
        self.assertEqual(restored["source"], "restore")
        status, current = self.get(
            f"/api/pipeline/books/{book_id}/documents/content?path="
            + urllib.parse.quote("设定/人物卡.md")
        )
        self.assertEqual(current["content"], "# 人物卡：林舟\n姓名：林舟\n别名：小舟\n")

        status, detail = self.get(f"/api/pipeline/books/{book_id}")
        self.assertEqual(status, 200)
        for key in ("documents", "global_reviews", "supervisor_sessions", "book_lock", "publisher_share"):
            self.assertIn(key, detail)
        self.assertEqual(len(detail["documents"]), 2)

    def test_documents_save_conflict_on_stale_sha_and_rejects_outside_roots(self):
        book = self.create_book()
        book_id = book["id"]
        _, document = self.get(
            f"/api/pipeline/books/{book_id}/documents/content?path="
            + urllib.parse.quote("设定/人物卡.md")
        )
        status, error = self.post(
            f"/api/pipeline/books/{book_id}/documents/save",
            {"path": "设定/人物卡.md", "content": "新内容", "expected_sha256": "0" * 64},
            "doc-stale",
        )
        self.assertEqual(status, 409)
        self.assertEqual(error["code"], "E_CONFLICT")
        status, error = self.post(
            f"/api/pipeline/books/{book_id}/documents/save",
            {"path": "正文/第1章.md", "content": "不允许"},
            "doc-outside",
        )
        self.assertEqual(status, 400)
        self.assertEqual(error["code"], "E_VALIDATION")

    def test_book_detail_survives_unreadable_documents_and_uses_read_only_lock_lookup(self):
        book = self.create_book()
        book_id = book["id"]
        original_list = self.server.documents.list_documents
        original_active = self.server.book_locks.get_active

        def unreadable(book_id):
            raise OSError("unreadable document")

        def fail_active(book_id):
            raise AssertionError("book detail must not call get_active (write transaction)")

        self.server.documents.list_documents = unreadable
        self.server.book_locks.get_active = fail_active
        try:
            status, detail = self.get(f"/api/pipeline/books/{book_id}")
        finally:
            self.server.documents.list_documents = original_list
            self.server.book_locks.get_active = original_active
        self.assertEqual(status, 200)
        self.assertEqual(detail["documents"], [])
        self.assertIn("documents_error", detail)
        self.assertIn("book_lock", detail)


class PipelineReviewSupervisorServerTests(_PipelineServerHarness):
    def server_kwargs(self):
        return {"proposal_generator": FakeProposalGenerator()}

    def prepare_approved_run(self):
        book = self.create_book()
        status, draft = self.post(
            f"/api/pipeline/books/{book['id']}/proposals", {"idea": "测试想法"}, "proposal-key"
        )
        self.assertEqual(status, 201, draft)
        status, confirmed = self.post(
            f"/api/pipeline/proposals/{draft['id']}/confirm",
            {"accept_recommended": True},
            "confirm-key",
        )
        self.assertEqual(status, 200, confirmed)
        with self.server.store.transaction(immediate=True) as db:
            db.execute(
                "INSERT INTO artifact_versions(id,book_id,kind,version_digest,manifest_json,created_at)"
                " VALUES(?,?,?,?,?,?)",
                ("artifact-approved-1", book["id"], "writing", "digest-approved-1", "{}", now()),
            )
            db.execute(
                "INSERT INTO writing_runs(id,book_id,proposal_id,mode,target_chapters_json,status,"
                "artifact_version_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
                (
                    "run-approved-1", book["id"], confirmed["id"], "drafting", "[1,2,3]",
                    "approved", "artifact-approved-1", now(),
                ),
            )
        return book, confirmed

    def test_revise_route_creates_revision_run_and_is_idempotent(self):
        self.prepare_approved_run()
        status, run = self.post(
            "/api/pipeline/writing-runs/run-approved-1/revise",
            {"instructions": "第2章冲突更具体，保留第1、3章"},
            "revise-key-1",
        )
        self.assertEqual(status, 201, run)
        self.assertEqual(run["mode"], "revision")
        self.assertEqual(run["parent_run_id"], "run-approved-1")
        self.assertEqual(run["status"], "queued")
        status, replay = self.post(
            "/api/pipeline/writing-runs/run-approved-1/revise",
            {"instructions": "第2章冲突更具体，保留第1、3章"},
            "revise-key-1",
        )
        self.assertEqual(status, 201)
        self.assertEqual(replay["id"], run["id"])

    def test_continue_next_bounds_are_enforced(self):
        self.prepare_approved_run()
        status, error = self.post(
            "/api/pipeline/writing-runs/run-approved-1/continue-next",
            {"max_chapters": 4},
            "continue-too-wide",
        )
        self.assertEqual(status, 400)
        self.assertEqual(error["code"], "E_VALIDATION")
        status, error = self.post(
            "/api/pipeline/writing-runs/run-approved-1/continue-next",
            {"max_chapters": 3, "max_total_chapters": 2},
            "continue-bad-total",
        )
        self.assertEqual(status, 400)
        status, run = self.post(
            "/api/pipeline/writing-runs/run-approved-1/continue-next",
            {"max_chapters": 3, "max_total_chapters": 10},
            "continue-ok",
        )
        self.assertEqual(status, 201, run)
        self.assertEqual(run["target_chapters"], [4, 5, 6])


class PipelineReviewBundleServerTests(_PipelineServerHarness):
    def server_kwargs(self):
        return {"proposal_generator": FakeProposalGenerator()}

    def prepare_run(self, *, run_id, mode="drafting", target=(10,), status="approved",
                    started_at="2026-01-01T10:00:00+08:00",
                    finished_at="2026-01-01T10:04:00+08:00"):
        book = self.create_book()
        status_code, draft = self.post(
            f"/api/pipeline/books/{book['id']}/proposals", {"idea": "测试想法"}, f"proposal-{run_id}"
        )
        self.assertEqual(status_code, 201, draft)
        status_code, confirmed = self.post(
            f"/api/pipeline/proposals/{draft['id']}/confirm",
            {"accept_recommended": True}, f"confirm-{run_id}",
        )
        self.assertEqual(status_code, 200, confirmed)
        with self.server.store.transaction(immediate=True) as db:
            db.execute(
                "INSERT INTO writing_runs(id,book_id,proposal_id,mode,target_chapters_json,status,"
                "created_at,started_at,finished_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (run_id, book["id"], confirmed["id"], mode, json.dumps(list(target)), status,
                 started_at, started_at, finished_at),
            )
        return book, confirmed

    def add_snapshot(self, book_id, snapshot_id, reason, created_at, files):
        snapshot_dir = self.root / "snapshots" / snapshot_id
        for relative, content in files.items():
            path = snapshot_dir / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        with self.server.store.transaction(immediate=True) as db:
            db.execute(
                "INSERT INTO workspace_snapshots(id,book_id,reason,manifest_json,snapshot_dir,created_at)"
                " VALUES(?,?,?,?,?,?)",
                (snapshot_id, book_id, reason, "{}", str(snapshot_dir), created_at),
            )

    def test_approved_drafting_run_falls_back_to_after_writing_snapshot(self):
        book, _ = self.prepare_run(run_id="run-review-approved", target=(10,), status="approved")
        self.add_snapshot(
            book["id"], "snap-after-run", "after-writing:run-review-approved:approved",
            "2026-01-01T10:05:00+08:00", {"正文/第010章.md": "第十章快照正文"},
        )
        status, bundle = self.get("/api/pipeline/writing-runs/run-review-approved/review-bundle")
        self.assertEqual(status, 200)
        self.assertEqual(len(bundle["files"]), 1)
        item = bundle["files"][0]
        self.assertEqual(item["path"], "正文/第010章.md")
        self.assertEqual(item["content"], "第十章快照正文")
        self.assertTrue(item["from_snapshot"])

    def test_revision_run_gets_diff_from_prior_snapshot(self):
        book, _ = self.prepare_run(
            run_id="run-review-revision", mode="revision", target=(1,), status="awaiting_review"
        )
        (self.book_dir / "正文").mkdir(exist_ok=True)
        (self.book_dir / "正文" / "第001章.md").write_text("修改后的正文", encoding="utf-8")
        self.add_snapshot(
            book["id"], "snap-after-revision", "after-writing:run-review-revision:awaiting_review",
            "2026-01-01T10:05:00+08:00", {"正文/第001章.md": "修改后的正文"},
        )
        self.add_snapshot(
            book["id"], "snap-before-revision", "book-created",
            "2026-01-01T09:00:00+08:00", {"正文/第001章.md": "修改前的正文"},
        )
        status, bundle = self.get("/api/pipeline/writing-runs/run-review-revision/review-bundle")
        self.assertEqual(status, 200)
        self.assertEqual(len(bundle["files"]), 1)
        item = bundle["files"][0]
        self.assertEqual(item["content"], "修改后的正文")
        self.assertEqual(item["previous_content"], "修改前的正文")
        self.assertIn("diff", item)
        self.assertTrue(item["diff"])

    def test_show_all_includes_snapshot_chapters_without_duplicating_current(self):
        book, _ = self.prepare_run(run_id="run-review-all", target=(1,), status="approved")
        (self.book_dir / "正文").mkdir(exist_ok=True)
        (self.book_dir / "正文" / "第001章.md").write_text("当前第一章", encoding="utf-8")
        self.add_snapshot(
            book["id"], "snap-all", "after-writing:run-review-all:approved",
            "2026-01-01T10:05:00+08:00",
            {
                "正文/第001章.md": "快照第一章",
                "正文/第002章.md": "快照第二章",
                "正文/第003章.md": "快照第三章",
            },
        )
        status, bundle = self.get("/api/pipeline/writing-runs/run-review-all/review-bundle?all=1")
        self.assertEqual(status, 200)
        paths = [item["path"] for item in bundle["files"]]
        self.assertEqual(paths, ["正文/第001章.md", "正文/第002章.md", "正文/第003章.md"])
        by_path = {item["path"]: item for item in bundle["files"]}
        self.assertEqual(by_path["正文/第001章.md"]["content"], "当前第一章")
        self.assertNotIn("from_snapshot", by_path["正文/第001章.md"])
        self.assertTrue(by_path["正文/第002章.md"]["from_snapshot"])
        self.assertTrue(by_path["正文/第003章.md"]["from_snapshot"])


class PipelineBookCreationServerTests(_PipelineServerHarness):
    def server_kwargs(self):
        return {"proposal_generator": FakeProposalGenerator()}

    def test_create_book_with_empty_title_uses_directory_name(self):
        folder = self.root / "book-folder"
        folder.mkdir()
        status, book = self.post(
            "/api/pipeline/books", {"title": "", "directory": str(folder)}, "empty-title-book"
        )
        self.assertEqual(status, 201, book)
        self.assertEqual(book["title"], "book-folder")
        other = self.root / "other-folder"
        other.mkdir()
        status, explicit = self.post(
            "/api/pipeline/books", {"title": "明确书名", "directory": str(other)}, "explicit-title-book"
        )
        self.assertEqual(status, 201, explicit)
        self.assertEqual(explicit["title"], "明确书名")


class PipelineBookRenameServerTests(_PipelineServerHarness):
    def test_rename_title_and_folder(self):
        book = self.create_book()
        new_dir = self.book_dir.parent / "renamed-book"
        status, result = self.post(
            f"/api/pipeline/books/{book['id']}/rename",
            {"title": "新书名", "folder_name": "renamed-book"},
            "rename-title-folder",
        )
        self.assertEqual(status, 200, result)
        self.assertEqual(result["book"]["title"], "新书名")
        self.assertEqual(result["book"]["directory"], str(new_dir.resolve()))
        self.assertTrue(result["renamed"]["title"])
        self.assertTrue(result["renamed"]["folder"])
        self.assertTrue(new_dir.is_dir())
        self.assertFalse(self.book_dir.exists())
        status, replay = self.post(
            f"/api/pipeline/books/{book['id']}/rename",
            {"title": "新书名", "folder_name": "renamed-book"},
            "rename-title-folder",
        )
        self.assertEqual(status, 200, replay)
        self.assertEqual(replay, result)

    def test_rename_title_only(self):
        book = self.create_book()
        status, result = self.post(
            f"/api/pipeline/books/{book['id']}/rename",
            {"title": "只改书名"},
            "rename-title-only",
        )
        self.assertEqual(status, 200, result)
        self.assertEqual(result["book"]["title"], "只改书名")
        self.assertTrue(result["renamed"]["title"])
        self.assertFalse(result["renamed"]["folder"])
        self.assertTrue(self.book_dir.is_dir())

    def test_rename_rejects_invalid_types_and_empty_title(self):
        book = self.create_book()
        for body, key in (
            ({"title": 123}, "rename-bad-title-type"),
            ({"folder_name": 123}, "rename-bad-folder-type"),
            ({"title": ""}, "rename-empty-title"),
        ):
            status, error = self.post(
                f"/api/pipeline/books/{book['id']}/rename", body, key
            )
            self.assertEqual(status, 400, error)
            self.assertEqual(error["code"], "E_VALIDATION")

    def test_rename_folder_blocked_by_active_lock(self):
        book = self.create_book()
        self.server.book_locks.acquire(book["id"], "owner", "write")
        status, error = self.post(
            f"/api/pipeline/books/{book['id']}/rename",
            {"folder_name": "renamed-book"},
            "rename-locked",
        )
        self.assertEqual(status, 409, error)
        self.assertEqual(error["code"], "E_CONFLICT")
        self.assertTrue(self.book_dir.is_dir())


class PipelineSupervisorServerTests(_PipelineServerHarness):
    def server_kwargs(self):
        return {"proposal_generator": FakeProposalGenerator()}

    def test_supervisor_start_list_get_pause_resume_cancel(self):
        book = self.create_book()
        book_id = book["id"]
        status, session = self.post(
            f"/api/pipeline/books/{book_id}/supervisors",
            {"max_batches": 2, "max_chapters": 6, "interval_seconds": 1, "backoff_seconds": 2},
            "supervisor-start",
        )
        self.assertEqual(status, 201, session)
        self.assertEqual(session["status"], "active")
        self.assertEqual(session["max_batches"], 2)
        session_id = session["id"]
        status, sessions = self.get(f"/api/pipeline/books/{book_id}/supervisors")
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in sessions], [session_id])
        status, fetched = self.get(f"/api/pipeline/supervisors/{session_id}")
        self.assertEqual(status, 200)
        self.assertEqual(fetched["id"], session_id)
        status, paused = self.post(
            f"/api/pipeline/supervisors/{session_id}/pause", {}, "supervisor-pause"
        )
        self.assertEqual(status, 200, paused)
        self.assertEqual(paused["status"], "paused")
        status, resumed = self.post(
            f"/api/pipeline/supervisors/{session_id}/resume", {}, "supervisor-resume"
        )
        self.assertEqual(status, 200, resumed)
        self.assertEqual(resumed["status"], "active")
        status, cancelled = self.post(
            f"/api/pipeline/supervisors/{session_id}/cancel", {}, "supervisor-cancel"
        )
        self.assertEqual(status, 200, cancelled)
        self.assertEqual(cancelled["status"], "cancelled")
        status, error = self.post(
            f"/api/pipeline/supervisors/{session_id}/pause", {}, "supervisor-pause-again"
        )
        self.assertEqual(status, 409)
        self.assertEqual(error["code"], "E_CONFLICT")
        status, locks = self.get(f"/api/pipeline/books/{book_id}/locks")
        self.assertEqual(status, 200)
        self.assertIsInstance(locks, list)


class FakeLoopWritingService:
    def __init__(self):
        self.book_id = None
        self.runs = []
        self.continue_calls = []
        self.executed = threading.Event()

    def list_for_book(self, book_id):
        return [dict(run) for run in self.runs if run["book_id"] == book_id]

    def continue_next(self, run_id, *, request_id, max_chapters=3, max_total_chapters=1000):
        self.continue_calls.append(
            {
                "run_id": run_id,
                "request_id": request_id,
                "max_chapters": max_chapters,
                "max_total_chapters": max_total_chapters,
            }
        )
        run = {
            "id": "run-supervisor-next",
            "book_id": self.book_id,
            "status": "queued",
            "mode": "drafting",
            "target_chapters": [4, 5, 6],
        }
        self.runs.insert(0, run)
        return dict(run)

    def execute(self, run_id):
        self.executed.set()
        return {"status": "awaiting_gate"}

    def get(self, run_id):
        return {"id": run_id, "book_id": self.book_id, "status": "awaiting_review"}


class FakeLoopGate:
    def __init__(self):
        self.calls = []

    def evaluate(self, run_id):
        self.calls.append(run_id)
        return {"verdict": "pass"}


class PipelineSupervisorLoopServerTests(_PipelineServerHarness):
    def server_kwargs(self):
        self.fake_writing = FakeLoopWritingService()
        self.fake_gate = FakeLoopGate()
        return {
            "proposal_generator": FakeProposalGenerator(),
            "writing_service": self.fake_writing,
            "writing_gate": self.fake_gate,
        }

    def test_supervisor_loop_ticks_and_submits_started_run(self):
        book = self.create_book()
        self.fake_writing.book_id = book["id"]
        self.fake_writing.runs.append(
            {
                "id": "run-approved-loop",
                "book_id": book["id"],
                "status": "approved",
                "mode": "drafting",
                "target_chapters": [1, 2, 3],
            }
        )
        status, session = self.post(
            f"/api/pipeline/books/{book['id']}/supervisors",
            {"max_batches": 1, "max_chapters": 3, "interval_seconds": 1, "backoff_seconds": 1},
            "supervisor-loop-start",
        )
        self.assertEqual(status, 201, session)
        self.assertTrue(self.fake_writing.executed.wait(timeout=6))
        self.assertEqual(self.fake_writing.continue_calls[0]["run_id"], "run-approved-loop")
        self.assertEqual(self.fake_gate.calls, ["run-supervisor-next"])
        deadline = time.monotonic() + 5
        sessions = []
        while time.monotonic() < deadline:
            _, sessions = self.get(f"/api/pipeline/books/{book['id']}/supervisors")
            if sessions and sessions[0]["batches_started"] == 1:
                break
            time.sleep(0.05)
        self.assertEqual(sessions[0]["batches_started"], 1)


class FakeGlobalReviewService:
    def __init__(self):
        self.reviews = {}
        self.calls = []
        self.executed = threading.Event()
        self._counter = 0

    def start(self, book_id, *, request_id, instructions=""):
        self._counter += 1
        review_id = f"review-fake-{self._counter}"
        review = {
            "id": review_id,
            "book_id": book_id,
            "status": "queued",
            "instructions": instructions,
        }
        self.reviews[review_id] = review
        self.calls.append(("start", book_id, request_id, instructions))
        return dict(review)

    def get(self, review_id):
        if review_id not in self.reviews:
            raise NotFoundError(f"全局审稿不存在：{review_id}")
        return dict(self.reviews[review_id])

    def list_for_book(self, book_id):
        return [dict(review) for review in self.reviews.values() if review["book_id"] == book_id]

    def execute(self, review_id):
        self.calls.append(("execute", review_id))
        self.reviews[review_id]["status"] = "succeeded"
        self.executed.set()
        return dict(self.reviews[review_id])

    def cancel(self, review_id):
        self.calls.append(("cancel", review_id))
        self.reviews[review_id]["status"] = "cancelled"
        return dict(self.reviews[review_id])

    def to_revision(self, review_id, issue_index, *, request_id, writing_service):
        self.calls.append(("to_revision", review_id, issue_index, request_id))
        return {"id": "run-revision-fake", "status": "queued", "parent_run_id": "run-parent"}


class PipelineGlobalReviewServerTests(_PipelineServerHarness):
    def server_kwargs(self):
        self.fake_review = FakeGlobalReviewService()
        return {
            "proposal_generator": FakeProposalGenerator(),
            "global_review_service": self.fake_review,
        }

    def test_global_review_start_list_get_cancel_execute_and_to_revision(self):
        book = self.create_book()
        book_id = book["id"]
        status, first = self.post(
            f"/api/pipeline/books/{book_id}/global-reviews",
            {"instructions": "重点看中段节奏"},
            "review-start-1",
        )
        self.assertEqual(status, 201, first)
        self.assertEqual(first["status"], "queued")
        status, cancelled = self.post(
            f"/api/pipeline/global-reviews/{first['id']}/cancel", {}, "review-cancel-1"
        )
        self.assertEqual(status, 200, cancelled)
        self.assertEqual(cancelled["status"], "cancelled")

        status, second = self.post(
            f"/api/pipeline/books/{book_id}/global-reviews", {}, "review-start-2"
        )
        self.assertEqual(status, 201, second)
        status, reviews = self.get(f"/api/pipeline/books/{book_id}/global-reviews")
        self.assertEqual(status, 200)
        self.assertEqual(len(reviews), 2)
        status, fetched = self.get(f"/api/pipeline/global-reviews/{second['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(fetched["id"], second["id"])

        status, accepted = self.post(
            f"/api/pipeline/global-reviews/{second['id']}/execute", {}, "review-execute-1"
        )
        self.assertEqual(status, 202, accepted)
        self.assertEqual(accepted, {"id": second["id"], "accepted": True, "state": "queued"})
        self.assertTrue(self.fake_review.executed.wait(timeout=5))
        deadline = time.monotonic() + 5
        current = None
        while time.monotonic() < deadline:
            _, current = self.get(f"/api/pipeline/global-reviews/{second['id']}")
            if current["status"] == "succeeded":
                break
            time.sleep(0.02)
        self.assertEqual(current["status"], "succeeded")
        status, error = self.post(
            f"/api/pipeline/global-reviews/{second['id']}/execute", {}, "review-execute-2"
        )
        self.assertEqual(status, 409)
        self.assertEqual(error["code"], "E_CONFLICT")
        status, revision = self.post(
            f"/api/pipeline/global-reviews/{second['id']}/to-revision",
            {"issue_index": 0},
            "review-to-revision-1",
        )
        self.assertEqual(status, 201, revision)
        self.assertEqual(revision["id"], "run-revision-fake")
        self.assertIn(("to_revision", second["id"], 0, "review-to-revision-1"), self.fake_review.calls)


class FakePublisherBridge:
    def __init__(self):
        self.gateway = None
        self.calls = []

    def current_book_share(self, book_id):
        self.calls.append(("share", book_id))
        return {"book_id": book_id, "gate": {"approved_chapters": [1, 2, 3]}}


class FakePublisherInstaller:
    def status(self):
        return {"installed": True, "version": "test-1", "target_dir": "C:/fake-publisher"}


class FakePublisherRuntime:
    def __init__(self, running=True, stop_result=None):
        self.running = running
        self.stop_result = stop_result or {
            "stopped": True,
            "pid": 4321,
            "detail": "已停止发布器",
        }
        self.stop_calls = 0

    def read(self):
        return {"pid": 4321, "port": 8770}

    def is_running(self):
        return self.running

    def stop(self):
        self.stop_calls += 1
        if self.stop_result.get("stopped"):
            self.running = False
        return dict(self.stop_result)


class FakeSetupManager:
    def __init__(self):
        self.calls = []

    def start(self, action, *, request_id, params=None):
        self.calls.append({"action": action, "request_id": request_id, "params": params})
        return {"id": "setup-fake-1", "action": action, "state": "queued", "params": params}


class FakeMarketWorkbench:
    def __init__(self):
        self.calls = []
        self.jobs = [{"id": 1, "kind": "market", "status": "done"}]

    def list_reports(self, kind):
        self.calls.append(("list_reports", kind))
        return [{"id": "report-1", "kind": kind, "title": "测试报告"}]

    def list_jobs(self, kind=None, limit=20):
        self.calls.append(("list_jobs", kind, limit))
        return list(self.jobs)[:limit]

    def profiles(self):
        self.calls.append(("profiles",))
        return [{"key": "original-market"}]

    def resources(self, workers=2, mode="http"):
        self.calls.append(("resources", workers, mode))
        return {"snapshot": {}, "ready": True, "reasons": []}

    def get_job(self, job_id):
        self.calls.append(("get_job", job_id))
        return {"id": int(job_id), "kind": "market", "status": "done"}

    def start_job(
        self,
        kind,
        *,
        request_id,
        date=None,
        profile=None,
        collector_mode="http",
        rank_workers=2,
        analysis_depth="fast",
    ):
        self.calls.append(
            (
                "start_job",
                kind,
                request_id,
                date,
                profile,
                collector_mode,
                rank_workers,
                analysis_depth,
            )
        )
        return {"id": 7, "kind": kind, "status": "queued", "request_id": request_id}

    def cancel_job(self, job_id):
        self.calls.append(("cancel_job", job_id))
        return {"id": int(job_id), "status": "cancelled"}


class FakeEnvironmentService:
    def __init__(self, runtime, installer):
        self.publisher_runtime = runtime
        self.publisher_installer = installer
        self.publisher_dir = Path("C:/fake-publisher")
        self.actions = {}

    def readiness(self, snapshot):
        return {
            "core_ready": True,
            "platform_ready": False,
            "message": "测试环境",
            "components": [],
            "actions": {},
            "model_config": {},
            "modules": [],
        }


class PipelinePublisherSetupServerTests(_PipelineServerHarness):
    def server_kwargs(self):
        self.bridge = FakePublisherBridge()
        self.installer = FakePublisherInstaller()
        self.runtime = FakePublisherRuntime()
        self.setup_manager = FakeSetupManager()
        return {
            "proposal_generator": FakeProposalGenerator(),
            "publication_bridge": self.bridge,
            "publisher_installer": self.installer,
            "publisher_runtime": self.runtime,
            "setup_manager": self.setup_manager,
        }

    def test_publisher_share_and_setup_status(self):
        book = self.create_book()
        status, share = self.get(f"/api/pipeline/books/{book['id']}/publisher/share")
        self.assertEqual(status, 200)
        self.assertEqual(share["book_id"], book["id"])
        status, setup = self.get(f"/api/pipeline/books/{book['id']}/publisher/setup")
        self.assertEqual(status, 200)
        self.assertTrue(setup["installer"]["installed"])
        self.assertEqual(setup["runtime"]["pid"], 4321)
        self.assertTrue(setup["running"])

    def test_setup_actions_pass_params_and_resolve_book_dir(self):
        book = self.create_book()
        status, job = self.post(
            "/api/pipeline/setup/actions",
            {"action": "start_publisher_service", "params": {"book_id": book["id"]}},
            "setup-start-publisher",
        )
        self.assertEqual(status, 202, job)
        self.assertEqual(self.setup_manager.calls[-1]["params"]["book_dir"], book["directory"])
        target = str(self.root / "publisher-target")
        status, job = self.post(
            "/api/pipeline/setup/actions",
            {"action": "download_publisher", "params": {"target_dir": target}},
            "setup-download-publisher",
        )
        self.assertEqual(status, 202, job)
        self.assertEqual(self.setup_manager.calls[-1]["params"]["target_dir"], target)
        status, job = self.post(
            "/api/pipeline/setup/actions",
            {"action": "install_node", "params": "not-a-dict"},
            "setup-install-node",
        )
        self.assertEqual(status, 202, job)
        self.assertEqual(self.setup_manager.calls[-1]["params"], {})


class PipelineSettingsServerTests(_PipelineServerHarness):
    def server_kwargs(self):
        self.installer = FakePublisherInstaller()
        self.runtime = FakePublisherRuntime()
        self.setup_manager = FakeSetupManager()
        return {
            "proposal_generator": FakeProposalGenerator(),
            "publisher_installer": self.installer,
            "publisher_runtime": self.runtime,
            "setup_manager": self.setup_manager,
        }

    def test_get_settings_reports_publisher_state(self):
        status, settings = self.get("/api/pipeline/settings")
        self.assertEqual(status, 200)
        self.assertEqual(
            settings,
            {
                "publisher_enabled": False,
                "publisher_running": True,
                "publisher_installed": True,
            },
        )

    def test_enable_without_book_saves_setting_and_asks_for_book(self):
        status, result = self.post(
            "/api/pipeline/settings/publisher", {"enabled": True}, "settings-enable-no-book"
        )
        self.assertEqual(status, 200, result)
        self.assertTrue(result["publisher_enabled"])
        self.assertTrue(result["needs_book"])
        self.assertIn("请先在书桌选择当前书", result["message"])
        self.assertEqual(self.setup_manager.calls, [])
        _, settings = self.get("/api/pipeline/settings")
        self.assertTrue(settings["publisher_enabled"])

    def test_enable_with_book_starts_publisher_setup_job(self):
        book = self.create_book()
        status, result = self.post(
            "/api/pipeline/settings/publisher",
            {"enabled": True, "book_id": book["id"], "book_dir": book["directory"]},
            "settings-enable-with-book",
        )
        self.assertEqual(status, 200, result)
        self.assertTrue(result["publisher_enabled"])
        self.assertFalse(result["needs_book"])
        self.assertEqual(result["job"]["action"], "start_publisher_service")
        self.assertEqual(
            self.setup_manager.calls[-1],
            {
                "action": "start_publisher_service",
                "request_id": "settings-enable-with-book",
                "params": {"book_id": book["id"], "book_dir": book["directory"]},
            },
        )

    def test_enable_is_idempotent_for_same_key(self):
        book = self.create_book()
        body = {"enabled": True, "book_id": book["id"], "book_dir": book["directory"]}
        first = self.post("/api/pipeline/settings/publisher", body, "settings-enable-idem")
        second = self.post("/api/pipeline/settings/publisher", body, "settings-enable-idem")
        self.assertEqual(first, second)
        self.assertEqual(len(self.setup_manager.calls), 1)

    def test_disable_stops_runtime_and_saves_false(self):
        self.post(
            "/api/pipeline/settings/publisher", {"enabled": True}, "settings-enable-before-disable"
        )
        status, result = self.post(
            "/api/pipeline/settings/publisher", {"enabled": False}, "settings-disable"
        )
        self.assertEqual(status, 200, result)
        self.assertFalse(result["publisher_enabled"])
        self.assertTrue(result["stop"]["stopped"])
        self.assertEqual(self.runtime.stop_calls, 1)
        _, settings = self.get("/api/pipeline/settings")
        self.assertFalse(settings["publisher_enabled"])

    def test_active_publisher_operation_blocks_disable(self):
        book = self.create_book()
        self.post(
            "/api/pipeline/settings/publisher", {"enabled": True}, "settings-enable-active"
        )
        with self.server.store.transaction(immediate=True) as db:
            db.execute(
                "INSERT INTO publisher_operations(id,book_id,operation,idempotency_key,"
                "request_json,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                (
                    "op-active",
                    book["id"],
                    "publish_batch",
                    "idem-active",
                    "{}",
                    "RUNNING",
                    now(),
                    now(),
                ),
            )
        status, error = self.post(
            "/api/pipeline/settings/publisher", {"enabled": False}, "settings-disable-active"
        )
        self.assertEqual(status, 409, error)
        self.assertEqual(error["code"], "E_CONFLICT")
        self.assertIn("进行中的平台任务", error["error"])
        self.assertEqual(self.runtime.stop_calls, 0)
        _, settings = self.get("/api/pipeline/settings")
        self.assertTrue(settings["publisher_enabled"])

    def test_stop_failure_does_not_save_false(self):
        self.runtime.stop_result = {
            "stopped": False,
            "pid": 4321,
            "detail": "未终止进程：无法读取 PID 命令行，未终止进程",
        }
        self.post(
            "/api/pipeline/settings/publisher", {"enabled": True}, "settings-enable-stop-fail"
        )
        status, error = self.post(
            "/api/pipeline/settings/publisher", {"enabled": False}, "settings-disable-stop-fail"
        )
        self.assertEqual(status, 409, error)
        self.assertEqual(error["code"], "E_CONFLICT")
        _, settings = self.get("/api/pipeline/settings")
        self.assertTrue(settings["publisher_enabled"])

    def test_stop_noop_without_running_publisher_saves_false(self):
        self.runtime.stop_result = {
            "stopped": False,
            "pid": None,
            "detail": "没有运行中的发布器",
        }
        self.post(
            "/api/pipeline/settings/publisher", {"enabled": True}, "settings-enable-stop-noop"
        )
        status, result = self.post(
            "/api/pipeline/settings/publisher", {"enabled": False}, "settings-disable-stop-noop"
        )
        self.assertEqual(status, 200, result)
        self.assertFalse(result["publisher_enabled"])
        self.assertFalse(result["stop"]["stopped"])
        _, settings = self.get("/api/pipeline/settings")
        self.assertFalse(settings["publisher_enabled"])

    def test_enabled_must_be_bool(self):
        status, error = self.post(
            "/api/pipeline/settings/publisher", {"enabled": "yes"}, "settings-invalid-enabled"
        )
        self.assertEqual(status, 400, error)
        self.assertEqual(error["code"], "E_VALIDATION")


class PipelineReadinessServerTests(_PipelineServerHarness):
    def server_kwargs(self):
        self.runtime = FakePublisherRuntime()
        self.installer = FakePublisherInstaller()
        self.environment = FakeEnvironmentService(self.runtime, self.installer)
        return {
            "proposal_generator": FakeProposalGenerator(),
            "environment_service": self.environment,
        }

    def test_readiness_includes_publisher_enabled_and_assembly_note(self):
        status, readiness = self.get("/api/pipeline/setup/readiness")
        self.assertEqual(status, 200)
        self.assertFalse(readiness["publisher_enabled"])
        self.assertFalse(readiness["publisher_assembly"]["enabled"])
        self.assertIn("关闭时一键启动只处理写作环境", readiness["publisher_assembly"]["note"])
        self.post("/api/pipeline/settings/publisher", {"enabled": True}, "readiness-enable")
        status, readiness = self.get("/api/pipeline/setup/readiness")
        self.assertTrue(readiness["publisher_enabled"])
        self.assertTrue(readiness["publisher_assembly"]["enabled"])


class PipelineMarketWorkbenchServerTests(_PipelineServerHarness):
    def server_kwargs(self):
        self.market = FakeMarketWorkbench()
        return {
            "proposal_generator": FakeProposalGenerator(),
            "market_workbench_service": self.market,
        }

    def test_workbench_get_market_and_platform(self):
        status, data = self.get("/api/pipeline/market/workbench?kind=market")
        self.assertEqual(status, 200)
        self.assertEqual(data["kind"], "market")
        self.assertEqual(data["reports"][0]["kind"], "market")
        self.assertEqual(data["jobs"], self.market.jobs)
        self.assertEqual(data["profiles"], [{"key": "original-market"}])
        self.assertIsNone(data["resources"])
        self.assertIn(("list_jobs", "market", 20), self.market.calls)
        status, data = self.get("/api/pipeline/market/workbench?kind=platform")
        self.assertEqual(status, 200)
        self.assertEqual(data["kind"], "platform")
        self.assertEqual(data["resources"], {"snapshot": {}, "ready": True, "reasons": []})
        self.assertIn(("resources", 2, "http"), self.market.calls)

    def test_workbench_rejects_invalid_kind(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(
                self.base + "/api/pipeline/market/workbench?kind=bad", timeout=10
            )
        self.assertEqual(caught.exception.code, 400)

    def test_job_get_resources_and_cancel(self):
        status, job = self.get("/api/pipeline/market/jobs/7")
        self.assertEqual(status, 200)
        self.assertEqual(job["id"], 7)
        self.assertIn(("get_job", "7"), self.market.calls)
        status, resources = self.get("/api/pipeline/market/resources?workers=4&mode=headed")
        self.assertEqual(status, 200)
        self.assertTrue(resources["ready"])
        self.assertIn(("resources", 4, "headed"), self.market.calls)
        status, cancelled = self.post(
            "/api/pipeline/market/jobs/7/cancel", {}, "market-cancel-1"
        )
        self.assertEqual(status, 200)
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertIn(("cancel_job", "7"), self.market.calls)

    def test_resources_rejects_invalid_workers_and_mode(self):
        for query in ("workers=3", "workers=abc", "mode=bad"):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(
                    self.base + "/api/pipeline/market/resources?" + query, timeout=10
                )
            self.assertEqual(caught.exception.code, 400, query)

    def test_start_job_passes_options_and_returns_201(self):
        status, job = self.post(
            "/api/pipeline/market/jobs",
            {
                "kind": "platform",
                "date": "2026-01",
                "profile": "fanqie-long",
                "collector_mode": "headed",
                "rank_workers": 4,
                "analysis_depth": "deep",
            },
            "market-job-1",
        )
        self.assertEqual(status, 201, job)
        self.assertEqual(job["id"], 7)
        call = [item for item in self.market.calls if item[0] == "start_job"][-1]
        self.assertEqual(call[1], "platform")
        self.assertEqual(call[2], "market-job-1")
        self.assertEqual(call[3:], ("2026-01", "fanqie-long", "headed", 4, "deep"))

    def test_generate_uses_native_start_job_without_8642_proxy(self):
        status, result = self.post(
            "/api/pipeline/market/generate", {}, "market-generate-1"
        )
        self.assertEqual(status, 202, result)
        self.assertEqual(result, {"ok": True, "job_id": 7})
        call = [item for item in self.market.calls if item[0] == "start_job"][-1]
        self.assertEqual(call[1], "market")
        self.assertEqual(call[2], "market-generate-1")

    def test_legacy_state_reads_native_jobs(self):
        status, state = self.get("/api/pipeline/market/legacy-state")
        self.assertEqual(status, 200)
        self.assertTrue(state["available"])
        self.assertEqual(state["jobs"], self.market.jobs)
        self.assertIn(("list_jobs", None, 10), self.market.calls)


class PipelineObservabilityServerTests(_PipelineServerHarness):
    def server_kwargs(self):
        return {"proposal_generator": FakeProposalGenerator()}

    def test_request_id_logs_filters_and_metrics_performance(self):
        with urllib.request.urlopen(self.base + "/api/pipeline/health?secret=abc", timeout=10) as response:
            request_id = response.headers.get("X-Request-ID")
            self.assertTrue(request_id)
            self.assertEqual(len(request_id), 16)
        status, logs = self.get("/api/pipeline/logs?event=http.request&limit=50")
        self.assertEqual(status, 200)
        self.assertTrue(logs["items"])
        self.assertTrue(all(item["event"] == "http.request" for item in logs["items"]))
        self.assertTrue(any(item["route"] == "/api/pipeline/health" for item in logs["items"]))
        self.assertNotIn("secret=abc", json.dumps(logs))
        status, errors = self.get("/api/pipeline/logs?level=ERROR&limit=50")
        self.assertEqual(status, 200)
        self.assertTrue(all(item["level"] == "ERROR" for item in errors["items"]))
        status, limited = self.get("/api/pipeline/logs?limit=0")
        self.assertEqual(status, 200)
        self.assertLessEqual(len(limited["items"]), 1)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(self.base + "/api/pipeline/logs?limit=abc", timeout=10)
        self.assertEqual(caught.exception.code, 400)
        status, metrics = self.get("/api/pipeline/metrics")
        self.assertEqual(status, 200)
        names = {row["name"] for row in metrics["performance"]}
        self.assertIn("http.request", names)
        self.assertIn("setup", metrics)
        self.assertIn("global_reviews", metrics)
        self.assertIn("supervisor", metrics)

    def test_http_error_is_logged_without_exception_body(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(self.base + "/api/pipeline/books/missing", timeout=10)
        self.assertEqual(caught.exception.code, 404)
        status, logs = self.get("/api/pipeline/logs?event=http.error&limit=50")
        self.assertEqual(status, 200)
        self.assertTrue(any(item["code"] == "E_NOT_FOUND" for item in logs["items"]))
        self.assertTrue(all("error" not in item for item in logs["items"]))


class PipelineSupervisorPerfTests(unittest.TestCase):
    def test_supervisor_tick_perf_skipped_when_no_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = create_server(
                port=0, db_path=Path(tmp) / "pipeline.db", quiet=True
            )
            try:
                server._supervisor_stop.set()
                server._supervisor_thread.join(timeout=2)
                calls = []

                class FakePerf:
                    def record(self, name, duration_ms, **kwargs):
                        calls.append((name, kwargs))

                server.perf = FakePerf()
                server._record_supervisor_tick(
                    {"checked": 0, "started": [], "completed": [], "errors": []},
                    time.perf_counter(),
                )
                self.assertEqual(calls, [])
                server._record_supervisor_tick(
                    {"checked": 1, "started": [], "completed": [], "errors": []},
                    time.perf_counter(),
                )
                self.assertEqual(calls[0][0], "supervisor.tick")
                self.assertEqual(calls[0][1]["metadata"]["checked"], 1)
            finally:
                server.server_close()


class PipelineRemoteBookDetailTests(unittest.TestCase):
    def setUp(self):
        from pipeline.remote_access import HOST, DeskMembership, RemoteAccessPolicy
        from pipeline.remote_server import GuestServer

        class TestIdentity:
            owner = "fixture"
            membership = DeskMembership({"emails": ["a@example.test", "b@example.test"]})

            def enabled(self):
                return True

            def verify(self, token):
                identities = {
                    "fixture-assertion": ("a@example.test", "first"),
                    "other": ("b@example.test", "second"),
                    "changed": ("a@example.test", "new-subject"),
                    "reused": ("b@example.test", "first"),
                    "outsider": ("outside@example.test", "third"),
                }
                email, sub = identities[token]
                return {"type": "app", "email": email, "sub": sub, "iat": 1, "exp": 4102444800}

        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        policy = RemoteAccessPolicy(self.root)
        policy.books.mkdir()
        self.server = GuestServer(("127.0.0.1", 0), policy, TestIdentity())
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.headers = {"Host": HOST, "Cf-Access-Jwt-Assertion": "fixture-assertion", "Origin": "https://" + HOST}
        self.headers["X-Pipeline-Session"] = self.request("bootstrap")["session"]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.tmp.cleanup()

    def request(self, path, payload=None, *, key="fixture", headers=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(self.base + "/api/pipeline/" + path, data=data,
            headers={**(self.headers if headers is None else headers), "Content-Type": "application/json",
                     "Idempotency-Key": key})
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.load(response)

    def test_identity_required_for_pages_and_api(self):
        for path in ("/", "/guest.js", "/api/pipeline/bootstrap", "/api/pipeline/overview"):
            for method in ("HEAD", "GET"):
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(urllib.request.Request(self.base + path, method=method), timeout=10)
                self.assertEqual(caught.exception.code, 401)
        for headers in ({**self.headers, "Origin": "https://other.invalid"},
                        {**self.headers, "X-Pipeline-Session": "invalid"}):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                self.request("books", {"title": "拒绝"}, headers=headers)
            self.assertEqual(caught.exception.code, 403)
        self.assertEqual(self.server.store.list_books(), [])

    def test_guest_login_recovery_is_html_only_on_home(self):
        from pipeline.remote_access import HOST

        for path in ("/", "/?returnTo=https://example.invalid", "/api/pipeline/bootstrap", "/guest.js"):
            req = urllib.request.Request(self.base + path, headers={"Host": HOST, "Accept": "text/html"})
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(req, timeout=10)
            error = caught.exception
            self.assertEqual(error.code, 401)
            self.assertIsNone(error.headers.get("Location"))
            self.assertEqual(error.headers["Cache-Control"], "no-store")
            body = error.read().decode()
            self.assertNotIn("example.invalid", body)
            if path.split("?")[0] == "/":
                self.assertEqual(error.headers.get_content_type(), "text/html")
                self.assertIn("/cdn-cgi/access/logout?returnTo=https%3A%2F%2F" + HOST + "%2F", body)
                self.assertIn("重新登录", body)
            else:
                self.assertEqual(error.headers.get_content_type(), "application/json")
                self.assertIn("error", json.loads(body))

    def test_guest_key_outage_offers_retry_not_logout(self):
        from unittest.mock import patch

        from pipeline.remote_access import AccessKeysUnavailable

        with patch.object(self.server.api.jobs.identity, "verify", side_effect=AccessKeysUnavailable):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(urllib.request.Request(self.base + "/", headers=self.headers), timeout=10)
            self.assertEqual(caught.exception.code, 503)
            body = caught.exception.read().decode()
            self.assertIn("重试", body)
            self.assertNotIn("logout", body)

    def test_cloudflare_members_share_books_but_not_sessions(self):
        from pipeline.remote_access import DeskMembership

        self.server.api.jobs.identity.membership = DeskMembership(
            {"membership": "cloudflare_access", "blocked_emails": ["b@example.test"]}
        )
        self.headers["X-Pipeline-Session"] = self.request("bootstrap")["session"]
        book = self.request("books", {"title": "共享书稿"})
        third = {**self.headers, "Cf-Access-Jwt-Assertion": "outsider"}
        self.assertIn(book, self.request("overview", headers=third)["books"])
        with self.assertRaises(urllib.error.HTTPError) as mixed:
            self.request("books", {"title": "错误会话"}, headers=third)
        self.assertEqual(mixed.exception.code, 403)
        third["X-Pipeline-Session"] = self.request("bootstrap", headers=third)["session"]
        new_book = self.request("books", {"title": "新成员的书"}, headers=third)
        self.assertIn(new_book, self.request("overview")["books"])
        with self.assertRaises(urllib.error.HTTPError) as blocked:
            self.request("overview", headers={**self.headers, "Cf-Access-Jwt-Assertion": "other"})
        self.assertEqual(blocked.exception.code, 401)

    def test_shared_desk_separate_sessions_and_request_keys(self):
        other = {**self.headers, "Cf-Access-Jwt-Assertion": "other"}
        book = self.request("books", {"title": "共享稿"})
        self.assertIn(book, self.request("overview", headers=other)["books"])
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request("books", {"title": "错误会话"}, headers=other)
        self.assertEqual(caught.exception.code, 403)
        info = self.request("bootstrap", headers=other)
        self.assertTrue(info["shared"])
        other["X-Pipeline-Session"] = info["session"]
        second = self.request("books", {"title": "第二本"}, headers=other)
        self.assertIn(second, self.request("overview")["books"])
        self.assertEqual(second, self.request("books", {"title": "第二本"}, headers=other))
        with self.server.store.transaction() as db:
            self.assertEqual(tuple(db.execute(
                "SELECT count(*),count(DISTINCT actor) FROM guest_activity WHERE operation='books'"
            ).fetchone()), (2, 2))
        for token in ("changed", "outsider", "reused"):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                self.request("bootstrap", headers={**other, "Cf-Access-Jwt-Assertion": token})
            self.assertEqual(caught.exception.code, 401)

    def test_member_can_edit_and_export_shared_book_and_stale_save_conflicts(self):
        import io
        import zipfile

        book = self.request("books", {"title": "共同创作"})
        path = "books/" + book["id"]
        folder = self.root / path / "设定"
        folder.mkdir(exist_ok=True)
        (folder / "人物.md").write_text("初稿", encoding="utf-8")
        doc = self.request(path)["documents"][0]
        other = {**self.headers, "Cf-Access-Jwt-Assertion": "other"}
        other["X-Pipeline-Session"] = self.request("bootstrap", headers=other)["session"]
        edit = {"path": doc["path"], "expected_sha256": doc["sha256"], "content": "第二人修改"}
        saved = self.request(path + "/documents/save", edit, key="save", headers=other)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request(path + "/documents/save", {**edit, "content": "旧稿覆盖"}, key="save")
        self.assertEqual(caught.exception.code, 409)
        latest = self.request(path)
        self.assertEqual(latest["documents"][0]["sha256"], saved["sha256"])
        url = self.base + "/api/pipeline/" + path + "/export?version=" + latest["version"]
        with (
            urllib.request.urlopen(urllib.request.Request(url, headers=other), timeout=10) as response,
            zipfile.ZipFile(io.BytesIO(response.read())) as archive,
        ):
            self.assertEqual(archive.read(doc["path"]).decode("utf-8-sig").strip(), edit["content"])

    def test_opening_is_durable_before_generation_and_progress_is_lightweight(self):
        from unittest.mock import patch

        book = self.request("books", {"title": "测试开书", "idea": "第一次输入"})
        path = "books/" + book["id"]
        meta = self.root / path / "开书信息.json"
        self.assertEqual(json.loads(meta.read_text(encoding="utf-8"))["idea"], "第一次输入")
        draft = {"proposal_id": "", "idea": "保存草稿", "answers": [], "instruction": ""}
        self.request(path + "/opening", draft, key="autosave")
        self.assertEqual(self.request(path)["opening"]["idea"], "保存草稿")
        self.assertEqual(json.loads(meta.read_text(encoding="utf-8"))["idea"], "保存草稿")
        with patch("pipeline.remote_api.manuscript", side_effect=AssertionError):
            self.assertIsNone(self.request(path + "/progress")["job"])
        self.assertNotIn("directory", json.loads(meta.read_text(encoding="utf-8")))

    def test_manual_proposal_edit_creates_validated_draft_version(self):
        from pipeline.proposals import ProposalService

        book = self.request("books", {"title": "直接修改"})
        proposals = ProposalService(self.server.store, FakeProposalGenerator())
        original = proposals.generate(book["id"], idea="试写", request_id="fixture-proposal")
        path = "proposals/" + original["id"] + "/edit"
        change = {"field": "style.pov", "value": "改成第一人称"}
        result = self.request(path, change, key="edit")
        self.assertEqual(result["draft"]["style"]["pov"], change["value"])
        self.assertEqual(result["version"], original["version"] + 1)
        self.assertEqual(proposals.get(original["id"])["payload"], original["payload"])
        with self.assertRaises(urllib.error.HTTPError) as stale:
            self.request(path, change, key="old")
        self.assertEqual(stale.exception.code, 409)

    def test_guest_book_detail_strips_sensitive_sections(self):
        book = self.request("books", {"title": "远程书"})
        self.assertEqual(book, self.request("books", {"title": "远程书"}))
        self.assertEqual(len(self.server.store.list_books()), 1)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request("books", {"title": "同键不同内容"})
        self.assertEqual(caught.exception.code, 409)
        path = "books/" + book["id"]
        detail = self.request(path)
        self.assertEqual(set(detail["book"]), {"id", "title"})
        self.assertIn("documents", detail)
        for key in ("book_lock", "publisher_share", "release_profile", "global_reviews", "supervisor_sessions"):
            self.assertNotIn(key, detail)
        for route, body in [(path + "/rename", {"title": "test"}), ("books", {"title": "test", "publish_enabled": True}),
                            (path + "/proposals", {"idea": "test", "use_market_reference": True}),
                            ("settings", None), ("market/workbench", None), ("market/jobs", {}),
                            ("setup/readiness", None), (path + "/locks", None)]:
            with self.assertRaises(urllib.error.HTTPError) as caught:
                self.request(route, body)
            self.assertEqual(caught.exception.code, 403, route)
        self.assertEqual(self.server.store.get_book(book["id"])["title"], "远程书")

if __name__ == "__main__":
    unittest.main()
