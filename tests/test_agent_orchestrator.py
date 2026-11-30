"""Unit tests for JARVIS Unified Agent Orchestrator and Context Builder."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict

from jarvis.agent.context_builder import ContextBuilder
from jarvis.agent.orchestrator import AgentOrchestrator, OrchestratorResult
from jarvis.agent.standard_tools import register_standard_tools
from jarvis.agent.tool_registry import RiskLevel, ToolDefinition, ToolRegistry, ToolResult
from jarvis.ai.local_provider import LocalRuleBasedProvider
from jarvis.automation.permissions import SecurityGate
from jarvis.core.conversation_manager import ConversationManager
from jarvis.core.intent_router import IntentRouter
from jarvis.languages.policies import LanguagePolicyManager
from jarvis.memory.database import DatabaseManager
from jarvis.memory.repository import MemoryRepository
from jarvis.utils.diagnostics import get_system_vitals


class TestAgentContextBuilder(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_ctx.db"
        self.db = DatabaseManager(self.db_path)
        self.memory = MemoryRepository(self.db)
        self.conv_manager = ConversationManager(self.memory)
        self.builder = ContextBuilder(self.memory, self.conv_manager)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_xml_structured_system_prompt_generation(self):
        ctx = self.builder.assemble_context(
            user_query="What is the weather today?",
            target_language="en",
            tool_catalog_prompt="- tell_time: Report time",
        )
        prompt = ctx.system_prompt
        self.assertIn("<system_identity>", prompt)
        self.assertIn("</system_identity>", prompt)
        self.assertIn("<system_telemetry>", prompt)
        self.assertIn("</system_telemetry>", prompt)
        self.assertIn("<available_tools>", prompt)
        self.assertIn("- tell_time: Report time", prompt)
        self.assertIn("<instructions>", prompt)

    def test_persistent_memory_grounding_in_context(self):
        # Save a fact into persistent memory
        self.memory.save_note(
            content="Server rack IP is 192.168.1.105 with SSH on port 2222",
            title="Server Config",
        )

        # Assemble context with query referencing the note
        ctx = self.builder.assemble_context(
            user_query="What is the server rack IP address?",
            target_language="en",
        )
        self.assertIn("<retrieved_persistent_memory>", ctx.system_prompt)
        self.assertIn("192.168.1.105", ctx.system_prompt)
        self.assertEqual(len(ctx.retrieved_notes), 1)


class TestAgentOrchestrator(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_orch.db"
        self.db = DatabaseManager(self.db_path)
        self.memory = MemoryRepository(self.db)
        self.conv_manager = ConversationManager(self.memory)
        self.policy_manager = LanguagePolicyManager(default_fallback="en")
        self.router = IntentRouter()
        self.security = SecurityGate(allowed_apps=["notepad", "calc"], require_confirmation=True)
        self.tools = ToolRegistry()
        self.context_builder = ContextBuilder(self.memory, self.conv_manager)
        self.providers = {"mock": LocalRuleBasedProvider()}

        self.orchestrator = AgentOrchestrator(
            tool_registry=self.tools,
            context_builder=self.context_builder,
            intent_router=self.router,
            security_gate=self.security,
            memory=self.memory,
            conv_manager=self.conv_manager,
            policy_manager=self.policy_manager,
            providers=self.providers,
            get_active_provider_name=lambda: "mock",
            max_input_length=8000,
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_oversized_query_rejection(self):
        huge_text = "x" * 8500
        res = self.orchestrator.process(huge_text)
        self.assertIn("exceeds maximum allowable length", res.text)
        self.assertIn("8000 characters", res.text)

    def test_empty_query_greeting(self):
        res_en = self.orchestrator.process("", detected_language="en")
        self.assertIn("I am listening, Sir", res_en.text)

        res_ta = self.orchestrator.process("", detected_language="ta")
        self.assertIn("நான் கேட்கிறேன்", res_ta.text)

        res_hi = self.orchestrator.process("", detected_language="hi")
        self.assertIn("मैं सुन रहा हूँ", res_hi.text)

    def test_fast_path_tool_execution(self):
        # Register test tool matching an intent
        self.tools.register(
            ToolDefinition(
                name="tell_time",
                description="Report time",
                input_schema={"language": {"type": "str", "required": False}},
                output_schema={"text": {"type": "str"}},
                handler=lambda p: ToolResult(success=True, output="12:00 PM Test Time"),
            )
        )
        res = self.orchestrator.process("what time is it")
        self.assertEqual(res.text, "12:00 PM Test Time")
        self.assertIsNotNone(res.tool_result)
        self.assertTrue(res.tool_result.success)

        # Audit check
        audits = self.memory.get_recent_audits(limit=1)
        self.assertEqual(audits[0]["action_type"], "tell_time")
        self.assertEqual(audits[0]["status"], "executed")

    def test_confirmation_required_lifecycle(self):
        # Sensitive action intent (e.g. system_shutdown)
        res = self.orchestrator.process("shutdown system")
        self.assertTrue(res.requires_confirmation)
        self.assertIsNotNone(res.pending_action)
        self.assertIn("SECURITY CONFIRMATION REQUIRED", res.text)
        self.assertIsNotNone(self.security.pending_action)

        # Rejection
        cancel_res = self.orchestrator.process("no, cancel that")
        self.assertIn("canceled", cancel_res.text.lower())
        self.assertIsNone(self.security.pending_action)

        # Trigger again and accept
        self.orchestrator.process("shutdown system")
        self.security.pending_action.executor = lambda: "Shutdown simulated safely."
        confirm_res = self.orchestrator.process("yes, confirm")
        self.assertIn("Confirmed and executed", confirm_res.text)
        self.assertIsNone(self.security.pending_action)

    def test_general_ai_reasoning_and_memory_persistence(self):
        res = self.orchestrator.process("Hello JARVIS")
        self.assertIn("Good day", res.text)
        self.assertEqual(res.provider_name, "mock")

        # Verify conversation history was persisted
        history = self.conv_manager.get_recent_history(limit=5)
        self.assertGreaterEqual(len(history), 2)
        self.assertEqual(history[-2]["content"], "Hello JARVIS")
        self.assertIn("Good day", history[-1]["content"])


if __name__ == "__main__":
    unittest.main()
