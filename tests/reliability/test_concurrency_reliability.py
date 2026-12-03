"""Stage 2: Concurrency, thread-safety, listener locking, and correlation isolation tests."""

from __future__ import annotations

import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from jarvis.agent.tool_registry import RiskLevel, ToolDefinition, ToolResult
from jarvis.core.assistant import JarvisAssistant
from tests.reliability.harness import make_isolated_config


class TestConcurrencyReliability(unittest.TestCase):
    """Stress shared mutable structures across concurrent threads."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg = make_isolated_config(self._tmp.name)
        self.assistant = JarvisAssistant(self.cfg)

    def tearDown(self):
        self.assistant.stop()
        self._tmp.cleanup()

    def test_concurrent_informational_requests_unique_correlations(self):
        prompts = [
            "what time is it",
            "check system status",
            "வணக்கம் ஜார்விஸ்",
            "नमस्ते जार्विस",
        ] * 4

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(self.assistant.process, prompts))

        self.assertEqual(len(results), len(prompts))
        cids = [r.metadata.get("correlation_id") for r in results]
        self.assertTrue(all(bool(c) for c in cids))
        self.assertEqual(len(set(cids)), len(cids))

    def test_concurrent_memory_reads_and_writes(self):
        def _writer(idx: int):
            return self.assistant.memory_service.remember(
                f"Concurrent project insight #{idx}: latency budget is under 50ms.",
                title=f"Insight {idx}",
                project_id="concurrency-proj",
            )

        def _reader(idx: int):
            return self.assistant.context_builder.assemble_context(
                user_query=f"latency budget #{idx}",
                session_id=f"sess_{idx}",
            )

        with ThreadPoolExecutor(max_workers=6) as pool:
            wfuts = [pool.submit(_writer, i) for i in range(10)]
            rfuts = [pool.submit(_reader, i) for i in range(10)]
            for f in wfuts + rfuts:
                res = f.result(timeout=15.0)
                self.assertIsNotNone(res)

    def test_concurrent_tool_registration_removal_and_catalog_listing(self):
        errors = []

        def _mutator(tid: int):
            try:
                for step in range(25):
                    name = f"dyn_rel_tool_{tid}_{step}"
                    self.assistant.tool_registry.register(
                        ToolDefinition(
                            name=name,
                            description="Temporary concurrency test tool",
                            input_schema={},
                            output_schema={"ok": {"type": "bool"}},
                            risk_level=RiskLevel.READ_ONLY,
                            is_read_only=True,
                            handler=lambda _p: ToolResult(success=True, output={"ok": True}),
                        )
                    )
                    _ = self.assistant.tool_registry.list_tool_names()
                    self.assistant.tool_registry.unregister(name)
            except Exception as exc:
                errors.append(exc)

        def _reader():
            try:
                for _ in range(40):
                    _ = self.assistant.tool_registry.get_tool_catalog_for_prompt()
                    _ = self.assistant.tool_registry.list_tools()
            except Exception as exc:
                errors.append(exc)

        threads = [
            threading.Thread(target=_mutator, args=(i,)) for i in range(3)
        ] + [threading.Thread(target=_reader) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15.0)
        self.assertEqual(errors, [])

    def test_concurrent_notification_listeners_and_emergencystop(self):
        received = []
        lock = threading.Lock()

        def _cb(payload: dict):
            with lock:
                received.append(payload)

        def _toggle_listeners():
            for _ in range(25):
                self.assistant.register_notification_listener(_cb)
                self.assistant._handle_monitoring_notification({"title": "Pulse", "severity": "LOW"})
                self.assistant.unregister_notification_listener(_cb)

        threads = [threading.Thread(target=_toggle_listeners) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)
        self.assertGreaterEqual(len(received), 1)


if __name__ == "__main__":
    unittest.main()
