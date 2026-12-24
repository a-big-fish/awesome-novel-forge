from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from pipeline.codex_adapter import CodexExecAdapter, CodexRunRequest
from pipeline.contracts import parse_task_envelope, validate_task_envelope, write_task_envelope_schema

ROOT = Path(__file__).resolve().parents[1]
FAKE = ROOT / "tests" / "fakes" / "fake_codex.py"


class CodexExecAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cwd = self.base / "book"
        self.cwd.mkdir()
        # 本套件验证通用进程/事件/超时能力，假 CLI 不调用模型；生产默认仍强制网关参数。
        self.adapter = CodexExecAdapter((sys.executable, str(FAKE)), require_gateway_args=False)

    def test_default_adapter_refuses_to_launch_without_forced_gateway_args(self):
        adapter = CodexExecAdapter((sys.executable, str(FAKE)))
        with self.assertRaisesRegex(ValueError, "拒绝启动生成 CLI"):
            adapter.preflight(self.request(prompt="NORMAL"))

    def tearDown(self):
        self.tmp.cleanup()

    def request(self, prompt="NORMAL", **kwargs):
        values = dict(
            prompt=prompt,
            cwd=self.cwd,
            last_message_path=self.base / "out" / "last.json",
            events_path=self.base / "out" / "events.jsonl",
            stderr_path=self.base / "out" / "stderr.log",
            timeout_seconds=5,
        )
        values.update(kwargs)
        return CodexRunRequest(**values)

    def test_build_new_command_is_safe_and_explicit(self):
        request = self.request(output_schema_path=write_task_envelope_schema(self.base / "schema.json"))
        command = self.adapter.build_command(request)
        self.assertEqual(command[:3], [sys.executable, str(FAKE), "exec"])
        self.assertIn("workspace-write", command)
        self.assertIn("sandbox_workspace_write.network_access=false", command)
        self.assertIn('web_search="disabled"', command)
        self.assertIn('windows.sandbox="unelevated"', command)
        self.assertIn("--output-schema", command)
        self.assertIn("--skip-git-repo-check", command)
        self.assertEqual(command[-1], "-")
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", command)
        self.assertNotIn("--last", command)

    def test_build_resume_uses_explicit_session_only(self):
        request = self.request(resume_session_id="session-abc")
        command = self.adapter.build_command(request)
        self.assertEqual(command[:4], [sys.executable, str(FAKE), "exec", "resume"])
        self.assertIn("session-abc", command)
        self.assertEqual(command[-2:], ["session-abc", "-"])
        self.assertNotIn("--last", command)
        self.assertNotIn("--sandbox", command)
        self.assertIn('web_search="disabled"', command)
        self.assertIn('sandbox_mode="workspace-write"', command)
        self.assertIn('windows.sandbox="unelevated"', command)

    def test_success_captures_session_events_tokens_and_last_message(self):
        seen = []
        outcome = self.adapter.run(self.request("NORMAL"), on_event=seen.append)
        self.assertTrue(outcome.ok, outcome.error)
        self.assertEqual(outcome.state, "succeeded")
        self.assertEqual(outcome.returncode, 0)
        self.assertEqual(outcome.session_id, "thread-normal")
        self.assertEqual(outcome.tokens, 15)
        self.assertEqual(outcome.event_count, 5)
        self.assertEqual(outcome.ignored_event_lines, 0)
        self.assertEqual(outcome.envelope["outcome"], "checkpoint")
        self.assertEqual(parse_task_envelope(outcome.last_message)["outcome"], "checkpoint")
        self.assertEqual([e["type"] for e in seen][0], "thread.started")
        self.assertTrue(outcome.events_path.is_file())
        self.assertTrue(outcome.stderr_path.is_file())
        raw_lines = outcome.events_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(raw_lines), 5)
        self.assertTrue(all(isinstance(json.loads(line), dict) for line in raw_lines))

    def test_resume_outcome_uses_explicit_thread(self):
        outcome = self.adapter.run(self.request("NORMAL", resume_session_id="session-abc"))
        self.assertTrue(outcome.ok, outcome.error)
        self.assertTrue(outcome.resumed)
        self.assertEqual(outcome.session_id, "thread-resumed")

    def test_needs_author_message_must_have_real_question(self):
        outcome = self.adapter.run(self.request("NEEDS_AUTHOR"))
        self.assertTrue(outcome.ok)
        parsed = parse_task_envelope(outcome.last_message)
        self.assertEqual(parsed["outcome"], "needs_author")
        self.assertEqual(parsed["questions"][0]["id"], "q1")

    def test_nonzero_exit_is_failure_not_success(self):
        outcome = self.adapter.run(self.request("FAIL"))
        self.assertEqual(outcome.state, "failed")
        self.assertEqual(outcome.returncode, 7)
        self.assertFalse(outcome.ok)
        self.assertIn("fake failure detail", outcome.error)

    def test_exit_zero_without_last_message_is_protocol_error(self):
        request = self.request("NO_LAST")
        request.last_message_path.parent.mkdir(parents=True)
        request.last_message_path.write_text("stale success", encoding="utf-8")
        outcome = self.adapter.run(request)
        self.assertEqual(outcome.state, "protocol_error")
        self.assertFalse(outcome.ok)
        self.assertIsNone(outcome.last_message)
        self.assertIn("没有最后消息", outcome.error)

    def test_non_json_stdout_is_counted_but_valid_events_survive(self):
        outcome = self.adapter.run(self.request("NONJSON"))
        self.assertTrue(outcome.ok, outcome.error)
        self.assertEqual(outcome.ignored_event_lines, 1)
        self.assertEqual(outcome.event_count, 5)

    def test_timeout_terminates_process_and_does_not_claim_success(self):
        started = time.monotonic()
        outcome = self.adapter.run(self.request("SLOW", timeout_seconds=0.5))
        self.assertEqual(outcome.state, "timed_out")
        self.assertFalse(outcome.ok)
        self.assertIn("超时", outcome.error)
        self.assertLess(time.monotonic() - started, 8)

    def test_cancel_event_interrupts_and_labels_cancelled(self):
        event = threading.Event()
        timer = threading.Timer(0.35, event.set)
        timer.start()
        try:
            outcome = self.adapter.run(self.request("SLOW", timeout_seconds=10), cancel_event=event)
        finally:
            timer.cancel()
        self.assertEqual(outcome.state, "cancelled")
        self.assertFalse(outcome.ok)
        self.assertIn("取消", outcome.error)

    def test_missing_cwd_and_bad_schema_fail_before_spawning(self):
        with self.assertRaisesRegex(ValueError, "工作目录不存在"):
            self.adapter.preflight(self.request(cwd=self.base / "missing"))
        with self.assertRaisesRegex(ValueError, "output_schema_path"):
            self.adapter.preflight(self.request(output_schema_path=self.base / "missing.json"))

    def test_request_rejects_dangerous_sandbox_mode(self):
        with self.assertRaises(ValueError):
            self.request(sandbox="danger-full-access")


