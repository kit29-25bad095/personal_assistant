"""Unit tests for configuration loading and validation."""

import unittest

from jarvis.config import JarvisConfig, SUPPORTED_LANGUAGES, get_default_config


class TestConfiguration(unittest.TestCase):
    def test_default_config(self):
        cfg = get_default_config()
        self.assertEqual(cfg.name, "Jarvis")
        self.assertEqual(cfg.wake_word, "Hey Jarvis")
        self.assertEqual(cfg.default_language, "en")
        self.assertIn("calc", cfg.allowed_app_names)
        self.assertIn("notepad", cfg.allowed_app_names)

    def test_custom_app_whitelist(self):
        cfg = JarvisConfig(allowed_apps_str="calc, notepad, custom_tool")
        self.assertIn("custom_tool", cfg.allowed_app_names)
        self.assertIn("calc", cfg.allowed_app_names)
        self.assertNotIn("dangerous_tool", cfg.allowed_app_names)

    def test_cloud_llm_status(self):
        cfg_none = JarvisConfig(llm_provider="openai", openai_api_key=None)
        self.assertFalse(cfg_none.is_cloud_llm_configured())

        cfg_key = JarvisConfig(llm_provider="openai", openai_api_key="sk-test-key")
        self.assertTrue(cfg_key.is_cloud_llm_configured())


if __name__ == "__main__":
    unittest.main()
