from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from pipeline.codex_runtime import load_codex_runtime
from pipeline.environment import EnvironmentService, SetupActionManager
from pipeline.errors import ConflictError, NotFoundError, ValidationError
from pipeline.skills_pin import load_project_snapshot


def _wait(manager, job_id, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = manager.get(job_id)
        if job["state"] in {"succeeded", "failed", "cancelled"}:
            return job
        time.sleep(0.01)
    raise AssertionError("环境任务未在限定时间内结束")


class FakeInstaller:
    def __init__(self, installed=False):
        self.installed = installed
        self.calls = []

    def status(self):
        return {
            "installed": self.installed,
            "state": "installed_not_running" if self.installed else "not_installed",
            "version": "1.2.3" if self.installed else None,
            "github_url": "https://github.com/a-big-fish/Fanqie-Auto-Publish",
            "repo_dir": "publisher",
        }

    def download(self, target_dir=None, *, request_id=""):
        self.calls.append({"target_dir": target_dir, "request_id": request_id})
        self.installed = True
        return {"target_dir": str(target_dir), "downloaded": True, "files": 3}


class FakeRuntime:
    def __init__(self):
        self.starts = []
        self.stops = 0
        self.start_result = {"pid": 4321, "already_running": False}
        self.stop_result = {"stopped": True, "pid": 4321, "detail": "已停止发布器"}

    def start(self, book_id=None, *, book_dir=None, port=8770, data_dir=None):
        self.starts.append({"book_id": book_id, "book_dir": book_dir, "port": port, "data_dir": data_dir})
        return dict(self.start_result)

    def stop(self):
        self.stops += 1
        return dict(self.stop_result)


class EnvironmentConfigTests(unittest.TestCase):
    def test_model_configuration_preserves_existing_key_and_unknown_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / ".lllm_config"
            cfg.write_text(json.dumps({
                "BASEURL": "https://old.example/v1", "APIKEY": "existing-secret", "MODELNAME": "old-model",
                "MODELS": [{"name": "old-model", "context_1m": True}], "USE_LOCAL_CODEX": True, "EXTRA_KEEP": 7,
            }), encoding="utf-8")
            env = EnvironmentService(root=Path(tmp), config_path=cfg, publisher_dir=Path(tmp) / "publisher")
            result = env.configure_model_gateway(base_url="https://new.example/v1", model="new-model", api_key="")
            saved = json.loads(cfg.read_text(encoding="utf-8"))
            self.assertEqual(saved["APIKEY"], "existing-secret")
            self.assertEqual(saved["USE_LOCAL_CODEX"], False)
            self.assertEqual(saved["BASEURL"], "https://new.example/v1")
            self.assertEqual(saved["EXTRA_KEEP"], 7)
            self.assertEqual(saved["MODELNAME"], "new-model")
            self.assertEqual([m["name"] for m in saved["MODELS"] if isinstance(m, dict)], ["new-model", "old-model"])
            self.assertNotIn("existing-secret", json.dumps(result))
            self.assertEqual(load_codex_runtime(cfg).model_name, "new-model")
            self.assertFalse(cfg.with_name(cfg.name + ".setup.tmp").exists())

    def test_first_configuration_requires_key_and_invalid_url_does_not_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / ".lllm_config"
            env = EnvironmentService(root=Path(tmp), config_path=cfg, publisher_dir=Path(tmp) / "publisher")
            with self.assertRaisesRegex(ValidationError, "首次配置"):
                env.configure_model_gateway(base_url="https://gateway.example/v1", model="m", api_key="")
            with self.assertRaisesRegex(ValidationError, "http/https"):
                env.configure_model_gateway(base_url="file:///x", model="m", api_key="secret")
            self.assertFalse(cfg.exists())

    def test_readiness_separates_core_from_platform_and_returns_no_secret(self):
        env = EnvironmentService()
        result = env.readiness(load_project_snapshot())
        self.assertEqual([c["id"] for c in result["components"] if c["group"] == "core"],
                         ["python", "node", "codex", "model", "skill"])
        self.assertEqual([c["id"] for c in result["components"] if c["group"] != "core"],
                         ["publisher_repo", "publisher_env", "publisher_service", "browser", "login"])
        self.assertNotIn("APIKEY", json.dumps(result))
        self.assertEqual(result["core_ready"], all(c["ready"] for c in result["components"] if c["group"] == "core"))
        self.assertEqual(result["platform_ready"], all(c["ready"] for c in result["components"]))

    def test_readiness_reports_download_action_when_publisher_repo_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = EnvironmentService(root=Path(tmp), publisher_dir=Path(tmp) / "publisher",
                                     publisher_installer=FakeInstaller(installed=False),
                                     publisher_runtime=FakeRuntime())
            result = env.readiness(load_project_snapshot())
            self.assertEqual([c["id"] for c in result["components"]][:7],
                             ["python", "node", "codex", "model", "skill", "publisher_repo", "publisher_env"])
            repo = next(c for c in result["components"] if c["id"] == "publisher_repo")
            self.assertFalse(repo["ready"])
            self.assertEqual(repo["action"], "download_publisher")
            self.assertIn("https://github.com/a-big-fish/Fanqie-Auto-Publish", repo["detail"])
            env_component = next(c for c in result["components"] if c["id"] == "publisher_env")
            self.assertFalse(env_component["ready"])
            self.assertEqual(env_component["action"], "download_publisher")
            self.assertFalse(result["platform_ready"])

    def test_readiness_installed_repo_without_venv_requests_env_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = EnvironmentService(root=Path(tmp), publisher_dir=Path(tmp) / "publisher",
                                     publisher_installer=FakeInstaller(installed=True),
                                     publisher_runtime=FakeRuntime())
            result = env.readiness(load_project_snapshot())
            repo = next(c for c in result["components"] if c["id"] == "publisher_repo")
            self.assertTrue(repo["ready"])
            self.assertIsNone(repo["action"])
            env_component = next(c for c in result["components"] if c["id"] == "publisher_env")
            self.assertFalse(env_component["ready"])
            self.assertEqual(env_component["action"], "install_publisher_env")


class SetupActionManagerTests(unittest.TestCase):
    class FakeEnvironment:
        actions = {
            "demo": "测试动作",
            "other": "另一个动作",
            "install_node": "安装 Node.js",
            "install_codex": "安装 Codex CLI",
        }

    class StubManager(SetupActionManager):
        def _perform(self, action):
            time.sleep(0.03)
            return "测试完成"

    def test_job_runs_in_background_reaches_progress_100_and_replays_same_key(self):
        manager = self.StubManager(self.FakeEnvironment(), None)
        first = manager.start("demo", request_id="same-key")
        self.assertIn(first["state"], {"queued", "running", "succeeded"})
        self.assertEqual(manager.start("demo", request_id="same-key")["id"], first["id"])
        for _ in range(100):
            job = manager.get(first["id"])
            if job["state"] == "succeeded": break
            time.sleep(0.01)
        self.assertEqual(job["state"], "succeeded")
        self.assertEqual(job["progress"], 100)
        self.assertEqual(job["message"], "测试完成")
        with self.assertRaises(ValidationError):
            manager.start("not-allowed", request_id="bad")
        with self.assertRaises(NotFoundError):
            manager.get("missing-job")

    def test_different_resources_run_concurrently(self):
        class ParallelManager(SetupActionManager):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.both_started = threading.Event()
                self._count_lock = threading.Lock()
                self._count = 0

            def _perform(self, action):
                with self._count_lock:
                    self._count += 1
                    if self._count == 2:
                        self.both_started.set()
                if not self.both_started.wait(2.0):
                    raise RuntimeError("任务被串行执行")
                return f"{action} 完成"

        manager = ParallelManager(self.FakeEnvironment(), None)
        first = manager.start("demo", request_id="parallel-1")
        second = manager.start("other", request_id="parallel-2")
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(_wait(manager, first["id"])["state"], "succeeded")
        self.assertEqual(_wait(manager, second["id"])["state"], "succeeded")

    def test_same_resource_conflicts_while_other_resource_allowed(self):
        release = threading.Event()

        class BlockingManager(SetupActionManager):
            def _perform(self, action):
                release.wait(2.0)
                return "完成"

        manager = BlockingManager(self.FakeEnvironment(), None)
        first = manager.start("install_node", request_id="node-1")
        with self.assertRaises(ConflictError):
            manager.start("install_codex", request_id="node-2")
        other = manager.start("demo", request_id="demo-1")
        release.set()
        self.assertEqual(_wait(manager, first["id"])["state"], "succeeded")
        self.assertEqual(_wait(manager, other["id"])["state"], "succeeded")

    def test_params_are_stored_and_visible_to_perform(self):
        seen = {}

        class ParamsManager(SetupActionManager):
            def _perform(self, action):
                seen.update(self._current_job().get("params") or {})
                return "ok"

        manager = ParamsManager(self.FakeEnvironment(), None)
        job = manager.start("demo", request_id="params-1",
                            params={"book_id": "b1", "book_dir": "C:/books/b1"})
        self.assertEqual(job["params"], {"book_id": "b1", "book_dir": "C:/books/b1"})
        self.assertEqual(job["resource"], "demo")
        self.assertEqual(_wait(manager, job["id"])["state"], "succeeded")
        self.assertEqual(seen, {"book_id": "b1", "book_dir": "C:/books/b1"})

    def test_download_publisher_uses_fake_installer_and_passes_target_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            installer = FakeInstaller(installed=False)
            env = EnvironmentService(root=Path(tmp), publisher_dir=Path(tmp) / "publisher",
                                     publisher_installer=installer, publisher_runtime=FakeRuntime())
            manager = SetupActionManager(env, None)
            target = Path(tmp) / "publisher"
            job = manager.start("download_publisher", request_id="dl-1",
                                params={"target_dir": str(target)})
            done = _wait(manager, job["id"])
            self.assertEqual(done["state"], "succeeded", done["message"])
            self.assertEqual(installer.calls[0]["target_dir"], str(target))
            self.assertEqual(installer.calls[0]["request_id"], "dl-1")
            self.assertIn(str(target), done["message"])

    def test_start_publisher_service_uses_runtime_and_polls_bootstrap(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime = FakeRuntime()
            env = EnvironmentService(root=Path(tmp), publisher_dir=Path(tmp) / "publisher",
                                     publisher_installer=FakeInstaller(installed=True),
                                     publisher_runtime=runtime)
            manager = SetupActionManager(env, None)
            book_dir = Path(tmp) / "book"
            data_dir = Path(tmp) / "data"
            with patch.object(env, "_http_json", return_value={"version": "1.0"}), \
                 patch("pipeline.environment.time.sleep", lambda _: None):
                job = manager.start("start_publisher_service", request_id="start-1",
                                    params={"book_id": "b1", "book_dir": str(book_dir),
                                            "port": 8771, "data_dir": str(data_dir)})
                done = _wait(manager, job["id"])
            self.assertEqual(done["state"], "succeeded", done["message"])
            self.assertEqual(runtime.starts[0]["book_id"], "b1")
            self.assertEqual(runtime.starts[0]["book_dir"], str(book_dir))
            self.assertEqual(runtime.starts[0]["port"], 8771)
            self.assertEqual(runtime.starts[0]["data_dir"], str(data_dir))
            self.assertIn("4321", done["message"])

    def test_start_publisher_service_reports_already_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime = FakeRuntime()
            runtime.start_result = {"pid": 4321, "already_running": True}
            env = EnvironmentService(root=Path(tmp), publisher_dir=Path(tmp) / "publisher",
                                     publisher_installer=FakeInstaller(installed=True),
                                     publisher_runtime=runtime)
            manager = SetupActionManager(env, None)
            job = manager.start("start_publisher_service", request_id="start-2",
                                params={"book_id": "b1", "book_dir": str(Path(tmp) / "book")})
            done = _wait(manager, job["id"])
            self.assertEqual(done["state"], "succeeded", done["message"])
            self.assertIn("已在运行", done["message"])

    def test_start_publisher_service_polls_actual_runtime_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime = FakeRuntime()
            runtime.start_result = {"pid": 4321, "already_running": False, "port": 8771}
            env = EnvironmentService(root=Path(tmp), publisher_dir=Path(tmp) / "publisher",
                                     publisher_installer=FakeInstaller(installed=True),
                                     publisher_runtime=runtime)
            manager = SetupActionManager(env, None)
            urls = []

            def fake_http_json(url, timeout=1.2):
                urls.append(url)
                return {"version": "1.0"}

            with patch.object(env, "_http_json", side_effect=fake_http_json), \
                 patch("pipeline.environment.time.sleep", lambda _: None):
                job = manager.start("start_publisher_service", request_id="start-port",
                                    params={"book_id": "b1", "book_dir": str(Path(tmp) / "book"),
                                            "port": 8770})
                done = _wait(manager, job["id"])
            self.assertEqual(done["state"], "succeeded", done["message"])
            self.assertEqual(urls, ["http://127.0.0.1:8771/api/bootstrap"])

    def test_start_publisher_service_requires_book_dir_when_book_id_given(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime = FakeRuntime()
            env = EnvironmentService(root=Path(tmp), publisher_dir=Path(tmp) / "publisher",
                                     publisher_installer=FakeInstaller(installed=True),
                                     publisher_runtime=runtime)
            manager = SetupActionManager(env, None)
            job = manager.start("start_publisher_service", request_id="start-3",
                                params={"book_id": "b1"})
            done = _wait(manager, job["id"])
            self.assertEqual(done["state"], "failed")
            self.assertIn("book_dir", done["message"])
            self.assertEqual(runtime.starts, [])

    def test_stop_publisher_service_calls_runtime_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime = FakeRuntime()
            env = EnvironmentService(root=Path(tmp), publisher_dir=Path(tmp) / "publisher",
                                     publisher_installer=FakeInstaller(installed=True),
                                     publisher_runtime=runtime)
            manager = SetupActionManager(env, None)
            job = manager.start("stop_publisher_service", request_id="stop-1")
            done = _wait(manager, job["id"])
            self.assertEqual(done["state"], "succeeded", done["message"])
            self.assertEqual(runtime.stops, 1)
            self.assertEqual(done["message"], "已停止发布器")


if __name__ == "__main__":
    unittest.main()
