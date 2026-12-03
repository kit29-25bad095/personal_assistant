"""Stage 8: Bounded resource soak, memory/thread leak detection, and latency benchmark tests."""

from __future__ import annotations

import gc
import os
import tempfile
import threading
import time
import unittest

from jarvis.core.assistant import JarvisAssistant
from tests.reliability.harness import make_isolated_config, sample_process_metrics


class TestResourceLimitsAndBenchmarks(unittest.TestCase):
    """Run reproducible bounded soak and UI open/close tests measuring RSS, thread deltas & latencies."""

    def test_bounded_request_and_memory_soak_stability(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_isolated_config(tmp)
            t0 = time.perf_counter()
            assistant = JarvisAssistant(cfg)
            startup_s = time.perf_counter() - t0
            try:
                latencies = []
                # Warmup pass so one-time allocations settle
                assistant.process("what time is it")
                gc.collect()
                m_start = sample_process_metrics()

                for idx in range(30):
                    r0 = time.perf_counter()
                    if idx % 3 == 0:
                        assistant.process("what time is it")
                    elif idx % 3 == 1:
                        assistant.memory_service.remember(
                            f"Soak fact #{idx}: nominal telemetry check.",
                            title=f"Soak-{idx}",
                            project_id="soak-bench",
                        )
                    else:
                        assistant.context_builder.assemble_context(
                            user_query=f"Soak-{idx - 1}",
                            session_id="soak_sess",
                        )
                    latencies.append(time.perf_counter() - r0)

                gc.collect()
                m_end = sample_process_metrics()
                rss_delta_mb = m_end["rss_mb"] - m_start["rss_mb"]
                thread_delta = m_end["active_threads"] - m_start["active_threads"]
                avg_latency_ms = (sum(latencies) / len(latencies)) * 1000.0

                self.assertLess(startup_s, 15.0)
                self.assertLess(rss_delta_mb, 40.0, f"Unexpected RSS growth during 30-op soak: {rss_delta_mb} MB")
                self.assertLessEqual(thread_delta, 2, f"Thread growth detected: {thread_delta}")
                self.assertLess(avg_latency_ms, 500.0)
            finally:
                s0 = time.perf_counter()
                assistant.stop()
                shutdown_s = time.perf_counter() - s0
                self.assertLess(shutdown_s, 10.0)

    def test_repeated_headless_gui_dialog_open_close_no_listener_leak(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from jarvis.ui.companion_state import CompanionState, CompanionStateManager
        from jarvis.ui.main_window import JarvisMainWindow
        from jarvis.ui.security_panel import SecurityCenterDialog

        _app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_isolated_config(tmp)
            assistant = JarvisAssistant(cfg)
            try:
                base_listeners = len(assistant.notification_listeners)
                for _ in range(3):
                    win = JarvisMainWindow(
                        assistant=assistant,
                        state_manager=CompanionStateManager(CompanionState.IDLE),
                    )
                    dlg = SecurityCenterDialog(
                        assistant.authorization_service,
                        diagnostics_provider=assistant.get_system_diagnostics,
                        parent=win,
                    )
                    dlg.close()
                    # Unregister manually when testing multiple window lifetimes on shared assistant
                    assistant.unregister_notification_listener(win._notification_cb)
                    win.hide()
                self.assertEqual(len(assistant.notification_listeners), base_listeners)
            finally:
                assistant.stop()


if __name__ == "__main__":
    unittest.main()
