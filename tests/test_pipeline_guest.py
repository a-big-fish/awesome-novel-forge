"""隔离夹具，不连接任何真实模型、平台或 Cloudflare。"""

import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from pipeline.errors import AuthorizationError, ConflictError
from pipeline.remote_access import (
    DeskMembership,
    RemoteAccessPolicy,
    export_zip,
    manuscript,
    member_emails,
)
from pipeline.remote_jobs import parse_decision


class GuestContracts(unittest.TestCase):
    def test_console_only_projects_event_types_and_counts(self):
        from pipeline.remote_progress import event_text

        for kind in ("command_execution", "file_change", "agent_message", "mcp_tool_call"):
            item = dict.fromkeys(("command", "aggregated_output", "text", "tool"), "private")
            item.update(type=kind, changes=[{"path": "private"}])
            text = event_text({"type": "item.completed", "item": item})
            self.assertTrue(text)
            self.assertNotIn("private", text)
        self.assertIsNone(event_text({"type": "unknown", "text": "private"}))

    def test_cloudflare_desk_uses_application_users_and_local_denials(self):
        cfg = {"membership": "cloudflare_access", "blocked_emails": ["Denied@example.test"]}
        policy = DeskMembership(cfg)
        self.assertTrue(policy.shared)
        valid = {"type": "app", "email": "Third@example.test", "sub": "user-3"}
        self.assertEqual(policy.authorize(valid), "third@example.test")
        self.assertEqual(policy.authorize({**valid, "sub": "new-id"}), "third@example.test")
        for change in (
            {"email": " DENIED@example.test "},
            {"email": None},
            {"email": "bad"},
            {"type": "org"},
            {"sub": ""},
            {"common_name": "service"},
        ):
            with self.assertRaises(AuthorizationError):
                policy.authorize({**valid, **change})
        for bad in (
            {},
            {"membership": "unknown"},
            {"membership": "cloudflare_access"},
            {**cfg, "emails": ["user@example.test"]},
            {**cfg, "blocked_emails": "x@example.test"},
        ):
            with self.assertRaises(AuthorizationError):
                DeskMembership(bad)

    def test_exact_members_and_stable_order(self):
        a, b = "a@example.test", "b@example.test"
        self.assertEqual(member_emails({"email": a}), (a,))
        self.assertEqual(member_emails({"emails": [b, " A@example.test "]}), (a, b))
        for invalid in [[], [a, b, "c@example.test"], [a, a.upper()], [a + "," + b], ["*@example.test"], a]:
            with self.assertRaises(AuthorizationError):
                member_emails({"emails": invalid})
        with self.assertRaises(AuthorizationError):
            member_emails({"email": a, "emails": [a, b]})

    def test_strict_decision(self):
        self.assertEqual(parse_decision('{"judge":"pass"}'), "pass")
        self.assertEqual(parse_decision('{"judge":"reject"}'), "reject")
        for value in [
            "{}",
            '{"judge":"pass","a":0}',
            '{"judge":"reject","judge":"pass"}',
            "pass",
            "[]",
            '{"judge":true}',
            '{"judge":"pass"} ok',
        ]:
            with self.assertRaises(ValueError):
                parse_decision(value)

    def test_export_version_and_exclusions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = root / "books" / "book-one"
            for folder in ("设定", "大纲", "正文", "追踪", ".story", "发布资料", "正文/.work"):
                (book / folder).mkdir(parents=True)
                (book / folder / "一.md").write_text("第一版", encoding="utf-8")
            (book / "正文" / "日志.txt").write_text("omit")
            version, files = manuscript(book)
            self.assertEqual(len(files), 3)
            data = export_zip(book, version, root)
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                self.assertEqual(set(archive.namelist()), {"设定/一.md", "大纲/一.md", "正文/一.md"})
            (book / "正文" / "一.md").write_text("第二版", encoding="utf-8")
            with self.assertRaises(ConflictError):
                export_zip(book, version, root)
            with self.assertRaises(AuthorizationError):
                RemoteAccessPolicy(root).ensure_existing_book(root / ".penzhen")
            (book / "正文" / "链接.md").hardlink_to(book / "正文" / "一.md")
            with self.assertRaises(AuthorizationError):
                manuscript(book)

    def test_queue_uses_two_slots_cancelled_approval_never_launches(self):
        import json
        import threading
        import time
        from types import SimpleNamespace
        from unittest.mock import patch

        from pipeline.remote_jobs import GuestJobs
        from pipeline.store import PipelineStore

        arrived = threading.Barrier(3)
        finish = threading.Event()

        def check(*args):
            arrived.wait(timeout=10)
            finish.wait(timeout=10)
            return "pass", 1

        with tempfile.TemporaryDirectory() as tmp:
            policy = RemoteAccessPolicy(Path(tmp))
            policy.books.mkdir()
            store = PipelineStore(policy.private / "pipeline.db")
            with store.transaction() as db:
                db.executescript(
                    (Path(__file__).parents[1] / "pipeline/remote_schema.sql").read_text(encoding="utf-8")
                )
            (policy.private / "model-config.json").write_text(
                json.dumps(
                    {
                        "USE_LOCAL_CODEX": False,
                        "BASEURL": "https://example.invalid",
                        "MODELNAME": "fixture",
                        "APIKEY": "fixture-key-not-real",
                    }
                ),
                encoding="utf-8",
            )
            identity = SimpleNamespace(owner="guest", enabled=lambda: True)
            queue = GuestJobs(store, policy, identity, SimpleNamespace(root=Path(tmp) / "skills"))
            with (
                patch("pipeline.remote_jobs.judge", side_effect=check) as approval,
                patch("pipeline.remote_jobs.CodexExecAdapter.run") as launch,
            ):
                try:
                    for n in range(3):
                        name = f"book-{n}"
                        directory = policy.books / name
                        directory.mkdir()
                        book = store.create_book(
                            title=name, book_id=name, directory=directory, publish_enabled=False
                        )
                        with queue.lock:
                            queue.enqueue(
                                f"job-{n}", book, "proposal", {"idea": "试写"}, time.time() + 60, "fixture"
                            )
                    arrived.wait(timeout=10)
                    self.assertEqual(approval.call_count, 2)
                    self.assertEqual(queue.job("job-2")["state"], "waiting")
                    for n in range(3):
                        queue.cancel(f"job-{n}")
                finally:
                    finish.set()
                    queue.close()
                launch.assert_not_called()
                for n in range(3):
                    self.assertEqual(queue.job(f"job-{n}")["state"], "cancelled")
