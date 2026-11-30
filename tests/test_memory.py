"""Unit tests for SQLite database manager and MemoryRepository."""

import tempfile
import unittest
from pathlib import Path

from jarvis.memory.database import DatabaseManager
from jarvis.memory.repository import MemoryRepository


class TestMemory(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_memory.db"
        self.db = DatabaseManager(self.db_path)
        self.repo = MemoryRepository(self.db)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_conversation_logging(self):
        m1 = self.repo.add_message("user", "Hello", "session_1", "en")
        m2 = self.repo.add_message("assistant", "Greetings, Sir.", "session_1", "en")
        self.assertGreater(m2, m1)

        history = self.repo.get_conversation_history("session_1")
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0]["content"], "Hello")
        self.assertEqual(history[1]["content"], "Greetings, Sir.")

    def test_notes_crud_and_search(self):
        nid = self.repo.save_note(
            content="Deploy quantum neural subsystem on Friday",
            title="Deploy Plan",
            category="work",
            tags="deadline,project",
        )
        self.assertGreater(nid, 0)

        results = self.repo.search_notes("neural")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["title"], "Deploy Plan")

        deleted = self.repo.delete_note(nid)
        self.assertTrue(deleted)
        self.assertEqual(len(self.repo.list_notes()), 0)

    def test_settings_persistence(self):
        self.repo.set_setting("preferred_language", "ta")
        val = self.repo.get_setting("preferred_language")
        self.assertEqual(val, "ta")

    def test_security_audit_logging(self):
        aid = self.repo.log_audit("app_launch", "calc.exe", "executed", False, "Launched calc")
        audits = self.repo.get_audit_logs(limit=10)
        self.assertEqual(len(audits), 1)
        self.assertEqual(audits[0]["id"], aid)
        self.assertEqual(audits[0]["status"], "executed")


if __name__ == "__main__":
    unittest.main()
