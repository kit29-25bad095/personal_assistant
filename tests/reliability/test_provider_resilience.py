"""Stage 6b & 7: AI provider failure & local HTTP fault server resilience tests."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from jarvis.ai.base import LLMResponse
from jarvis.core.assistant import JarvisAssistant
from jarvis.integrations.models import CircuitState, ErrorCategory
from tests.reliability.harness import local_fault_http_server, make_isolated_config


class TestProviderAndNetworkResilience(unittest.TestCase):
    """Validate Ollama failures, unauthorized cloud non-fallback, and REST fault resilience."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg = make_isolated_config(self._tmp.name)
        self.assistant = JarvisAssistant(self.cfg)

    def tearDown(self):
        self.assistant.stop()
        self._tmp.cleanup()

    def test_ollama_timeout_malformed_response_and_no_unconfigured_cloud_fallback(self):
        # Point ollama to unavailable port, keep openai/groq unset
        self.assertNotIn("openai", self.assistant.providers)
        self.assertNotIn("groq", self.assistant.providers)

        bad_ollama = MagicMock()
        bad_ollama.is_available.return_value = True
        bad_ollama.generate.side_effect = TimeoutError("Ollama request timed out")
        self.assistant.providers["ollama"] = bad_ollama
        self.assistant.config.llm_provider = "ollama"

        res = self.assistant.process("Explain why gravity pulls objects down briefly.")
        self.assertEqual(res.provider_name, "mock")
        self.assertTrue(bool(res.text))

        # Invalid/empty LLMResponse also falls back to mock cleanly
        bad_ollama.generate.side_effect = None
        bad_ollama.generate.return_value = LLMResponse(
            text="", provider_name="ollama", model_name="broken", success=False
        )
        res2 = self.assistant.process("Explain what photosynthesis does briefly.")
        self.assertEqual(res2.provider_name, "mock")
        self.assertTrue(bool(res2.text))

    def test_http_fault_statuses_malformed_json_and_circuit_breaker_open(self):
        state = {"mode": "500", "calls": 0}

        def _handler(req):
            state["calls"] += 1
            mode = state["mode"]
            if mode in ("400", "401", "403", "429", "500"):
                code = int(mode)
                req.send_response(code)
                if mode == "429":
                    req.send_header("Retry-After", "0")
                req.send_header("Content-Type", "application/json")
                req.end_headers()
                req.wfile.write(b'{"error":"simulated http failure"}')
            elif mode == "bad_json":
                req.send_response(200)
                req.end_headers()
                req.wfile.write(b"{not-valid-json")
            elif mode == "empty":
                req.send_response(200)
                req.end_headers()
            elif mode == "slow":
                time.sleep(0.35)
                req.send_response(200)
                req.end_headers()
                req.wfile.write(b'{"ok": true}')
            else:
                req.send_response(200)
                req.send_header("Content-Type", "application/json")
                req.end_headers()
                req.wfile.write(b'{"status":"healthy"}')

        with local_fault_http_server(_handler) as base_url:
            manifest = json.dumps(
                {
                    "integration_id": "ext.fault_http",
                    "display_name": "Fault Injection REST",
                    "version": "1.0.0",
                    "provider": "FaultTest",
                    "required_permissions": ["external.read", "external.write"],
                    "capabilities": [
                        {
                            "capability_id": "read_ping",
                            "tool_name": "fault_read_ping",
                            "description": "Idempotent GET check",
                            "risk_level": "READ_ONLY",
                            "required_permissions": ["external.read"],
                            "is_read_only": True,
                            "timeout_seconds": 0.15,
                        },
                        {
                            "capability_id": "write_op",
                            "tool_name": "fault_write_op",
                            "description": "Non-idempotent POST write",
                            "risk_level": "MEDIUM",
                            "required_permissions": ["external.write"],
                            "is_read_only": False,
                            "is_reversible": False,
                            "timeout_seconds": 0.15,
                        },
                    ],
                }
            )
            svc = self.assistant.integration_service
            svc.register_declarative_rest_integration(
                manifest,
                base_url=base_url,
                endpoint_map={"read_ping": ("GET", "/ping"), "write_op": ("POST", "/write")},
            )
            svc.permissions.grant_scope("ext.fault_http", "external.read")
            svc.permissions.grant_scope("ext.fault_http", "external.write")

            # Verify HTTP 400, 401, 403, bad_json, empty, slow timeout, 500 -> breaker OPEN
            for err_mode in ("400", "401", "403", "bad_json", "empty", "slow"):
                state["mode"] = err_mode
                out = svc.execute("ext.fault_http", "read_ping", {}, timeout_override=0.15)
                self.assertFalse(out.success)

            # Non-idempotent POST timeout yields conservative non-success and does NOT retry blindly
            state["mode"] = "slow"
            state["calls"] = 0
            w_out = svc.execute("ext.fault_http", "write_op", {"payload": "once"}, timeout_override=0.1)
            self.assertFalse(w_out.success)
            self.assertIn(
                w_out.error_category,
                (ErrorCategory.UNKNOWN_OUTCOME, ErrorCategory.TIMEOUT, ErrorCategory.PROVIDER_UNAVAILABLE),
            )
            self.assertLessEqual(state["calls"], 1)

            # Drive 500s to trip CircuitBreaker to OPEN
            state["mode"] = "500"
            for _ in range(5):
                svc.execute("ext.fault_http", "read_ping", {}, timeout_override=0.2)
            cb = svc.circuit_breaker.get_state("ext.fault_http")
            self.assertEqual(cb, CircuitState.OPEN)

        # Refused connection on closed ephemeral port never crashes app
        refused_out = self.assistant.integration_service.execute("ext.fault_http", "read_ping", {}, timeout_override=0.2)
        self.assertFalse(refused_out.success)


if __name__ == "__main__":
    unittest.main()
