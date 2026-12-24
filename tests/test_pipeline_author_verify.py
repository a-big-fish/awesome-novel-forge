from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pipeline.author_verify import AuthorPreviewVerifier
from pipeline.errors import ValidationError
from pipeline.publisher import PublisherSubmission
from pipeline.store import PipelineStore
from pipeline.errors import ConflictError


class FakeGateway:
    def __init__(self): self.submits = []
    def connection(self): return {"connected": True, "login": "LOGGED_IN", "account_name": "泥好世界"}
    def submit(self, operation, payload, *, idempotency_key):
        self.submits.append((operation, payload, idempotency_key)); return PublisherSubmission("chapters-job", False)
    def get_job(self, job_id):
        return {"state": "SUCCEEDED", "result": {"chapters": [
            {"number": str(n), "title": f"章题{n}", "remote_id": f"remote-{n}", "state": "SCHEDULED"} for n in range(1, 11)
        ]}}


class AuthorVerifyTests(unittest.TestCase):
    def test_uses_readonly_platform_chapters_and_persists_ten_chapter_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); book_dir = root / "book"; (book_dir / "正文").mkdir(parents=True)
            store = PipelineStore(root / "db.sqlite3")
            book = store.create_book(title="作者端核验", directory=book_dir, publish_enabled=True)
            with store.transaction() as db:
                db.execute("UPDATE books SET platform_book_id='123456789',platform_title='作者端核验' WHERE id=?", (book["id"],))
            for n in range(1, 11):
                (book_dir / "正文" / f"第{n:03d}章_章题{n}.md").write_text(f"# 第{n}章 章题{n}\n\n　　段落{n}。\n", encoding="utf-8")
            publisher = root / "publisher"; (publisher / ".venv" / "Scripts").mkdir(parents=True)
            (publisher / ".venv" / "Scripts" / "python.exe").write_bytes(b"")
            gateway = FakeGateway(); verifier = AuthorPreviewVerifier(store, gateway, publisher_dir=publisher, artifact_root=root / "artifacts")
            fake_output = {"ok": True, "book_id": "123456789", "checks": [
                {"chapter_no": n, "ok": True, "paragraphs": 1, "matched_in_order": 1} for n in range(1, 11)
            ], "screenshot": str(root / "artifacts" / "shot.png")}
            with patch("pipeline.author_verify.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=json.dumps(fake_output), stderr="")):
                operation = verifier.verify(book["id"], request_id="verify-1")
            self.assertEqual(operation["operation"], "author_verify")
            self.assertEqual(operation["state"], "SUCCEEDED")
            self.assertTrue(operation["result"]["ok"])
            self.assertEqual(len(operation["result"]["checks"]), 10)
            self.assertEqual(gateway.submits[0][0], "platform_chapters")
            self.assertFalse(gateway.submits[0][1]["debug_capture"])
            # 同请求重放不重新开浏览器或平台只读任务。
            with patch("pipeline.author_verify.subprocess.run", side_effect=AssertionError("should replay")):
                again = verifier.verify(book["id"], request_id="verify-1")
            self.assertEqual(again["id"], operation["id"])
            self.assertEqual(len(gateway.submits), 1)

    def test_write_only_or_not_logged_in_blocks_before_browser(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); book_dir = root / "book"; book_dir.mkdir()
            store = PipelineStore(root / "db.sqlite3")
            book = store.create_book(title="仅写作", directory=book_dir, publish_enabled=False)
            verifier = AuthorPreviewVerifier(store, FakeGateway(), publisher_dir=root / "publisher", artifact_root=root / "artifacts")
            with self.assertRaisesRegex(ConflictError, "仅写作"):
                verifier.verify(book["id"], request_id="blocked")


if __name__ == "__main__":
    unittest.main()
