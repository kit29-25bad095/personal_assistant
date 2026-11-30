"""Unit tests for AI provider abstraction, failures, and rule-based fallback."""

import tempfile
import unittest
from pathlib import Path

from jarvis.ai.cloud_provider import OpenAICompatibleProvider
from jarvis.ai.local_provider import LocalRuleBasedProvider, OllamaProvider
from jarvis.config import JarvisConfig
from jarvis.core.assistant import JarvisAssistant


class TestProviderFallback(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_fallback.db"
        self.config = JarvisConfig(
            llm_provider="mock",
            db_path=self.db_path,
        )
        self.assistant = JarvisAssistant(self.config)

    def tearDown(self):
        if hasattr(self.assistant, "stop"):
            self.assistant.stop()
        self.temp_dir.cleanup()

    def test_local_rule_based_provider(self):
        provider = LocalRuleBasedProvider()
        self.assertTrue(provider.is_available())

        # English greeting
        res_en = provider.generate("hello", "", [], "en")
        self.assertTrue(res_en.success)
        self.assertIn("Good day", res_en.text)

        # Tamil greeting
        res_ta = provider.generate("வணக்கம்", "", [], "ta")
        self.assertTrue(res_ta.success)
        self.assertIn("வணக்கம்", res_ta.text)

        # Hindi greeting
        res_hi = provider.generate("नमस्ते", "", [], "hi")
        self.assertTrue(res_hi.success)
        self.assertIn("नमस्ते", res_hi.text)

    def test_unconfigured_cloud_provider_handling(self):
        cloud = OpenAICompatibleProvider(api_key=None, provider_name="openai")
        self.assertFalse(cloud.is_available())

        resp = cloud.generate("hello", "", [])
        self.assertFalse(resp.success)
        self.assertIn("API key not configured", resp.error_message)

    def test_unreachable_ollama_handling(self):
        # Point to an invalid dummy port
        ollama = OllamaProvider(base_url="http://127.0.0.1:59999")
        self.assertFalse(ollama.is_available())

        resp = ollama.generate("hello", "", [])
        self.assertFalse(resp.success)

    def test_assistant_zero_key_startup_and_fallback(self):
        # Configure assistant with mock
        res = self.assistant.process("Hello Jarvis")
        self.assertIn("Good day", res.text)
        self.assertEqual(res.response_language, "en")

        # Multilingual query in Tamil
        res_ta = self.assistant.process("வணக்கம் ஜார்விஸ்")
        self.assertIn("வணக்கம்", res_ta.text)
        self.assertEqual(res_ta.response_language, "ta")


if __name__ == "__main__":
    unittest.main()
