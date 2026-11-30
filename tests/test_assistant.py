"""Unit tests for JARVIS core assistant reasoning and security safeguards."""

import tempfile
import unittest
from pathlib import Path

from jarvis.assistant import JarvisAssistant
from jarvis.config import JarvisConfig


class TestJarvisAssistant(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(self.temp_dir.name) / "test_assistant.db"
        # Configure assistant in offline mock mode without requiring an API key
        self.config = JarvisConfig(
            llm_provider="mock",
            db_path=db_path,
            require_confirmation=True,
            allowed_apps_str="calc,notepad",
        )
        self.assistant = JarvisAssistant(self.config)

    def tearDown(self):
        if hasattr(self.assistant, "stop"):
            self.assistant.stop()
        self.temp_dir.cleanup()

    def test_start_without_api_key(self):
        # Must report mock or offline provider
        active_provider = self.assistant.get_active_provider_name()
        self.assertEqual(active_provider, "mock")

        # Greeting response without external calls
        resp = self.assistant.process("Hello")
        self.assertIn("Good day", resp.text)
        self.assertEqual(resp.language, "en")

    def test_multilingual_greetings(self):
        # Tamil greeting
        resp_ta = self.assistant.process("வணக்கம் ஜார்விஸ்")
        self.assertIn("வணக்கம்", resp_ta.text)
        self.assertEqual(resp_ta.language, "ta")

        # Hindi greeting
        resp_hi = self.assistant.process("नमस्ते जार्विस")
        self.assertIn("नमस्ते", resp_hi.text)
        self.assertEqual(resp_hi.language, "hi")

    def test_time_and_vitals_queries(self):
        resp_time = self.assistant.process("what time is it")
        self.assertIn("current time is", resp_time.text.lower())

        resp_vitals = self.assistant.process("system status")
        self.assertIn("JARVIS System Vitals", resp_vitals.text)
        self.assertIn("AI Engine", resp_vitals.text)

    def test_safe_application_launch_security(self):
        # Blocked unlisted application
        success, msg = self.assistant.launch_application("arbitrary_dangerous_binary")
        self.assertFalse(success)
        self.assertIn("not in the authorized applications whitelist", msg)

        # Audit check
        audits = self.assistant.memory.get_recent_audits(limit=1)
        self.assertEqual(audits[0]["status"], "blocked")

    def test_sensitive_action_requires_confirmation_flow(self):
        # Request system shutdown
        resp = self.assistant.process("shutdown system")
        self.assertTrue(resp.requires_confirmation)
        self.assertIsNotNone(self.assistant.pending_action)
        self.assertIn("SECURITY CONFIRMATION REQUIRED", resp.text)

        # Reject confirmation
        reject_resp = self.assistant.process("no, cancel that")
        self.assertIsNone(self.assistant.pending_action)
        self.assertIn("canceled", reject_resp.text.lower())

        # Request again and accept
        resp2 = self.assistant.process("shutdown system")
        self.assertTrue(resp2.requires_confirmation)
        self.assertIsNotNone(self.assistant.pending_action)

        # Mock the shutdown execution
        self.assistant.pending_action.executor = lambda: "Test execution completed successfully."

        confirm_resp = self.assistant.process("yes, confirm")
        self.assertIsNone(self.assistant.pending_action)
        self.assertIn("Confirmed and executed", confirm_resp.text)

    def test_notes_intent_routing(self):
        resp = self.assistant.process("take a note: buy groceries after work")
        self.assertIn("stored in persistent memory", resp.text)
        self.assertEqual(resp.action_executed, "add_note")

        notes = self.assistant.memory.search_notes("groceries")
        self.assertEqual(len(notes), 1)

    def test_oversized_input_rejection(self):
        # 8500 character payload
        huge_payload = "a" * 8500
        resp = self.assistant.process(huge_payload)
        self.assertIn("exceeds maximum allowable length", resp.text)
        self.assertIn("8000 characters", resp.text)

    def test_developer_agent_safely_handles_missing_executable(self):
        from unittest.mock import patch
        with patch("subprocess.Popen") as mock_popen:
            resp = self.assistant.process("start developer")
            self.assertEqual(resp.action_executed, "start_developer_agent")
            self.assertTrue("launched with model" in resp.text or "not found" in resp.text)

    def test_developer_agent_argument_and_length_validation(self):
        # Reject excessively long task argument
        oversized_task = "b" * 1200
        resp = self.assistant.process(f"code: {oversized_task}")
        self.assertIn("exceeds 1000 characters", resp.text)


if __name__ == "__main__":
    unittest.main()
