"""Unit tests for JARVIS Desktop Companion Window, Settings, and UI Components."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from PySide6.QtWidgets import QApplication

from jarvis.config import JarvisConfig
from jarvis.core.assistant import JarvisAssistant
from jarvis.memory.database import DatabaseManager
from jarvis.memory.repository import MemoryRepository
from jarvis.ui.action_tray import QuickActionTray
from jarvis.ui.companion_settings import CompanionSettings, CompanionSettingsManager
from jarvis.ui.companion_state import CompanionState, CompanionStateManager
from jarvis.ui.companion_window import JarvisCompanionWindow
from jarvis.ui.hud_widget import ArcReactorWidget, WaveformWidget


class TestCompanionUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Initialize QApplication for widget instantiations in offscreen/headless mode
        cls.app = QApplication.instance() or QApplication(["-platform", "offscreen"])

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_ui.db"
        self.config = JarvisConfig(llm_provider="mock", db_path=self.db_path)
        self.assistant = JarvisAssistant(self.config)
        self.state_mgr = CompanionStateManager(CompanionState.IDLE)

    def tearDown(self):
        self.assistant.stop()
        self.temp_dir.cleanup()

    def test_companion_settings_persistence_and_recovery(self):
        sm = CompanionSettingsManager(self.assistant.memory)

        # 1. Defaults when database has no values
        settings = sm.load_settings()
        self.assertEqual(settings.pos_x, -1)
        self.assertEqual(settings.pos_y, -1)
        self.assertTrue(settings.always_on_top)
        self.assertFalse(settings.reduced_motion)
        self.assertTrue(settings.start_in_companion_mode)

        # 2. Save and reload modified settings
        settings.pos_x = 450
        settings.pos_y = 600
        settings.always_on_top = False
        settings.reduced_motion = True
        settings.start_in_companion_mode = False
        sm.save_settings(settings)

        reloaded = sm.load_settings()
        self.assertEqual(reloaded.pos_x, 450)
        self.assertEqual(reloaded.pos_y, 600)
        self.assertFalse(reloaded.always_on_top)
        self.assertTrue(reloaded.reduced_motion)
        self.assertFalse(reloaded.start_in_companion_mode)

        # 3. Position specific save
        sm.save_position(800, 400)
        reloaded2 = sm.load_settings()
        self.assertEqual(reloaded2.pos_x, 800)
        self.assertEqual(reloaded2.pos_y, 400)

    def test_monitor_aware_screen_clamping(self):
        sm = CompanionSettingsManager(self.assistant.memory)

        # Normal coordinate
        x, y = sm.clamp_to_screens(200, 200, width=150, height=200)
        self.assertGreaterEqual(x, 0)
        self.assertGreaterEqual(y, 0)

        # Uninitialized coordinates (-1, -1) must return valid non-negative desktop coordinates
        def_x, def_y = sm.clamp_to_screens(-1, -1, width=150, height=200)
        self.assertGreaterEqual(def_x, 0)
        self.assertGreaterEqual(def_y, 0)

    def test_arc_reactor_widget_states_and_motion(self):
        reactor = ArcReactorWidget()

        # Test state mapping
        for state in CompanionState:
            reactor.set_state(state)
            self.assertEqual(reactor.state, state)

        # Legacy state mapping (PROCESSING -> THINKING)
        reactor.set_state("PROCESSING")
        self.assertEqual(reactor.state, CompanionState.THINKING)

        # Reduced motion control
        reactor.set_reduced_motion(True)
        self.assertTrue(reactor._reduced_motion)
        self.assertFalse(reactor._timer.isActive())

        # Audio level
        reactor.set_audio_level(0.85)
        self.assertEqual(reactor._audio_level, 0.85)

    def test_quick_action_tray_buttons_and_signals(self):
        tray = QuickActionTray()
        signals_caught = []

        tray.mic_toggled.connect(lambda: signals_caught.append("mic"))
        tray.silence_speech.connect(lambda: signals_caught.append("mute"))
        tray.show_system_status.connect(lambda: signals_caught.append("status"))
        tray.emergency_stop.connect(lambda: signals_caught.append("abort"))

        tray.btn_mic.click()
        tray.btn_silence.click()
        tray.btn_status.click()
        tray.btn_abort.click()

        self.assertIn("mic", signals_caught)
        self.assertIn("mute", signals_caught)
        self.assertIn("status", signals_caught)
        self.assertIn("abort", signals_caught)

        # Test mic button styling toggle
        tray.set_mic_active(True)
        self.assertIn("LISTENING", tray.btn_mic.text())
        tray.set_mic_active(False)
        self.assertIn("MIC", tray.btn_mic.text())

    def test_companion_window_initialization_and_tray_toggle(self):
        companion = JarvisCompanionWindow(
            assistant=self.assistant,
            state_manager=self.state_mgr,
        )

        # Initial state binding
        self.assertEqual(companion.state_manager.current_state, CompanionState.IDLE)
        self.assertFalse(companion._tray_visible)
        self.assertTrue(companion.action_tray.isHidden())

        # Toggle tray open
        companion._toggle_tray()
        self.assertTrue(companion._tray_visible)
        self.assertFalse(companion.action_tray.isHidden())

        # Toggle tray closed
        companion._toggle_tray()
        self.assertFalse(companion._tray_visible)
        self.assertTrue(companion.action_tray.isHidden())

    def test_companion_window_reminder_alert_integration(self):
        companion = JarvisCompanionWindow(
            assistant=self.assistant,
            state_manager=self.state_mgr,
        )

        # Trigger simulated background reminder
        reminder_payload = {
            "id": 101,
            "message": "Critical server backup due",
            "is_overdue": False,
        }
        companion.reminder_signal.emit(reminder_payload)

        # State manager must switch to ALERT
        self.assertEqual(self.state_mgr.current_state, CompanionState.ALERT)
        self.assertIn("Critical server backup due", self.state_mgr.status_text)


if __name__ == "__main__":
    unittest.main()
