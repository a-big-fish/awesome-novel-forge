from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from pipeline.server import create_server
from pipeline.store import PipelineStore


class FakeBridge:
    def __init__(self): self.calls = []
    def publication_overview(self, book_id):
        return {"book": {"id": book_id}, "platform_book": {"id": None}, "gateway": {"available": True, "connected": True},
                "profile": {"status": "confirmed", "book_title": "测试"}, "operations": [], "publish_enabled": True}
    def prepare_book(self, book_id, *, request_id):
        self.calls.append(("prepare", book_id, request_id)); return {"id": "op-prepare", "state": "submitted"}
    def create_book(self, book_id, *, confirmation, request_id):
        self.calls.append(("create", book_id, confirmation, request_id)); return {"id": "op-create", "state": "submitted"}
    def plan_book(self, book_id, *, volume, start, end, request_id):
        self.calls.append(("plan", book_id, volume, start, end, request_id)); return {"id": "op-plan", "state": "submitted"}
    def submit_batch(self, book_id, *, plan_id, chapters, confirmation, request_id):
        self.calls.append(("batch", book_id, plan_id, chapters, confirmation, request_id)); return {"id": "op-batch", "state": "submitted"}
    def refresh_operation(self, operation_id):
        self.calls.append(("refresh", operation_id)); return {"id": operation_id, "state": "SUCCEEDED", "result": {"result": {"ok": True}}}


class FakeVerifier:
    def __init__(self): self.calls = []
    def verify(self, book_id, *, request_id):
        self.calls.append((book_id, request_id)); return {"id": "op-verify", "operation": "author_verify", "state": "SUCCEEDED", "result": {"ok": True, "checks": []}}


class PublishingServerAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); root = Path(self.tmp.name); book_dir = root / "book"; book_dir.mkdir()
        self.store = PipelineStore(root / "db.sqlite3"); self.book = self.store.create_book(title="测试", directory=book_dir)
        self.bridge = FakeBridge(); self.verifier = FakeVerifier()
        self.server = create_server(port=0, db_path=root / "db.sqlite3", quiet=True, publication_bridge=self.bridge,
                                    author_preview_verifier=self.verifier)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True); self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        with urllib.request.urlopen(self.base + "/api/pipeline/bootstrap", timeout=10) as r:
            self.session = json.loads(r.read())["session"]

    def tearDown(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join(timeout=3); self.tmp.cleanup()

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as r: return json.loads(r.read())
    def post(self, path, body, key):
        req = urllib.request.Request(self.base + path, method="POST", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "X-Pipeline-Session": self.session, "Idempotency-Key": key})
        with urllib.request.urlopen(req, timeout=10) as r: return r.status, json.loads(r.read())

    def test_new_publisher_routes_reach_bridge_and_readiness_notice(self):
        b = self.book["id"]
        info = self.get(f"/api/pipeline/books/{b}/publisher"); self.assertTrue(info["publish_enabled"])
        self.assertEqual(self.post(f"/api/pipeline/books/{b}/publisher/prepare", {}, "prep1")[0], 201)
        self.assertEqual(self.post(f"/api/pipeline/books/{b}/publisher/create", {"confirmation": "确认创建《测试》"}, "create1")[0], 201)
        self.assertEqual(self.post(f"/api/pipeline/books/{b}/publisher/plan", {"start": 1, "end": 10, "volume": "第一卷：默认"}, "plan1")[0], 201)
        self.assertEqual(self.post(f"/api/pipeline/books/{b}/publisher/batch", {"plan_id": "p" * 32, "chapters": [1, 2, 3], "confirmation": "串行提交 3 章：1、2、3"}, "batch1")[0], 201)
        self.assertEqual(self.post(f"/api/pipeline/books/{b}/publisher/verify-author", {}, "verify1")[0], 200)
        self.assertEqual([c[0] for c in self.bridge.calls], ["prepare", "create", "plan", "batch"])
        self.assertEqual(self.bridge.calls[2][2:5], ("第一卷：默认", 1, 10))
        self.assertEqual(self.verifier.calls[0][0], b)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.post(f"/api/pipeline/books/{b}/publisher/batch", {"plan_id": "p", "chapters": [1.5], "confirmation": "x"}, "bad-batch")
        self.assertEqual(caught.exception.code, 400)


if __name__ == "__main__": unittest.main()
