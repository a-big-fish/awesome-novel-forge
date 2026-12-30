from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from pipeline.codex_adapter import CodexRunOutcome
from pipeline.proposals import FakeProposalGenerator
from pipeline.server import create_server
from pipeline.store import PipelineStore
from pipeline.writing import WritingRunService
from pipeline.skills_pin import load_project_snapshot

CHECKPOINT = '{"outcome":"checkpoint","summary":"模拟写完，待Gate","questions":[],"requested_transition":"none"}'


class FakeAdapter:
    def __init__(self): self.calls = []
    def run(self, request, *, cancel_event=None):
        self.calls.append(request)
        return CodexRunOutcome("succeeded", 0, "thread-api-writing", 44, request.last_message_path,
                               request.events_path, request.stderr_path, CHECKPOINT, None)


class FakeGate:
    def __init__(self, store): self.store, self.calls = store, []
    def evaluate(self, run_id):
        self.calls.append(run_id)
        with self.store.transaction() as db:
            db.execute("UPDATE writing_runs SET status='awaiting_review' WHERE id=?", (run_id,))
        return {"verdict": "pass"}


class PipelineP2ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.book_dir = root / "book"
        (self.book_dir / "正文").mkdir(parents=True)
        self.store = PipelineStore(root / "pipeline.db")
        snapshot = load_project_snapshot()
        self.adapter = FakeAdapter()
        writing = WritingRunService(self.store, snapshot, artifact_root=root / "artifacts",
                                    codex_home=root / "codex-home", adapter=self.adapter)
        self.gate = FakeGate(self.store)
        self.server = create_server(port=0, db_path=root / "pipeline.db", quiet=True,
                                    proposal_generator=FakeProposalGenerator(),
                                    writing_service=writing, writing_gate=self.gate)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True); self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        with urllib.request.urlopen(self.base + "/api/pipeline/bootstrap", timeout=10) as r:
            self.session = json.loads(r.read().decode("utf-8"))["session"]

    def tearDown(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join(timeout=3); self.tmp.cleanup()

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as r:
            return json.loads(r.read().decode("utf-8"))

    def post(self, path, body, key):
        request = urllib.request.Request(self.base + path, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                         headers={"Content-Type":"application/json", "X-Pipeline-Session":self.session,
                                                  "Idempotency-Key":key}, method="POST")
        with urllib.request.urlopen(request, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8"))

    def prepare_confirmed(self):
        _, book = self.post("/api/pipeline/books", {"title":"写作接口测试", "directory":str(self.book_dir)}, "p2-book")
        _, draft = self.post(f"/api/pipeline/books/{book['id']}/proposals", {"idea":"测试想法"}, "p2-proposal")
        _, confirmed = self.post(f"/api/pipeline/proposals/{draft['id']}/confirm", {"accept_recommended":True}, "p2-confirm")
        return book, confirmed

    def test_confirmed_proposal_can_queue_bounded_run_execute_and_gate(self):
        book, proposal = self.prepare_confirmed()
        status, run = self.post(f"/api/pipeline/books/{book['id']}/writing-runs",
                                {"proposal_id":proposal["id"], "mode":"drafting", "target_chapters":[1,2,3]}, "p2-run-1")
        self.assertEqual(status, 201, run)
        self.assertEqual(run["status"], "queued")
        # 同键重放不产生第二个运行
        _, replay = self.post(f"/api/pipeline/books/{book['id']}/writing-runs",
                              {"proposal_id":proposal["id"], "mode":"drafting", "target_chapters":[1,2,3]}, "p2-run-1")
        self.assertEqual(replay["id"], run["id"])
        status, accepted = self.post(f"/api/pipeline/writing-runs/{run['id']}/execute", {}, "p2-execute-1")
        self.assertEqual(status, 202); self.assertTrue(accepted["accepted"])
        deadline = time.monotonic() + 8
        current = None
        while time.monotonic() < deadline:
            current = self.get(f"/api/pipeline/writing-runs/{run['id']}")
            if current["status"] not in {"queued", "running", "awaiting_gate"}: break
            time.sleep(.03)
        self.assertEqual(current["status"], "awaiting_review", current)
        self.assertEqual(len(self.adapter.calls), 1)
        self.assertEqual(self.gate.calls, [run["id"]])
        self.assertIn(
            "writing.gate.evaluate",
            {row["name"] for row in self.server.perf.summary()},
        )
        self.assertTrue(self.server.logger.tail(event="writing.gate.finished")["items"])
        detail = self.get(f"/api/pipeline/books/{book['id']}")
        self.assertEqual(detail["writing_runs"][0]["id"], run["id"])

    def _create_run(self):
        book, proposal = self.prepare_confirmed()
        status, run = self.post(f"/api/pipeline/books/{book['id']}/writing-runs",
                                {"proposal_id":proposal["id"], "mode":"drafting", "target_chapters":[1,2,3]}, "p2-final-run")
        self.assertEqual(status, 201, run)
        return run

    def _set_last_message_path(self, run_id, path):
        with self.store.transaction() as db:
            db.execute("UPDATE writing_runs SET last_message_path=? WHERE id=?", (path, run_id))

    def test_final_message_returns_exact_file_text_with_only_contract_fields(self):
        run = self._create_run()
        message_path = Path(self.tmp.name) / "last.json"
        message_path.write_text('{"outcome":"checkpoint","summary":"完成"}', encoding="utf-8")
        self._set_last_message_path(run["id"], str(message_path))
        value = self.get(f"/api/pipeline/writing-runs/{run['id']}/final-message")
        self.assertEqual(set(value), {"run_id", "available", "message"})
        self.assertEqual(value["run_id"], run["id"])
        self.assertTrue(value["available"])
        self.assertEqual(value["message"], '{"outcome":"checkpoint","summary":"完成"}')

    def test_final_message_missing_file_or_path_is_unavailable(self):
        run = self._create_run()
        self._set_last_message_path(run["id"], str(Path(self.tmp.name) / "no-such-last.json"))
        value = self.get(f"/api/pipeline/writing-runs/{run['id']}/final-message")
        self.assertEqual(set(value), {"run_id", "available", "message"})
        self.assertFalse(value["available"])
        self.assertEqual(value["message"], "")
        self._set_last_message_path(run["id"], None)
        value = self.get(f"/api/pipeline/writing-runs/{run['id']}/final-message")
        self.assertFalse(value["available"])
        self.assertEqual(value["message"], "")

    def test_final_message_caps_text_at_200000_characters(self):
        run = self._create_run()
        message_path = Path(self.tmp.name) / "long-last.json"
        message_path.write_text("a" * 200_001, encoding="utf-8")
        self._set_last_message_path(run["id"], str(message_path))
        value = self.get(f"/api/pipeline/writing-runs/{run['id']}/final-message")
        self.assertTrue(value["available"])
        self.assertEqual(len(value["message"]), 200_000)
        self.assertEqual(value["message"], "a" * 200_000)

    def test_final_message_unknown_run_is_404(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(
                self.base + "/api/pipeline/writing-runs/no-such-run/final-message", timeout=10
            )
        self.assertEqual(caught.exception.code, 404)

    def test_over_scope_or_unconfirmed_run_is_rejected(self):
        book, proposal = self.prepare_confirmed()
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.post(f"/api/pipeline/books/{book['id']}/writing-runs",
                      {"proposal_id":proposal["id"], "mode":"drafting", "target_chapters":[1,2,3,4]}, "p2-too-wide")
        self.assertEqual(caught.exception.code, 400)
        self.assertIn("1–3", json.loads(caught.exception.read().decode("utf-8"))["error"])
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.post(f"/api/pipeline/books/{book['id']}/writing-runs",
                      {"proposal_id":"missing", "mode":"planning", "target_chapters":[]}, "p2-missing")
        self.assertEqual(caught.exception.code, 404)


if __name__ == "__main__":
    unittest.main()
