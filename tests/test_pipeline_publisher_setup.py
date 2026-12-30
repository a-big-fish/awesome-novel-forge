from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from pipeline.errors import ConflictError, ValidationError
from pipeline.publisher_setup import (
    ARCHIVE_URL,
    GITHUB_URL,
    RELEASE_PROFILE_FIELDS,
    PublisherInstaller,
    PublisherRuntime,
    create_book_scope,
    current_book_share,
    remove_book_scope,
)


REPO_ENTRIES = {
    "pyproject.toml": '[project]\nname = "fanqie-auto-publish"\nversion = "0.4.0"\n',
    "fanqie/__init__.py": '__version__ = "0.4.0"\n',
    "fanqie/cli.py": "def app():\n    pass\n",
    "README.md": "# demo\n",
}


def _write_repo(root: Path, version: str = "0.4.0") -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "fanqie-auto-publish"\nversion = "{version}"\n', encoding="utf-8"
    )
    (root / "fanqie").mkdir(exist_ok=True)
    (root / "fanqie" / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
    (root / "fanqie" / "cli.py").write_text("def app():\n    pass\n", encoding="utf-8")


def _write_zip(dest: Path, entries: dict[str, str], top: str | None = "Fanqie-Auto-Publish-main") -> None:
    with zipfile.ZipFile(dest, "w") as zf:
        for name, content in entries.items():
            full = f"{top}/{name}" if top else name
            zf.writestr(full, content)


class FakeFetcher:
    def __init__(self, entries: dict[str, str] | None = None, top: str | None = "Fanqie-Auto-Publish-main"):
        self.calls: list[tuple[str, Path]] = []
        self.entries = entries if entries is not None else dict(REPO_ENTRIES)
        self.top = top

    def __call__(self, url: str, dest: Path) -> None:
        self.calls.append((url, Path(dest)))
        _write_zip(Path(dest), self.entries, self.top)


class InstallerTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.root = self.base / "penzhen"
        self.root.mkdir()
        self.publisher_dir = self.base / "fanqie-auto-publish"


class PublisherInstallerStatusTests(InstallerTestCase):
    def test_not_installed_status(self):
        installer = PublisherInstaller(self.root, self.publisher_dir, probe=lambda: False)
        status = installer.status()
        self.assertEqual(status["state"], "not_installed")
        self.assertFalse(status["installed"])
        self.assertFalse(status["running"])
        self.assertIsNone(status["version"])
        self.assertEqual(status["github_url"], GITHUB_URL)
        self.assertIn(GITHUB_URL, status["install_command"])
        self.assertEqual(status["target_dir"], str(self.publisher_dir))
        self.assertTrue(status["can_download"])
        self.assertTrue(status["detail"])

    def test_installed_not_running(self):
        _write_repo(self.publisher_dir)
        installer = PublisherInstaller(self.root, self.publisher_dir, probe=lambda: False)
        status = installer.status()
        self.assertEqual(status["state"], "installed_not_running")
        self.assertTrue(status["installed"])
        self.assertFalse(status["running"])
        self.assertEqual(status["version"], "0.4.0")
        self.assertFalse(status["can_download"])

    def test_running(self):
        _write_repo(self.publisher_dir)
        installer = PublisherInstaller(self.root, self.publisher_dir, probe=lambda: True)
        status = installer.status()
        self.assertEqual(status["state"], "running")
        self.assertTrue(status["running"])

    def test_incompatible_directory(self):
        self.publisher_dir.mkdir()
        (self.publisher_dir / "random.txt").write_text("x", encoding="utf-8")
        installer = PublisherInstaller(self.root, self.publisher_dir, probe=lambda: False)
        status = installer.status()
        self.assertEqual(status["state"], "incompatible")
        self.assertFalse(status["installed"])
        self.assertFalse(status["can_download"])

    def test_incompatible_missing_fanqie(self):
        self.publisher_dir.mkdir()
        (self.publisher_dir / "pyproject.toml").write_text(
            '[project]\nversion = "0.4.0"\n', encoding="utf-8"
        )
        installer = PublisherInstaller(self.root, self.publisher_dir, probe=lambda: False)
        self.assertEqual(installer.status()["state"], "incompatible")

    def test_version_falls_back_to_init(self):
        self.publisher_dir.mkdir()
        (self.publisher_dir / "pyproject.toml").write_text('[project]\nname = "x"\n', encoding="utf-8")
        (self.publisher_dir / "fanqie").mkdir()
        (self.publisher_dir / "fanqie" / "__init__.py").write_text(
            '__version__ = "1.2.3"\n', encoding="utf-8"
        )
        installer = PublisherInstaller(self.root, self.publisher_dir, probe=lambda: False)
        status = installer.status()
        self.assertEqual(status["version"], "1.2.3")
        self.assertEqual(status["state"], "installed_not_running")

    def test_incompatible_when_version_missing(self):
        self.publisher_dir.mkdir()
        (self.publisher_dir / "pyproject.toml").write_text('[project]\nname = "x"\n', encoding="utf-8")
        (self.publisher_dir / "fanqie").mkdir()
        installer = PublisherInstaller(self.root, self.publisher_dir, probe=lambda: False)
        status = installer.status()
        self.assertEqual(status["state"], "incompatible")
        self.assertIsNone(status["version"])


class PublisherInstallerPreviewTests(InstallerTestCase):
    def test_preview_allows_missing_and_empty(self):
        installer = PublisherInstaller(self.root, self.publisher_dir, probe=lambda: False)
        preview = installer.preview_download()
        self.assertEqual(preview["target_dir"], str(self.publisher_dir))
        self.assertFalse(preview["exists"])
        self.assertFalse(preview["non_empty"])
        self.assertTrue(preview["allowed"])
        self.assertEqual(preview["url"], ARCHIVE_URL)
        self.publisher_dir.mkdir()
        preview = installer.preview_download()
        self.assertTrue(preview["exists"])
        self.assertFalse(preview["non_empty"])
        self.assertTrue(preview["allowed"])

    def test_preview_refuses_non_empty_file_and_inside_root(self):
        installer = PublisherInstaller(self.root, self.publisher_dir, probe=lambda: False)
        self.publisher_dir.mkdir()
        (self.publisher_dir / "keep.txt").write_text("keep", encoding="utf-8")
        preview = installer.preview_download()
        self.assertFalse(preview["allowed"])
        self.assertTrue(preview["non_empty"])
        self.assertIn("非空", preview["reason"])
        file_target = self.base / "a-file"
        file_target.write_text("x", encoding="utf-8")
        preview = installer.preview_download(file_target)
        self.assertFalse(preview["allowed"])
        self.assertIn("不是目录", preview["reason"])
        preview = installer.preview_download(self.root / "publisher")
        self.assertFalse(preview["allowed"])
        self.assertIn("笔阵项目目录", preview["reason"])
        preview = installer.preview_download(self.root)
        self.assertFalse(preview["allowed"])


class PublisherInstallerDownloadTests(InstallerTestCase):
    def test_download_extracts_repo_and_strips_top_level(self):
        fetcher = FakeFetcher()
        installer = PublisherInstaller(self.root, self.publisher_dir, fetcher=fetcher, probe=lambda: False)
        result = installer.download(request_id="req-1")
        self.assertTrue(result["downloaded"])
        self.assertEqual(result["target_dir"], str(self.publisher_dir))
        self.assertGreater(result["files"], 0)
        self.assertTrue((self.publisher_dir / "pyproject.toml").is_file())
        self.assertTrue((self.publisher_dir / "fanqie" / "__init__.py").is_file())
        self.assertFalse((self.publisher_dir / "Fanqie-Auto-Publish-main").exists())
        self.assertEqual(fetcher.calls[0][0], ARCHIVE_URL)
        status = installer.status()
        self.assertEqual(status["state"], "installed_not_running")
        self.assertEqual(status["version"], "0.4.0")

    def test_download_into_empty_dir(self):
        self.publisher_dir.mkdir()
        installer = PublisherInstaller(
            self.root, self.publisher_dir, fetcher=FakeFetcher(), probe=lambda: False
        )
        result = installer.download()
        self.assertTrue(result["downloaded"])
        self.assertTrue((self.publisher_dir / "pyproject.toml").is_file())

    def test_download_refuses_non_empty_without_fetching(self):
        self.publisher_dir.mkdir()
        (self.publisher_dir / "keep.txt").write_text("keep", encoding="utf-8")
        fetcher = FakeFetcher()
        installer = PublisherInstaller(self.root, self.publisher_dir, fetcher=fetcher, probe=lambda: False)
        with self.assertRaises(ConflictError):
            installer.download()
        self.assertEqual(fetcher.calls, [])
        self.assertEqual((self.publisher_dir / "keep.txt").read_text(encoding="utf-8"), "keep")

    def test_download_refuses_target_inside_root(self):
        fetcher = FakeFetcher()
        installer = PublisherInstaller(self.root, self.publisher_dir, fetcher=fetcher, probe=lambda: False)
        with self.assertRaises(ConflictError):
            installer.download(self.root / "publisher")
        self.assertEqual(fetcher.calls, [])

    def test_download_rejects_unsafe_zip_entries(self):
        for index, bad_name in enumerate(("../evil.txt", "/abs.txt", "C:/evil.txt")):
            with self.subTest(bad_name=bad_name):
                target = self.base / f"bad-{index}"
                entries = dict(REPO_ENTRIES)
                entries[bad_name] = "evil"
                fetcher = FakeFetcher(entries=entries, top=None)
                installer = PublisherInstaller(self.root, target, fetcher=fetcher, probe=lambda: False)
                with self.assertRaises(ValidationError):
                    installer.download()
                self.assertFalse(target.exists())
                self.assertFalse((self.base / "evil.txt").exists())

    def test_download_rejects_symlink_entry(self):
        target = self.base / "symlink-target"

        def fetcher(url: str, dest: Path) -> None:
            with zipfile.ZipFile(dest, "w") as zf:
                for name, content in REPO_ENTRIES.items():
                    zf.writestr(name, content)
                info = zipfile.ZipInfo("fanqie/link")
                info.external_attr = 0o120777 << 16
                zf.writestr(info, "target")

        installer = PublisherInstaller(self.root, target, fetcher=fetcher, probe=lambda: False)
        with self.assertRaises(ValidationError):
            installer.download()
        self.assertFalse(target.exists())

    def test_download_rejects_non_repo_zip(self):
        target = self.base / "not-a-repo"
        fetcher = FakeFetcher(entries={"README.md": "not a repo"}, top=None)
        installer = PublisherInstaller(self.root, target, fetcher=fetcher, probe=lambda: False)
        with self.assertRaises(ValidationError):
            installer.download()
        self.assertFalse(target.exists())

    def test_download_rejects_bad_zip(self):
        target = self.base / "bad-zip"

        def fetcher(url: str, dest: Path) -> None:
            Path(dest).write_bytes(b"not a zip")

        installer = PublisherInstaller(self.root, target, fetcher=fetcher, probe=lambda: False)
        with self.assertRaises(ValidationError):
            installer.download()
        self.assertFalse(target.exists())

    def test_download_request_id_replay(self):
        fetcher = FakeFetcher()
        installer = PublisherInstaller(self.root, self.publisher_dir, fetcher=fetcher, probe=lambda: False)
        first = installer.download(request_id="same")
        self.assertTrue(first["downloaded"])
        second = installer.download(request_id="same")
        self.assertFalse(second["downloaded"])
        self.assertEqual(second["target_dir"], str(self.publisher_dir))
        self.assertEqual(len(fetcher.calls), 1)
        with self.assertRaises(ConflictError):
            installer.download(request_id="different")


class FakeProcess:
    def __init__(self, pid: int = 4321):
        self.pid = pid


class PublisherRuntimeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.root = self.base / "penzhen"
        self.root.mkdir()
        self.publisher_dir = self.base / "fanqie-auto-publish"
        self.publisher_dir.mkdir()
        self.book_dir = self.base / "books" / "book-one"
        self.book_dir.mkdir(parents=True)
        (self.book_dir / "第一章.md").write_text("正文", encoding="utf-8")

    def test_read_write_clear(self):
        runtime = PublisherRuntime(self.root, self.publisher_dir, probe=lambda: False)
        self.assertIsNone(runtime.read())
        runtime.write({"pid": 1})
        self.assertEqual(runtime.read(), {"pid": 1})
        runtime.clear()
        self.assertIsNone(runtime.read())

    def test_start_without_book_writes_runtime_and_uses_scope_root(self):
        calls = []

        def fake_popen(command, **kwargs):
            calls.append((command, kwargs))
            return FakeProcess(4321)

        runtime = PublisherRuntime(self.root, self.publisher_dir, probe=lambda: False, popen=fake_popen)
        result = runtime.start(port=8771)
        self.assertFalse(result["already_running"])
        self.assertEqual(result["pid"], 4321)
        self.assertIsNone(result["book_id"])
        self.assertEqual(result["workspace"], str(runtime.scope_root))
        self.assertEqual(result["log"], str(runtime.log_path))
        self.assertTrue(result["started_at"])
        self.assertTrue(runtime.runtime_path.is_file())
        self.assertEqual(runtime.read()["pid"], 4321)
        command, kwargs = calls[0]
        self.assertIn("fanqie", command)
        self.assertIn("web", command)
        self.assertIn("--port", command)
        self.assertIn("8771", command)
        self.assertIn("--workspace", command)
        self.assertIn(str(runtime.scope_root), command)
        self.assertIn("--no-open-browser", command)
        self.assertEqual(kwargs["cwd"], str(self.publisher_dir))
        self.assertTrue(runtime.log_path.is_file())

    def test_start_with_book_creates_isolated_workspace(self):
        calls = []

        def fake_popen(command, **kwargs):
            calls.append((command, kwargs))
            return FakeProcess(5555)

        runtime = PublisherRuntime(self.root, self.publisher_dir, probe=lambda: False, popen=fake_popen)
        try:
            result = runtime.start("book-one", book_dir=self.book_dir)
        except ValidationError as exc:
            self.skipTest(f"junction/symlink unavailable: {exc}")
        workspace = runtime.scope_root / "book-one"
        self.assertEqual(result["workspace"], str(workspace))
        self.assertEqual(result["book_id"], "book-one")
        scope = workspace / self.book_dir.name
        self.assertTrue(scope.exists())
        self.assertEqual(scope.resolve(), self.book_dir.resolve())
        self.assertEqual((scope / "第一章.md").read_text(encoding="utf-8"), "正文")
        self.assertIn(str(workspace), calls[0][0])

    def test_start_already_running_same_scope(self):
        runtime = PublisherRuntime(
            self.root,
            self.publisher_dir,
            probe=lambda: True,
            popen=lambda *args, **kwargs: self.fail("should not spawn"),
        )
        runtime.write(
            {
                "pid": 99,
                "book_id": "book-one",
                "workspace": str(runtime.scope_root / "book-one"),
                "log": "x",
                "started_at": "t",
            }
        )
        result = runtime.start("book-one")
        self.assertTrue(result["already_running"])
        self.assertEqual(result["pid"], 99)

    def test_start_already_running_different_book_conflicts(self):
        runtime = PublisherRuntime(
            self.root,
            self.publisher_dir,
            probe=lambda: True,
            popen=lambda *args, **kwargs: self.fail("should not spawn"),
        )
        runtime.write(
            {
                "pid": 99,
                "book_id": "book-one",
                "workspace": str(runtime.scope_root / "book-one"),
            }
        )
        with self.assertRaises(ConflictError):
            runtime.start("book-two")

    def test_start_already_running_different_workspace_conflicts(self):
        runtime = PublisherRuntime(
            self.root,
            self.publisher_dir,
            probe=lambda: True,
            popen=lambda *args, **kwargs: self.fail("should not spawn"),
        )
        runtime.write(
            {
                "pid": 99,
                "book_id": "book-one",
                "workspace": str(self.base / "other-workspace"),
            }
        )
        with self.assertRaises(ConflictError):
            runtime.start("book-one")

    def test_stop_calls_injected_stop_and_clears_runtime(self):
        stopped = []
        runtime = PublisherRuntime(
            self.root, self.publisher_dir, probe=lambda: True, stop_process=stopped.append
        )
        runtime.write({"pid": 777, "book_id": "book-one", "workspace": "x"})
        result = runtime.stop()
        self.assertTrue(result["stopped"])
        self.assertEqual(result["pid"], 777)
        self.assertEqual(stopped, [777])
        self.assertIsNone(runtime.read())
        self.assertFalse(runtime.runtime_path.exists())

    def test_stop_clears_stale_runtime_without_killing(self):
        stopped = []
        runtime = PublisherRuntime(
            self.root, self.publisher_dir, probe=lambda: False, stop_process=stopped.append
        )
        runtime.write({"pid": 777, "book_id": "book-one", "workspace": "x"})
        result = runtime.stop()
        self.assertFalse(result["stopped"])
        self.assertEqual(result["pid"], 777)
        self.assertEqual(stopped, [])
        self.assertIsNone(runtime.read())
        self.assertFalse(runtime.runtime_path.exists())

    def test_stop_refuses_when_pid_cannot_be_verified(self):
        runtime = PublisherRuntime(self.root, self.publisher_dir, probe=lambda: True)
        runtime.write({"pid": 777, "book_id": "book-one", "workspace": "x"})
        with patch.object(runtime, "_verify_pid", return_value=(False, "无法读取 PID 命令行")), \
             patch("pipeline.publisher_setup._default_stop") as default_stop:
            result = runtime.stop()
        self.assertFalse(result["stopped"])
        self.assertIn("未终止进程", result["detail"])
        default_stop.assert_not_called()
        self.assertIsNotNone(runtime.read())

    def test_stop_without_runtime(self):
        runtime = PublisherRuntime(self.root, self.publisher_dir, probe=lambda: False)
        result = runtime.stop()
        self.assertFalse(result["stopped"])
        self.assertIsNone(result["pid"])

    def test_is_running_uses_probe(self):
        self.assertTrue(
            PublisherRuntime(self.root, self.publisher_dir, probe=lambda: True).is_running()
        )
        self.assertFalse(
            PublisherRuntime(self.root, self.publisher_dir, probe=lambda: False).is_running()
        )

    def test_start_without_injected_popen_requires_repo(self):
        runtime = PublisherRuntime(self.root, self.publisher_dir, probe=lambda: False)
        with self.assertRaises(ValidationError):
            runtime.start()

    def test_start_failure_removes_created_scope(self):
        def fake_popen(command, **kwargs):
            raise OSError("spawn failed")

        runtime = PublisherRuntime(
            self.root, self.publisher_dir, probe=lambda: False, popen=fake_popen
        )
        try:
            with self.assertRaises(OSError):
                runtime.start("book-one", book_dir=self.book_dir)
        except ValidationError as exc:
            self.skipTest(f"junction/symlink unavailable: {exc}")
        scope = runtime.scope_root / "book-one" / self.book_dir.name
        self.assertFalse(scope.exists())
        self.assertTrue(self.book_dir.is_dir())
        self.assertIsNone(runtime.read())

    def test_start_python_failure_removes_created_scope(self):
        _write_repo(self.publisher_dir)
        runtime = PublisherRuntime(self.root, self.publisher_dir, probe=lambda: False)
        try:
            runtime.start("book-one", book_dir=self.book_dir)
        except ValidationError as exc:
            if "Python 环境未初始化" not in str(exc):
                self.skipTest(f"junction/symlink unavailable: {exc}")
        else:
            self.fail("expected ValidationError")
        scope = runtime.scope_root / "book-one" / self.book_dir.name
        self.assertFalse(scope.exists())
        self.assertTrue(self.book_dir.is_dir())


class BookScopeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.scope_root = self.base / "scope"
        self.book_dir = self.base / "books" / "book-one"
        self.book_dir.mkdir(parents=True)
        (self.book_dir / "第一章.md").write_text("正文", encoding="utf-8")

    def test_create_and_remove_book_scope(self):
        try:
            scope = create_book_scope("book-one", self.book_dir, self.scope_root)
        except ValidationError as exc:
            self.skipTest(f"junction/symlink unavailable: {exc}")
        self.assertEqual(scope, self.scope_root / "book-one" / self.book_dir.name)
        self.assertTrue(scope.exists())
        self.assertEqual(scope.resolve(), self.book_dir.resolve())
        self.assertEqual((scope / "第一章.md").read_text(encoding="utf-8"), "正文")
        self.assertEqual(create_book_scope("book-one", self.book_dir, self.scope_root), scope)
        self.assertTrue(remove_book_scope(scope))
        self.assertFalse(scope.exists())
        self.assertTrue(self.book_dir.is_dir())
        self.assertTrue((self.book_dir / "第一章.md").is_file())

    def test_create_book_scope_refuses_existing_other_target(self):
        other = self.base / "other-books" / "book-one"
        other.mkdir(parents=True)
        try:
            create_book_scope("book-one", other, self.scope_root)
        except ValidationError as exc:
            self.skipTest(f"junction/symlink unavailable: {exc}")
        with self.assertRaises(ConflictError):
            create_book_scope("book-one", self.book_dir, self.scope_root)

    def test_create_book_scope_refuses_regular_directory(self):
        scope = self.scope_root / "book-one" / self.book_dir.name
        scope.mkdir(parents=True)
        with self.assertRaises(ConflictError):
            create_book_scope("book-one", self.book_dir, self.scope_root)

    def test_remove_book_scope_refuses_regular_directory(self):
        scope = self.scope_root / "book-one" / self.book_dir.name
        scope.mkdir(parents=True)
        with self.assertRaises(ValidationError):
            remove_book_scope(scope)
        self.assertTrue(scope.is_dir())

    def test_remove_book_scope_missing_returns_false(self):
        self.assertFalse(remove_book_scope(self.scope_root / "missing"))


class CurrentBookShareTests(unittest.TestCase):
    def _book(self):
        return {
            "id": "book-1",
            "title": "当前书",
            "directory": "E:/books/current",
            "platform_book_id": "123",
            "platform_title": "平台书名",
            "platform_book_mode": "完本模式",
            "other_books": [{"id": "book-2", "title": "OTHER-BOOK-SECRET"}],
            "model_config": {"api_key": "sk-secret"},
            "api_key": "sk-secret",
            "cookies": "cookie-secret",
            "raw_logs": "raw-log-secret",
        }

    def _profile(self):
        return {
            "status": "confirmed",
            "fields": {
                "fields": {
                    "book_title": "当前书",
                    "pen_name": "作者",
                    "mode": "完本模式",
                    "audience": "男频",
                    "protagonist1": "甲",
                    "protagonist2": "乙",
                    "synopsis": "简介" * 30,
                    "reading_tags": {"主分类": "都市", "主题": "逆袭"},
                    "content_tags": {"情节": "爽文"},
                    "api_key": "sk-secret",
                    "other_books": [{"title": "OTHER-BOOK-SECRET"}],
                },
                "field_states": {},
            },
            "cover_prompt": "封面提示词",
            "cover_strategy": "platform_auto_cover",
            "raw_logs": "raw-log-secret",
        }

    def test_contract_and_allowed_fields_only(self):
        result = current_book_share(
            "book-1",
            self._book(),
            release_profile=self._profile(),
            platform={"id": "123", "title": "平台书名", "mode": "完本模式", "cookie": "cookie-secret"},
            gate={"approved_chapters": [1, 2], "pending": [3], "raw_logs": "raw-log-secret"},
            diagnostics={"summary": "ok", "warnings": ["w"], "raw_logs": "raw-log-secret"},
        )
        self.assertEqual(result["contract"], "penzhen-current-book@1")
        self.assertEqual(set(result["book"]), {"id", "title", "directory"})
        self.assertEqual(result["book"]["id"], "book-1")
        self.assertEqual(result["book"]["title"], "当前书")
        self.assertEqual(result["book"]["directory"], "E:/books/current")
        self.assertEqual(set(result["release_profile"]), set(RELEASE_PROFILE_FIELDS))
        self.assertEqual(result["release_profile"]["book_title"], "当前书")
        self.assertEqual(result["release_profile"]["cover_prompt"], "封面提示词")
        self.assertEqual(result["release_profile"]["cover_strategy"], "platform_auto_cover")
        self.assertEqual(set(result["platform"]), {"book_id", "title", "mode"})
        self.assertEqual(result["platform"]["book_id"], "123")
        self.assertEqual(set(result["gate"]), {"approved_chapters", "pending"})
        self.assertEqual(result["gate"]["approved_chapters"], [1, 2])
        self.assertEqual(result["gate"]["pending"], [3])
        self.assertEqual(set(result["diagnostics"]), {"summary", "warnings"})
        self.assertEqual(result["diagnostics"]["summary"], "ok")
        self.assertEqual(
            result["excluded"],
            ["other_books", "model_config", "api_keys", "cookies", "raw_logs"],
        )
        serialized = json.dumps(result, ensure_ascii=False)
        for secret in ("OTHER-BOOK-SECRET", "sk-secret", "cookie-secret", "raw-log-secret"):
            self.assertNotIn(secret, serialized)

    def test_unconfirmed_profile_is_not_shared(self):
        profile = self._profile()
        profile["status"] = "draft"
        result = current_book_share("book-1", self._book(), release_profile=profile)
        self.assertIsNone(result["release_profile"])
        self.assertNotIn("sk-secret", json.dumps(result, ensure_ascii=False))

    def test_platform_falls_back_to_book_fields(self):
        result = current_book_share("book-1", self._book())
        self.assertEqual(
            result["platform"], {"book_id": "123", "title": "平台书名", "mode": "完本模式"}
        )
        self.assertEqual(result["gate"], {"approved_chapters": [], "pending": []})
        self.assertEqual(result["diagnostics"], {"summary": "", "warnings": []})

    def test_other_books_are_not_included(self):
        result = current_book_share("book-1", self._book())
        self.assertNotIn("OTHER-BOOK-SECRET", json.dumps(result, ensure_ascii=False))
        self.assertNotIn("other_books", result)

    def test_diagnostics_only_summary_and_warnings(self):
        result = current_book_share(
            "book-1",
            self._book(),
            diagnostics={
                "summary": "ok",
                "warnings": ["w"],
                "raw_logs": "raw-log-secret",
                "api_key": "sk-secret",
            },
        )
        self.assertEqual(result["diagnostics"], {"summary": "ok", "warnings": ["w"]})
        self.assertNotIn("raw-log-secret", json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
