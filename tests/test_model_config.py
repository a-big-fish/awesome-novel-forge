# -*- coding: utf-8 -*-
import json
import pathlib
import tempfile
import unittest

from market.model_config import (
    fetch_available_models,
    load_model_config,
    public_model_config,
    require_model_config,
    reset_model_config,
    save_model_config,
)
from worker.market_runner import MODEL_API_KEY_ENV, configured_models, model_process_env, model_provider_args


class ModelConfigTests(unittest.TestCase):
    class FakeResponse:
        def __init__(self, payload):
            self.payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, _limit):
            return json.dumps(self.payload).encode("utf-8")

    def test_save_load_and_public_view_never_exposes_key(self):
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / ".lllm_config"
            public = save_model_config(
                {"BASEURL": "https://api.example.com/v1/", "APIKEY": "secret-1234", "MODELNAME": "model-a"},
                path,
            )
            loaded = load_model_config(path)
            self.assertEqual(loaded["BASEURL"], "https://api.example.com/v1")
            self.assertEqual(loaded["MODELS"], [{"name": "model-a", "context_1m": False}])
            self.assertFalse(loaded["USE_LOCAL_CODEX"])
            self.assertNotIn("APIKEY", public)
            self.assertEqual(public["api_key_hint"], "••••1234")
            self.assertNotIn("secret-1234", json.dumps(public, ensure_ascii=False))

    def test_multiple_models_are_saved_in_fallback_order(self):
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / ".lllm_config"
            public = save_model_config(
                {
                    "BASEURL": "https://api.do.top/v1",
                    "APIKEY": "secret",
                    "MODELS": [
                        {"name": "DeepSeek-V4-Flash", "context_1m": False},
                        {"name": "DeepSeek-V4.1-Flash", "context_1m": True},
                        {"name": "Qwen3.8-27B", "context_1m": False},
                    ],
                },
                path,
            )
            loaded = load_model_config(path)
            self.assertEqual(loaded["MODELNAME"], "DeepSeek-V4-Flash")
            self.assertEqual(configured_models(loaded), ["DeepSeek-V4-Flash", "DeepSeek-V4.1-Flash", "Qwen3.8-27B"])
            self.assertTrue(public["MODELS"][1]["context_1m"])
            self.assertFalse(public["use_local_codex"])
            self.assertNotIn("APIKEY", public)

    def test_blank_key_keeps_existing_secret(self):
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / ".lllm_config"
            save_model_config({"BASEURL": "https://one.example/v1", "APIKEY": "old-key", "MODELNAME": "one"}, path)
            save_model_config({"BASEURL": "https://two.example/v1", "APIKEY": "", "MODELNAME": "two"}, path)
            self.assertEqual(load_model_config(path)["APIKEY"], "old-key")

    def test_switch_to_local_preserves_gateway_and_switch_back(self):
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / ".lllm_config"
            save_model_config({"BASEURL": "https://api.example.com/v1", "APIKEY": "secret", "MODELNAME": "model-a"}, path)
            local = save_model_config({"USE_LOCAL_CODEX": True}, path)
            self.assertTrue(local["use_local_codex"])
            self.assertTrue(require_model_config(path)["USE_LOCAL_CODEX"])
            self.assertEqual(configured_models(require_model_config(path)), ["model-a"])
            remote = save_model_config({"BASEURL": "", "APIKEY": "", "MODELS": [{"name": "model-a"}], "USE_LOCAL_CODEX": False}, path)
            self.assertFalse(remote["use_local_codex"])
            self.assertEqual(load_model_config(path)["APIKEY"], "secret")

    def test_invalid_url_is_rejected_and_missing_config_uses_local_codex(self):
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / ".lllm_config"
            with self.assertRaises(ValueError):
                save_model_config({"BASEURL": "api.example.com", "APIKEY": "x", "MODELNAME": "m"}, path)
            config = require_model_config(path)
            self.assertTrue(config["USE_LOCAL_CODEX"])
            self.assertEqual(configured_models(config), [])

    def test_codex_command_uses_responses_and_key_only_in_child_env(self):
        config = {"BASEURL": "https://api.example.com/v1", "APIKEY": "top-secret", "MODELNAME": "model-a"}
        args = model_provider_args(config)
        command_text = " ".join(args)
        self.assertIn('wire_api="responses"', command_text)
        self.assertIn("model-a", args)
        self.assertNotIn("top-secret", command_text)
        child_env = model_process_env(config, {"PATH": "test"})
        self.assertEqual(child_env[MODEL_API_KEY_ENV], "top-secret")

    def test_public_empty_config_has_expected_filename(self):
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / ".lllm_config"
            public = public_model_config(path=path)
            self.assertFalse(public["api_key_configured"])
            self.assertTrue(public["use_local_codex"])
            self.assertEqual(public["config_file"], ".lllm_config")

    def test_reset_deletes_custom_config_and_restores_local_codex(self):
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / ".lllm_config"
            save_model_config({"BASEURL": "https://api.example.com/v1", "APIKEY": "key", "MODELNAME": "m"}, path)
            public = reset_model_config(path)
            self.assertFalse(path.exists())
            self.assertTrue(public["use_local_codex"])
            self.assertEqual(public["MODELS"], [])

    def test_fetch_models_uses_typed_values_and_parses_data_ids(self):
        captured = {}

        def opener(request, timeout):
            captured["url"] = request.full_url
            captured["authorization"] = request.get_header("Authorization")
            captured["timeout"] = timeout
            return self.FakeResponse({"object": "list", "data": [{"id": "model-b"}, {"id": "model-a"}, {"id": "model-b"}]})

        result = fetch_available_models(
            {"BASEURL": "https://api.example.com/v1", "APIKEY": "typed-secret"},
            opener=opener,
        )
        self.assertEqual(captured["url"], "https://api.example.com/v1/models")
        self.assertEqual(captured["authorization"], "Bearer typed-secret")
        self.assertEqual(result["models"], ["model-b", "model-a"])
        self.assertEqual(result["count"], 2)

    def test_fetch_models_can_reuse_saved_key(self):
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / ".lllm_config"
            save_model_config({"BASEURL": "https://api.example.com/v1", "APIKEY": "saved-key", "MODELNAME": "old"}, path)

            def opener(request, timeout):
                self.assertEqual(request.get_header("Authorization"), "Bearer saved-key")
                return self.FakeResponse({"data": [{"id": "new-model"}]})

            result = fetch_available_models({"BASEURL": "", "APIKEY": ""}, path=path, opener=opener)
            self.assertEqual(result["models"], ["new-model"])

    def test_fetch_models_rejects_nonstandard_shape(self):
        def opener(_request, timeout):
            return self.FakeResponse({"models": ["wrong-shape"]})

        with self.assertRaisesRegex(ValueError, "data 数组"):
            fetch_available_models(
                {"BASEURL": "https://api.example.com/v1", "APIKEY": "key"},
                opener=opener,
            )


if __name__ == "__main__":
    unittest.main()
