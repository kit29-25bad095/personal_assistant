"""Unit tests for JARVIS Companion State Machine and Visual State Controller."""

from __future__ import annotations

import unittest
from PySide6.QtWidgets import QApplication

from jarvis.ui.companion_state import (
    CompanionState,
    CompanionStateManager,
    STATE_DESCRIPTIONS,
)


class TestCompanionState(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Ensure a QApplication instance exists for signal/slot handling across GUI tests
        cls.app = QApplication.instance() or QApplication(["-platform", "offscreen"])

    def setUp(self):
        self.mgr = CompanionStateManager(CompanionState.IDLE)
        self.state_changes = []
        self.status_messages = []
        self.audio_levels = []

        self.mgr.state_changed.connect(lambda old, new: self.state_changes.append((old, new)))
        self.mgr.status_text_changed.connect(lambda txt: self.status_messages.append(txt))
        self.mgr.audio_level_changed.connect(lambda lvl: self.audio_levels.append(lvl))

    def test_initial_state(self):
        self.assertEqual(self.mgr.current_state, CompanionState.IDLE)
        self.assertEqual(self.mgr.previous_state, CompanionState.IDLE)
        self.assertTrue(self.mgr.is_state(CompanionState.IDLE))
        self.assertTrue(self.mgr.is_state("idle"))
        self.assertIn("STANDBY", self.mgr.status_text)

    def test_valid_state_transitions(self):
        # IDLE -> LISTENING
        success1 = self.mgr.transition_to(CompanionState.LISTENING)
        self.assertTrue(success1)
        self.assertEqual(self.mgr.current_state, CompanionState.LISTENING)
        self.assertEqual(self.mgr.previous_state, CompanionState.IDLE)
        self.assertEqual(len(self.state_changes), 1)
        self.assertEqual(self.state_changes[0], (CompanionState.IDLE, CompanionState.LISTENING))

        # LISTENING -> THINKING
        success2 = self.mgr.transition_to(CompanionState.THINKING)
        self.assertTrue(success2)
        self.assertEqual(self.mgr.current_state, CompanionState.THINKING)

        # THINKING -> WORKING
        success3 = self.mgr.transition_to(CompanionState.WORKING)
        self.assertTrue(success3)
        self.assertEqual(self.mgr.current_state, CompanionState.WORKING)

        # WORKING -> SPEAKING
        success4 = self.mgr.transition_to(CompanionState.SPEAKING)
        self.assertTrue(success4)
        self.assertEqual(self.mgr.current_state, CompanionState.SPEAKING)

        # SPEAKING -> IDLE
        success5 = self.mgr.transition_to(CompanionState.IDLE)
        self.assertTrue(success5)
        self.assertEqual(self.mgr.current_state, CompanionState.IDLE)

    def test_invalid_state_transition_rejection(self):
        # SLEEPING cannot directly transition to THINKING without waking (IDLE)
        self.mgr.transition_to(CompanionState.SLEEPING, force=True)
        self.assertEqual(self.mgr.current_state, CompanionState.SLEEPING)

        # Invalid transition attempt
        success = self.mgr.transition_to(CompanionState.THINKING, force=False)
        self.assertFalse(success)
        # Must remain in SLEEPING
        self.assertEqual(self.mgr.current_state, CompanionState.SLEEPING)

    def test_string_state_name_resolution(self):
        self.assertTrue(self.mgr.transition_to("listening"))
        self.assertEqual(self.mgr.current_state, CompanionState.LISTENING)

        # Unknown string state
        self.assertFalse(self.mgr.transition_to("non_existent_state"))
        self.assertEqual(self.mgr.current_state, CompanionState.LISTENING)

    def test_approval_required_state(self):
        self.mgr.trigger_approval_required("Delete system temporary cache")
        self.assertEqual(self.mgr.current_state, CompanionState.WAITING_FOR_APPROVAL)
        self.assertIn("APPROVAL REQUIRED", self.mgr.status_text)
        self.assertIn("Delete system temporary cache", self.mgr.status_text)

        # From WAITING_FOR_APPROVAL, valid transitions include WORKING or IDLE
        self.assertTrue(self.mgr.transition_to(CompanionState.WORKING))
        self.assertEqual(self.mgr.current_state, CompanionState.WORKING)

    def test_alert_and_error_triggers(self):
        # Trigger Alert
        self.mgr.trigger_alert("Overdue meeting reminder", duration_seconds=0)
        self.assertEqual(self.mgr.current_state, CompanionState.ALERT)
        self.assertIn("Overdue meeting reminder", self.mgr.status_text)

        # Trigger Error
        self.mgr.trigger_error("Audio hardware unavailable", duration_seconds=0)
        self.assertEqual(self.mgr.current_state, CompanionState.ERROR)
        self.assertIn("Audio hardware unavailable", self.mgr.status_text)

    def test_revert_to_previous(self):
        self.mgr.transition_to(CompanionState.IDLE, force=True)
        self.mgr.transition_to(CompanionState.LISTENING)
        self.assertEqual(self.mgr.current_state, CompanionState.LISTENING)

        # Trigger temporary alert
        self.mgr.trigger_alert("Temporary notification", duration_seconds=0)
        self.assertEqual(self.mgr.current_state, CompanionState.ALERT)

        # Revert
        reverted = self.mgr.revert_to_previous()
        self.assertTrue(reverted)
        self.assertEqual(self.mgr.current_state, CompanionState.LISTENING)

    def test_audio_level_clamping_and_signal(self):
        self.mgr.set_audio_level(0.75)
        self.assertEqual(self.audio_levels[-1], 0.75)

        # Over-maximum clamp to 1.0
        self.mgr.set_audio_level(1.5)
        self.assertEqual(self.audio_levels[-1], 1.0)

        # Under-minimum clamp to 0.0
        self.mgr.set_audio_level(-0.5)
        self.assertEqual(self.audio_levels[-1], 0.0)


if __name__ == "__main__":
    unittest.main()
