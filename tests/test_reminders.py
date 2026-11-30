"""Comprehensive unit tests for JARVIS reminders, scheduler, date parser, and lifecycle."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jarvis.config import JarvisConfig
from jarvis.core.assistant import JarvisAssistant
from jarvis.core.date_parser import parse_reminder_expression
from jarvis.core.intent_router import IntentRouter
from jarvis.core.reminder_scheduler import ReminderScheduler
from jarvis.memory.database import DatabaseManager
from jarvis.memory.repository import MemoryRepository


class TestDateParser(unittest.TestCase):
    def test_relative_intervals(self):
        ref = datetime(2026, 10, 22, 12, 0, 0, tzinfo=timezone.utc)

        # 30 minutes
        res = parse_reminder_expression("remind me in 30 minutes to review code", reference_dt=ref)
        self.assertTrue(res.is_valid)
        self.assertEqual(res.clean_message, "review code")
        self.assertEqual(res.target_datetime_utc, ref + timedelta(minutes=30))

        # 2 hours
        res2 = parse_reminder_expression("in 2 hours take medicine", reference_dt=ref)
        self.assertTrue(res2.is_valid)
        self.assertEqual(res2.clean_message, "take medicine")
        self.assertEqual(res2.target_datetime_utc, ref + timedelta(hours=2))

    def test_tomorrow_expressions(self):
        ref = datetime(2026, 10, 22, 10, 0, 0, tzinfo=timezone.utc)

        # tomorrow at 9 AM
        res = parse_reminder_expression("remind me tomorrow at 9 AM to attend standup", reference_dt=ref)
        self.assertTrue(res.is_valid)
        self.assertEqual(res.clean_message, "attend standup")
        self.assertIn("Tomorrow at 9:00 AM", res.local_display_time)

    def test_past_time_rejection(self):
        # Current local time 4:00 PM (16:00)
        ref = datetime(2026, 10, 22, 16, 0, 0, tzinfo=timezone.utc)
        # Attempt to set reminder for 10:00 AM today
        res = parse_reminder_expression("remind me at 10 AM to call accountant", reference_dt=ref)
        self.assertFalse(res.is_valid)
        self.assertFalse(res.is_ambiguous)
        self.assertIn("already passed", res.error_message)

    def test_ambiguous_time_clarification(self):
        res = parse_reminder_expression("remind me to call John")
        self.assertFalse(res.is_valid)
        self.assertTrue(res.is_ambiguous)
        self.assertIn("When would you like to be reminded", res.clarification_prompt)


class TestReminderRepositoryAndLifecycle(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_repo.db"
        self.db = DatabaseManager(self.db_path)
        self.repo = MemoryRepository(self.db)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_crud_and_atomic_lock(self):
        target_iso = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
        rid = self.repo.add_reminder("Prepare presentation slides", target_iso)
        self.assertGreater(rid, 0)

        # Check pending
        pending = self.repo.get_pending_reminders()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["id"], rid)
        self.assertEqual(pending[0]["status"], "pending")

        # Atomic acquisition
        acquired = self.repo.acquire_reminder_for_processing(rid)
        self.assertTrue(acquired)

        # Second acquisition must fail (prevent double delivery)
        re_acquired = self.repo.acquire_reminder_for_processing(rid)
        self.assertFalse(re_acquired)

        # Complete reminder
        completed = self.repo.complete_reminder(rid)
        self.assertTrue(completed)

        rem = self.repo.get_reminder_by_id(rid)
        self.assertEqual(rem["status"], "completed")
        self.assertIsNotNone(rem["delivered_at"])

    def test_cancellation(self):
        target_iso = (datetime.now(timezone.utc) + timedelta(minutes=60)).isoformat()
        rid = self.repo.add_reminder("Dentist visit", target_iso)

        cancelled = self.repo.cancel_reminder(rid)
        self.assertTrue(cancelled)

        rem = self.repo.get_reminder_by_id(rid)
        self.assertEqual(rem["status"], "cancelled")

        # Cancelling already cancelled returns False
        cancelled_again = self.repo.cancel_reminder(rid)
        self.assertFalse(cancelled_again)


class TestReminderScheduler(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_sched.db"
        self.db = DatabaseManager(self.db_path)
        self.repo = MemoryRepository(self.db)
        self.delivered_reminders = []

        def on_due(item):
            self.delivered_reminders.append(item)

        self.scheduler = ReminderScheduler(
            repository=self.repo,
            on_reminder_due=on_due,
            poll_interval=0.1,
        )

    def tearDown(self):
        self.scheduler.stop()
        self.temp_dir.cleanup()

    def test_scheduler_dispatches_due_reminders(self):
        # Insert a reminder that is due right now
        now = datetime.now(timezone.utc)
        due_iso = (now - timedelta(seconds=1)).isoformat()
        future_iso = (now + timedelta(hours=1)).isoformat()

        rid_due = self.repo.add_reminder("Check compiler output", due_iso)
        rid_future = self.repo.add_reminder("Future meeting", future_iso)

        count = self.scheduler.check_due_reminders()
        self.assertEqual(count, 1)
        self.assertEqual(len(self.delivered_reminders), 1)
        self.assertEqual(self.delivered_reminders[0]["id"], rid_due)

        # Verify status in database
        rem = self.repo.get_reminder_by_id(rid_due)
        self.assertEqual(rem["status"], "completed")

        # Future reminder still pending
        fut = self.repo.get_reminder_by_id(rid_future)
        self.assertEqual(fut["status"], "pending")

    def test_duplicate_delivery_prevention(self):
        due_iso = (datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat()
        rid = self.repo.add_reminder("Water plants", due_iso)

        # First run
        dispatched1 = self.scheduler.check_due_reminders()
        self.assertEqual(dispatched1, 1)

        # Second immediate run must NOT dispatch again
        dispatched2 = self.scheduler.check_due_reminders()
        self.assertEqual(dispatched2, 0)
        self.assertEqual(len(self.delivered_reminders), 1)

    def test_cancellation_delivery_race(self):
        due_iso = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        rid = self.repo.add_reminder("Cancelled task", due_iso)

        # Cancel before scheduler checks
        self.repo.cancel_reminder(rid)

        dispatched = self.scheduler.check_due_reminders()
        self.assertEqual(dispatched, 0)
        self.assertEqual(len(self.delivered_reminders), 0)


class TestAssistantRemindersIntegration(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_assistant_rem.db"
        self.config = JarvisConfig(
            llm_provider="mock",
            db_path=self.db_path,
        )
        self.assistant = JarvisAssistant(self.config)

    def tearDown(self):
        self.assistant.stop()
        self.temp_dir.cleanup()

    def test_create_and_list_reminders(self):
        # Create
        res = self.assistant.process("remind me in 45 minutes to submit project report")
        self.assertEqual(res.action_executed, "create_reminder")
        self.assertIn("scheduled for", res.text.lower())
        self.assertIn("submit project report", res.text)

        # List
        res_list = self.assistant.process("what reminders do I have?")
        self.assertEqual(res_list.action_executed, "list_reminders")
        self.assertIn("submit project report", res_list.text)

    def test_ambiguity_clarification(self):
        res = self.assistant.process("remind me to buy groceries")
        self.assertIn("When would you like to be reminded", res.text)

    def test_cancel_reminder_flow(self):
        # First create a reminder
        res_create = self.assistant.process("remind me in 15 minutes to call David")
        self.assertEqual(res_create.action_executed, "create_reminder")

        # Cancel it
        res_cancel = self.assistant.process("cancel reminder 1")
        self.assertEqual(res_cancel.action_executed, "cancel_reminder")
        self.assertIn("Reminder #1 has been cancelled", res_cancel.text)

        # Cancel again should report not found / completed
        res_cancel2 = self.assistant.process("cancel reminder 1")
        self.assertIn("not found or is already completed", res_cancel2.text)

    def test_multilingual_reminders(self):
        # Tamil creation
        res_ta = self.assistant.process("நினைவூட்டு: மருந்து சாப்பிடவும் in 10 minutes")
        self.assertEqual(res_ta.action_executed, "create_reminder")
        self.assertIn("மருந்து சாப்பிடவும்", res_ta.text)


if __name__ == "__main__":
    unittest.main()
