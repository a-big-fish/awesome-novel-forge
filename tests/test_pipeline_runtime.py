from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pipeline.codex_runtime import API_KEY_ENV, load_codex_runtime
from pipeline.errors import ValidationError


class CodexRuntimeTests(unittest.TestCase):
    def test_missing_config_fails_closed_instead_of_official_account_fallback(self):
        with self.assertRaisesRegex(ValidationError, "不会回退官方 ChatGPT 账号"):
            load_codex_runtime(Path("does-not-exist"))

    def test_local_flag_fails_closed_instead_of_trying_official_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config.json"
            config.write_text(json.dumps({"USE_LOCAL_CODEX": True}), encoding="utf-8")
            with self.assertRaisesRegex(ValidationError, "USE_LOCAL_CODEX 必须为 false"):
                load_codex_runtime(config)

    def test_custom_gateway_args_keep_api_key_only_in_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / ".lllm_config"
            secret = "test-secret-not-real"
            config.write_text(
                json.dumps(
                    {
                        "USE_LOCAL_CODEX": False,
                        "BASEURL": "https://gateway.example/v1",
                        "APIKEY": secret,
                        "MODELS": [{"name": "test-model-a"}, {"name": "test-model-b"}],
                    }
                ),
                encoding="utf-8",
            )
            runtime = load_codex_runtime(config)
        self.assertFalse(runtime.use_local_codex)
        self.assertEqual(runtime.model_name, "test-model-a")
        joined = " ".join(runtime.provider_args)
        self.assertIn("--ignore-user-config", runtime.provider_args)
        self.assertIn("--model", runtime.provider_args)
        self.assertIn("test-model-a", runtime.provider_args)
        self.assertIn("https://gateway.example/v1", joined)
        self.assertIn("novel_creator", joined)
        self.assertNotIn(secret, joined)
        env = runtime.child_environment({"PATH": "p"})
        self.assertEqual(env[API_KEY_ENV], secret)
        self.assertNotIn(API_KEY_ENV, runtime.provider_args)

    def test_incomplete_custom_config_raises_without_echoing_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config.json"
            config.write_text(
                json.dumps({"USE_LOCAL_CODEX": False, "BASEURL": "", "APIKEY": "hidden", "MODELS": ["m"]}),
                encoding="utf-8",
            )
            with self.assertRaises(ValidationError) as caught:
                load_codex_runtime(config)
        self.assertNotIn("hidden", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
