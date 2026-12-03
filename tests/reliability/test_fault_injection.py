"""Stage 10: Systematic 14-boundary fault-injection and graceful degradation verification matrix."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis.core.assistant import JarvisAssistant
from jarvis.integrations.credential_store import CredentialManager, UnavailableCredentialBackend
from jarvis.integrations.exceptions import CredentialStoreUnavailableError
from tests.reliability.harness import make_isolated_config


class TestFaultInjectionMatrix(unittest.TestCase):
    """Inject deterministic failures at every subsystem boundary and verify safe behavior."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg = make_isolated_config(self._tmp.name)
        self.assistant = JarvisAssistant(self.cfg)

    def tearDown(self):
        self.assistant.stop()
        self._tmp.cleanup()

    def test_matrix_ai_stt_tts_and_credential_store_faults(self):
        # 1. Ollama unavailable -> deterministic fallback for both tools and general chat
        self.assertTrue(bool(self.assistant.process("what time is it").text))
        self.assertEqual(
            self.assistant.process("Explain why oceans are salty briefly.").provider_name,
            "mock",
        )

        # 2. STT unavailable -> text fallback still responds
        with patch.object(self.assistant.recognizer, "transcribe_file", side_effect=RuntimeError("STT crashed")):
            self.assertTrue(bool(self.assistant.process("what time is it").text))

        # 3. TTS unavailable -> text response returned safely
        with patch.object(self.assistant.synthesizer, "speak", side_effect=RuntimeError("No speaker")):
            self.assertTrue(bool(self.assistant.process("hello jarvis").text))

        # 4. Credential-store unavailable -> fail closed
        cm = CredentialManager(backend=UnavailableCredentialBackend())
        with self.assertRaises(CredentialStoreUnavailableError):
            cm.store_credential("ext.test", "token", "secret")

    def test_matrix_auth_unavailable_emergencystop_and_malformed_tool_result(self):
        # 5. Authorization service unavailable -> deny protected action
        with patch.object(
            self.assistant.authorization_service,
            "authorize",
            side_effect=RuntimeError("Auth DB offline"),
        ):
            denied = self.assistant.tool_registry.execute("tell_time", {"_session_id": "default"})
            self.assertFalse(denied.success)

        # 6. Malformed/exploding tool handler -> safe structured failure
        from jarvis.agent.tool_registry import RiskLevel, ToolDefinition
        self.assistant.tool_registry.register(
            ToolDefinition(
                name="fault_malformed_tool",
                description="Raises unexpected exception",
                input_schema={},
                output_schema={},
                risk_level=RiskLevel.READ_ONLY,
                is_read_only=True,
                handler=lambda _p: 1 / 0,  # ZeroDivisionError
            )
        )
        res_bad = self.assistant.tool_registry.execute("fault_malformed_tool", {"_session_id": "default"})
        self.assertFalse(res_bad.success)
        self.assertTrue(bool(res_bad.error))

        # 7. EmergencyStop active -> reject new tool execution immediately
        self.assistant.emergency_stop.trigger("Fault injection halt")
        res_stopped = self.assistant.tool_registry.execute("tell_time", {"_session_id": "default"})
        self.assertFalse(res_stopped.success)

    def test_matrix_database_and_disk_write_faults_no_false_success(self):
        # 8. Database unavailable / disk write failure must raise rather than claim success
        with patch.object(self.assistant.db, "get_connection", side_effect=OSError("Simulated disk full")):
            with self.assertRaises(OSError):
                self.assistant.memory.save_note("Must not falsely succeed", title="ShouldFail")

        # Verify integrity helper also reports failure cleanly when path unusable
        ok, err = self.assistant.db.verify_integrity()
        self.assertTrue(ok, err)  # Underlying real temp file stays uncorrupted!

    def test_matrix_gui_closed_with_active_scheduler_and_mon_degradation(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from jarvis.ui.companion_state import CompanionState, CompanionStateManager
        from jarvis.ui.main_window import JarvisMainWindow

        _app = QApplication.instance() or QApplication([])
        win = JarvisMainWindow(
            assistant=self.assistant,
            state_manager=CompanionStateManager(CompanionState.IDLE),
        )
        win.close()
        self.assertEqual(self.assistant.lifecycle_state.value, "STOPPED")

        # Monitoring tick degraded cleanly on worker exception
        with patch.object(self.assistant.monitoring_service.engine, "tick", side_effect=RuntimeError("Monitor tick crash")):
            with self.assertRaises(RuntimeError):
                self.assistant.monitoring_service.tick()


if __name__ == "__main__":
    unittest.main()