class TaskEnvelopeContractTests(unittest.TestCase):
    def test_valid_checkpoint(self):
        value = validate_task_envelope(
            {"outcome": "checkpoint", "summary": "结束", "questions": [], "requested_transition": "none"}
        )
        self.assertEqual(value["outcome"], "checkpoint")

    def test_needs_author_requires_question(self):
        with self.assertRaisesRegex(ValueError, "至少一个有效问题"):
            validate_task_envelope(
                {"outcome": "needs_author", "summary": "等待", "questions": [], "requested_transition": "none"}
            )

    def test_extra_fields_and_unknown_transition_rejected(self):
        with self.assertRaises(ValueError):
            validate_task_envelope(
                {
                    "outcome": "checkpoint",
                    "summary": "x",
                    "questions": [],
                    "requested_transition": "auto_publish",
                }
            )
        with self.assertRaises(ValueError):
            validate_task_envelope(
                {
                    "outcome": "checkpoint",
                    "summary": "x",
                    "questions": [],
                    "requested_transition": "none",
                    "done": True,
                }
            )

    def test_schema_file_round_trips(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = write_task_envelope_schema(Path(tmp) / "schema.json")
            schema = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(schema["additionalProperties"], False)
        self.assertEqual(schema["required"], ["outcome", "summary", "questions", "requested_transition"])


if __name__ == "__main__":
    unittest.main()
