from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pipeline.console import read_console


class ConsoleReadTests(unittest.TestCase):
    def test_reads_command_agent_file_error_events_and_redacts_likely_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            events = [
                {"type": "thread.started", "thread_id": "thread-123"},
                {"type": "item.started", "item": {"type": "command_execution", "command": "Get-ChildItem"}},
                {"type": "item.completed", "item": {"type": "command_execution", "command": "echo hi", "aggregated_output": "hi", "exit_code": 0}},
                {"type": "item.completed", "item": {"type": "agent_message", "text": "模型输出内容"}},
                {"type": "item.completed", "item": {"type": "file_change", "changes": [{"path": "正文/第001章.md"}]}},
                {"type": "item.completed", "item": {"type": "error", "message": "api_key=secret-should-redact"}},
            ]
            path.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in events), encoding="utf-8")
            result = read_console(path)
        self.assertTrue(result["exists"])
        joined = "\n".join(line["text"] for line in result["lines"])
        self.assertIn("会话已建立", joined)
        self.assertIn("$ echo hi", joined)
        self.assertIn("exit=0", joined)
        self.assertIn("模型输出内容", joined)
        self.assertIn("正文/第001章.md", joined)
        self.assertNotIn("secret-should-redact", joined)
        self.assertIn("<redacted>", joined)

    def test_missing_or_partial_stderr_does_not_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.jsonl"
            self.assertFalse(read_console(missing)["exists"])
            err = Path(tmp) / "stderr.log"
            err.write_text("超时或权限错误", encoding="utf-8")
            result = read_console(missing, err)
            self.assertTrue(result["exists"])
            self.assertIn("超时或权限错误", result["lines"][0]["text"])


if __name__ == "__main__":
    unittest.main()
