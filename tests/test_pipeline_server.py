from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from pipeline.server import create_server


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
        self.assertEqual(value["database"]["schema_version"], 12)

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


if __name__ == "__main__":
    unittest.main()
