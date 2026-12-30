from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pipeline.errors import ValidationError
from pipeline.settings import AppSettingsService
from pipeline.store import PipelineStore


class AppSettingsServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = PipelineStore(Path(self.tmp.name) / "pipeline.db")
        self.settings = AppSettingsService(self.store)

    def tearDown(self):
        self.tmp.cleanup()

    def test_publisher_enabled_defaults_false(self):
        self.assertFalse(self.settings.publisher_enabled())
        self.assertIsNone(self.settings.get("missing"))
        self.assertEqual(self.settings.get("missing", "fallback"), "fallback")

    def test_set_publisher_enabled_persists_and_emits_event(self):
        result = self.settings.set_publisher_enabled(True)
        self.assertEqual(result["publisher_enabled"], True)
        self.assertTrue(result["updated_at"])
        self.assertTrue(self.settings.publisher_enabled())
        events = [
            event
            for event in self.store.list_events()
            if event["kind"] == "settings.publisher_enabled"
        ]
        self.assertEqual(len(events), 1)
        self.assertIsNone(events[0]["book_id"])
        self.assertEqual(events[0]["payload"], {"publisher_enabled": True})

        result = self.settings.set_publisher_enabled(False)
        self.assertEqual(result["publisher_enabled"], False)
        self.assertFalse(self.settings.publisher_enabled())
        events = [
            event
            for event in self.store.list_events()
            if event["kind"] == "settings.publisher_enabled"
        ]
        self.assertEqual(len(events), 2)
        self.assertEqual(events[-1]["payload"], {"publisher_enabled": False})

    def test_set_publisher_enabled_rejects_non_bool(self):
        for value in (1, 0, "true", None, [], {}):
            with self.assertRaises(ValidationError):
                self.settings.set_publisher_enabled(value)
        self.assertFalse(self.settings.publisher_enabled())
        self.assertEqual(
            [event for event in self.store.list_events() if event["kind"] == "settings.publisher_enabled"],
            [],
        )

    def test_generic_get_set_roundtrip_and_upsert(self):
        self.settings.set("theme", {"mode": "dark"})
        self.assertEqual(self.settings.get("theme"), {"mode": "dark"})
        self.settings.set("theme", {"mode": "light"})
        self.assertEqual(self.settings.get("theme"), {"mode": "light"})
        with self.store.transaction() as db:
            count = db.execute("SELECT COUNT(*) FROM app_settings WHERE key='theme'").fetchone()[0]
        self.assertEqual(count, 1)

    def test_set_rejects_empty_key_and_non_json_value(self):
        with self.assertRaises(ValidationError):
            self.settings.set("", 1)
        with self.assertRaises(ValidationError):
            self.settings.set("   ", 1)
        with self.assertRaises(ValidationError):
            self.settings.set("bad", object())


if __name__ == "__main__":
    unittest.main()
