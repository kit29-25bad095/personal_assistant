"""Unit tests for JARVIS configuration module."""

import os
import unittest
from pathlib import Path

from jarvis.config import JarvisConfig, SUPPORTED_LANGUAGES, get_default_config


class TestJarvisConfig(unittest.TestCase):
    def test_default_config_values(self):
        cfg = get_default_config()
        self.assertEqual(cfg.name, "Jarvis")
        self.assertEqual(cfg.wake_word, "Hey Jarvis")
        self.assertEqual(cfg.default_language, "en")
        self.assertIn("ta", SUPPORTED_LANGUAGES)
        self.assertIn("hi", SUPPORTED_LANGUAGES)
        self.assertIn("ja", SUPPORTED_LANGUAGES)
        self.assertIn("calc", cfg.allowed_app_names)
        self.assertIn("notepad", cfg.allowed_app_names)

    def test_custom_allowed_apps(self):
        cfg = JarvisConfig(allowed_apps_str="calc, notepad, mycustomapp")
        self.assertIn("mycustomapp", cfg.allowed_app_names)
        self.assertIn("calc", cfg.allowed_app_names)
        self.assertNotIn("malicious_app", cfg.allowed_app_names)

    def test_cloud_llm_configured_status(self):
        cfg_none = JarvisConfig(llm_provider="openai", openai_api_key=None)
        self.assertFalse(cfg_none.is_cloud_llm_configured())

        cfg_with_key = JarvisConfig(llm_provider="openai", openai_api_key="sk-test-key-12345")
        self.assertTrue(cfg_with_key.is_cloud_llm_configured())


if __name__ == "__main__":
    unittest.main()
