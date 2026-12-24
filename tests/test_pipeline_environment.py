from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from pipeline.codex_runtime import load_codex_runtime
from pipeline.environment import EnvironmentService, SetupActionManager
from pipeline.errors import NotFoundError, ValidationError
from pipeline.skills_pin import load_project_snapshot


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
                         ["publisher_env", "publisher_service", "browser", "login"])
        self.assertNotIn("APIKEY", json.dumps(result))
        self.assertEqual(result["core_ready"], all(c["ready"] for c in result["components"] if c["group"] == "core"))
        self.assertEqual(result["platform_ready"], all(c["ready"] for c in result["components"]))


class SetupActionManagerTests(unittest.TestCase):
    class FakeEnvironment:
        actions = {"demo": "测试动作"}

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


if __name__ == "__main__":
    unittest.main()
