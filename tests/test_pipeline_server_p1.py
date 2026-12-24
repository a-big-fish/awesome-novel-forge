from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from pipeline.proposals import FakeProposalGenerator
from pipeline.server import create_server


class PipelineP1ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base_path = Path(self.tmp.name)
        self.book_dir = self.base_path / "newbook"
        self.book_dir.mkdir()
        self.generator = FakeProposalGenerator()
        self.server = create_server(
            port=0,
            db_path=self.base_path / "pipeline.db",
            quiet=True,
            proposal_generator=self.generator,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.session = self.get("/api/pipeline/bootstrap")[1]["session"]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.tmp.cleanup()

    def get(self, path, headers=None):
        request = urllib.request.Request(self.base + path, headers=headers or {})
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def post(self, path, body, key, *, auth=True, origin=None):
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["X-Pipeline-Session"] = self.session
        if key is not None:
            headers["Idempotency-Key"] = key
        if origin:
            headers["Origin"] = origin
        request = urllib.request.Request(
            self.base + path,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def create_book(self, key="book-key-1"):
        return self.post("/api/pipeline/books", {"title": "新书验收", "directory": str(self.book_dir)}, key)

    def generate(self, book_id, key="proposal-key-1"):
        return self.post(
            f"/api/pipeline/books/{book_id}/proposals", {"idea": "女主在失去旧身份后主动重建生活"}, key
        )

    def test_writes_require_session_idempotency_and_same_origin(self):
        status, error = self.post("/api/pipeline/books", {"title": "x", "directory": str(self.book_dir)}, "k1", auth=False)
        self.assertEqual(status, 403)
        self.assertEqual(error["code"], "E_AUTHORIZATION")
        status, error = self.post("/api/pipeline/books", {"title": "x", "directory": str(self.book_dir)}, None)
        self.assertEqual(status, 400)
        status, error = self.post(
            "/api/pipeline/books", {"title": "x", "directory": str(self.book_dir)}, "k-origin", origin="http://evil.example"
        )
        self.assertEqual(status, 403)
        status, error = self.post(
            "/api/pipeline/books", {"title": "x", "directory": str(self.book_dir)}, "k-same-origin", origin=self.base
        )
        self.assertEqual(status, 201, error)

    def test_book_registration_requires_real_absolute_directory_and_is_idempotent(self):
        status, error = self.post("/api/pipeline/books", {"title": "x", "directory": str(self.base_path / "missing")}, "bad-dir")
        self.assertEqual(status, 400)
        status, book = self.create_book()
        self.assertEqual(status, 201)
        self.assertEqual(book["platform_mode"], "complete")
        status2, replay = self.create_book()
        self.assertEqual(status2, 200)
        self.assertEqual(replay["id"], book["id"])
        self.assertEqual(len(self.server.store.list_books()), 1)
        status3, conflict = self.post(
            "/api/pipeline/books", {"title": "另一个", "directory": str(self.book_dir)}, "book-key-1"
        )
        self.assertEqual(status3, 409)
        self.assertEqual(conflict["code"], "E_CONFLICT")
        status4, bad_rel = self.post("/api/pipeline/books", {"title": "x", "directory": "relative/path"}, "rel-dir")
        self.assertEqual(status4, 400)

    def test_proposal_flow_answer_and_confirm_without_market_dependency(self):
        _, book = self.create_book()
        status, draft = self.generate(book["id"])
        self.assertEqual(status, 201, draft)
        self.assertEqual(draft["status"], "draft")
        self.assertIsNone(draft["market_intel_ref"])
        self.assertEqual(len(self.generator.calls), 1)
        # 同键重放不再次调用生成器。
        status, replay = self.generate(book["id"])
        self.assertEqual(status, 201)
        self.assertEqual(replay["id"], draft["id"])
        self.assertEqual(len(self.generator.calls), 1)
        status, answered = self.post(
            f"/api/pipeline/proposals/{draft['id']}/answers",
            {"answers": [{"question_id": "pov", "answer": "第一人称"}]},
            "answer-key-1",
        )
        self.assertEqual(status, 200, answered)
        self.assertEqual(answered["version"], 2)
        self.assertEqual(answered["payload"]["answers"][0]["answer"], "第一人称")
        status, confirmed = self.post(
            f"/api/pipeline/proposals/{answered['id']}/confirm",
            {"accept_recommended": True},
            "confirm-key-1",
        )
        self.assertEqual(status, 200, confirmed)
        self.assertEqual(confirmed["status"], "confirmed")
        answers = {a["question_id"]: a["answer"] for a in confirmed["payload"]["answers"]}
        self.assertEqual(answers["pov"], "第一人称")
        self.assertEqual(answers["tone"], "克制但有张力")
        _, detail = self.get(f"/api/pipeline/books/{book['id']}")
        self.assertEqual(detail["latest_proposal"]["id"], confirmed["id"])
        _, overview = self.get("/api/pipeline/overview")
        self.assertEqual(overview["counts"]["books"], 1)
        self.assertEqual(overview["counts"]["proposals"], 2)
        events = self.server.store.list_events(book_id=book["id"])
        self.assertEqual(events[-1]["kind"], "proposal.confirmed")
        self.assertIsNone(events[-1]["payload"]["market_intel_ref"])

    def test_confirmation_requires_answers_or_explicit_recommendations_and_old_versions_conflict(self):
        _, book = self.create_book()
        _, draft = self.generate(book["id"])
        status, error = self.post(
            f"/api/pipeline/proposals/{draft['id']}/confirm", {"accept_recommended": False}, "too-soon"
        )
        self.assertEqual(status, 400)
        self.assertIn("尚有未回答问题", error["error"])
        _, answered = self.post(
            f"/api/pipeline/proposals/{draft['id']}/answers",
            {"answers": [{"question_id": "pov", "answer": "第一人称"}]},
            "answer-old",
        )
        status, error = self.post(
            f"/api/pipeline/proposals/{draft['id']}/confirm", {"accept_recommended": True}, "confirm-old"
        )
        self.assertEqual(status, 409)
        self.assertEqual(error["code"], "E_CONFLICT")

    def test_proposal_not_found_and_unknown_write_route(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.get("/api/pipeline/books/book-missing")
        self.assertEqual(caught.exception.code, 404)
        status, error = self.post("/api/pipeline/unknown", {}, "unknown-key")
        self.assertEqual(status, 404)
        self.assertEqual(error["error"], "not found")

    def test_workspace_endpoint_creates_folder_before_book_and_cli(self):
        status, workspace = self.post(
            "/api/pipeline/workspaces",
            {"parent_directory": str(self.base_path), "folder_name": "先建目录再启动CLI"},
            "workspace-key-1",
        )
        self.assertEqual(status, 201, workspace)
        self.assertTrue(workspace["created"])
        directory = Path(workspace["directory"])
        self.assertEqual(directory, (self.base_path / "先建目录再启动CLI").resolve())
        self.assertTrue(directory.is_dir())
        status, replay = self.post(
            "/api/pipeline/workspaces",
            {"parent_directory": str(self.base_path), "folder_name": "先建目录再启动CLI"},
            "workspace-key-1",
        )
        self.assertEqual(status, 200)
        self.assertEqual(replay["directory"], workspace["directory"])
        status, book = self.post(
            "/api/pipeline/books", {"title": "新建目录书", "directory": workspace["directory"]}, "book-key-workspace"
        )
        self.assertEqual(status, 201, book)
        self.assertEqual(book["directory"], str(directory))
        status, draft = self.post(
            f"/api/pipeline/books/{book['id']}/proposals", {"idea": "先建目录再写作"}, "proposal-key-workspace"
        )
        self.assertEqual(status, 201, draft)
        self.assertEqual(self.generator.calls[0]["workdir"], directory)

    def test_workspace_endpoint_rejects_traversal(self):
        status, error = self.post(
            "/api/pipeline/workspaces",
            {"parent_directory": str(self.base_path), "folder_name": "../escape"},
            "workspace-key-bad",
        )
        self.assertEqual(status, 400)
        self.assertEqual(error["code"], "E_VALIDATION")
        self.assertFalse((self.base_path.parent / "escape").exists())

    def test_write_only_book_rejects_publishing_until_explicitly_enabled(self):
        _, book = self.create_book()
        self.assertFalse(book["publish_enabled"])
        status, error = self.post(
            f"/api/pipeline/books/{book['id']}/release-profile/generate", {}, "write-only-release"
        )
        self.assertEqual(status, 400)
        self.assertIn("仅写作", error["error"])
        status, updated = self.post(
            f"/api/pipeline/books/{book['id']}/delivery", {"publish_enabled": True}, "enable-publishing"
        )
        self.assertEqual(status, 200, updated)
        self.assertEqual(updated["publish_enabled"], 1)
        # 发布模块只能按书启用；关闭有平台作品的书会被拒绝，避免假装撤回已发生的平台动作。
        with self.server.store.transaction() as db:
            db.execute("UPDATE books SET platform_book_id='12345' WHERE id=?", (book["id"],))
        status, error = self.post(
            f"/api/pipeline/books/{book['id']}/delivery", {"publish_enabled": False}, "disable-after-create"
        )
        self.assertEqual(status, 409)
        self.assertIn("不能关闭发布开关", error["error"])


if __name__ == "__main__":
    unittest.main()
