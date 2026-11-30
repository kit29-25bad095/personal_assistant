"""Unit tests for JARVIS Tool Registry, Schemas, Risk Tiers, and Execution Verification."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict

from jarvis.agent.standard_tools import register_standard_tools
from jarvis.agent.tool_registry import (
    RiskLevel,
    ToolDefinition,
    ToolRegistry,
    ToolResult,
)
from jarvis.config import JarvisConfig
from jarvis.core.assistant import JarvisAssistant


class TestToolRegistry(unittest.TestCase):
    def setUp(self):
        self.registry = ToolRegistry()

    def test_tool_registration_and_lookup(self):
        tool = ToolDefinition(
            name="echo_tool",
            description="Echoes input text back.",
            input_schema={"message": {"type": "str", "required": True}},
            output_schema={"echo": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            handler=lambda params: ToolResult(success=True, output=params["message"]),
        )
        self.registry.register(tool)

        # Lookup is case-insensitive
        self.assertIsNotNone(self.registry.get("echo_tool"))
        self.assertIsNotNone(self.registry.get("ECHO_TOOL"))
        self.assertEqual(len(self.registry.list_tools()), 1)
        self.assertIn("echo_tool", self.registry.list_tool_names())

        # Unregister
        unreg = self.registry.unregister("echo_tool")
        self.assertTrue(unreg)
        self.assertIsNone(self.registry.get("echo_tool"))
        self.assertFalse(self.registry.unregister("non_existent"))

    def test_empty_tool_name_rejection(self):
        with self.assertRaises(ValueError):
            self.registry.register(
                ToolDefinition(
                    name="   ",
                    description="Empty",
                    input_schema={},
                    output_schema={},
                )
            )

    def test_argument_schema_validation(self):
        tool = ToolDefinition(
            name="math_add",
            description="Adds two numbers.",
            input_schema={
                "a": {"type": "int", "required": True},
                "b": {"type": "int", "required": True},
                "label": {"type": "str", "required": False},
            },
            output_schema={"result": {"type": "int"}},
            risk_level=RiskLevel.READ_ONLY,
            handler=lambda p: ToolResult(success=True, output=p["a"] + p["b"]),
        )
        self.registry.register(tool)

        # Missing required parameter
        valid, err = self.registry.validate_arguments("math_add", {"a": 10})
        self.assertFalse(valid)
        self.assertIn("Missing required parameter 'b'", err)

        # Invalid type
        valid2, err2 = self.registry.validate_arguments("math_add", {"a": "not_an_int", "b": 5})
        self.assertFalse(valid2)
        self.assertIn("must be an integer", err2)

        # Valid arguments
        valid3, err3 = self.registry.validate_arguments("math_add", {"a": 10, "b": 20, "label": "sum"})
        self.assertTrue(valid3)
        self.assertIsNone(err3)

    def test_execution_timing_and_output(self):
        tool = ToolDefinition(
            name="quick_calc",
            description="Performs calculation.",
            input_schema={"val": {"type": "int", "required": True}},
            output_schema={"result": {"type": "int"}},
            risk_level=RiskLevel.READ_ONLY,
            handler=lambda p: ToolResult(success=True, output=p["val"] * 2),
        )
        self.registry.register(tool)

        res = self.registry.execute("quick_calc", {"val": 21})
        self.assertTrue(res.success)
        self.assertEqual(res.output, 42)
        self.assertGreaterEqual(res.execution_time_seconds, 0.0)
        self.assertTrue(res.is_verified)

    def test_execution_unknown_tool_and_missing_handler(self):
        res = self.registry.execute("unknown_tool", {})
        self.assertFalse(res.success)
        self.assertIn("not registered", res.error)

        tool_no_handler = ToolDefinition(
            name="no_handler",
            description="Has no handler",
            input_schema={},
            output_schema={},
        )
        self.registry.register(tool_no_handler)
        res2 = self.registry.execute("no_handler", {})
        self.assertFalse(res2.success)
        self.assertIn("no registered execution handler", res2.error)

    def test_execution_exception_handling(self):
        def _exploding_handler(params: Dict[str, Any]) -> ToolResult:
            raise RuntimeError("Hardware sensor failure simulation.")

        tool = ToolDefinition(
            name="exploding_tool",
            description="Always raises",
            input_schema={},
            output_schema={},
            handler=_exploding_handler,
        )
        self.registry.register(tool)

        res = self.registry.execute("exploding_tool", {})
        self.assertFalse(res.success)
        self.assertIn("Hardware sensor failure simulation", res.error)
        self.assertFalse(res.is_verified)

    def test_post_execution_verifier_hook(self):
        state = {"count": 0}

        def _handler(p: Dict[str, Any]) -> ToolResult:
            state["count"] += p.get("step", 1)
            return ToolResult(success=True, output=state["count"], metadata={"step": p.get("step", 1)})

        def _verifier(p: Dict[str, Any], r: ToolResult) -> bool:
            return state["count"] > 0 and r.metadata.get("step") == 5

        tool = ToolDefinition(
            name="counter",
            description="Increments counter.",
            input_schema={"step": {"type": "int", "required": True}},
            output_schema={"count": {"type": "int"}},
            handler=_handler,
            verifier=_verifier,
        )
        self.registry.register(tool)

        # Successful execution, but verifier fails condition
        res1 = self.registry.execute("counter", {"step": 2})
        self.assertTrue(res1.success)
        self.assertFalse(res1.is_verified)

        # Successful execution and verifier succeeds
        res2 = self.registry.execute("counter", {"step": 5})
        self.assertTrue(res2.success)
        self.assertTrue(res2.is_verified)

    def test_tool_catalog_prompt_generation(self):
        self.registry.register(
            ToolDefinition(
                name="disk_check",
                description="Checks disk space",
                input_schema={"drive": {"type": "str", "required": True}},
                output_schema={"free": {"type": "int"}},
                risk_level=RiskLevel.READ_ONLY,
            )
        )
        catalog = self.registry.get_tool_catalog_for_prompt()
        self.assertIn("- disk_check: Checks disk space", catalog)
        self.assertIn("drive: str (required)", catalog)
        self.assertIn("Risk: read_only", catalog)


class TestStandardToolsIntegration(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(self.temp_dir.name) / "test_standard_tools.db"
        self.config = JarvisConfig(llm_provider="mock", db_path=db_path)
        self.assistant = JarvisAssistant(self.config)
        self.tools = self.assistant.tool_registry

    def tearDown(self):
        self.assistant.stop()
        self.temp_dir.cleanup()

    def test_standard_tools_registered(self):
        expected_tools = [
            "tell_time",
            "tell_date",
            "system_status",
            "show_help",
            "open_notepad",
            "open_calculator",
            "open_website",
            "save_note",
            "retrieve_notes",
            "create_reminder",
            "list_reminders",
            "cancel_reminder",
            "start_developer_agent",
            "stop_speaking",
            "translate_text",
            "system_shutdown",
            "system_restart",
            "clear_memory",
            "clean_system_cache",
        ]
        registered = self.tools.list_tool_names()
        for t in expected_tools:
            self.assertIn(t, registered, f"Standard tool '{t}' missing from ToolRegistry.")

    def test_read_only_tools_execution(self):
        # Time
        time_res = self.tools.execute("tell_time", {"language": "en"})
        self.assertTrue(time_res.success)
        self.assertIn("current time is", str(time_res.output).lower())

        # Date
        date_res = self.tools.execute("tell_date", {"language": "en"})
        self.assertTrue(date_res.success)
        self.assertIn("today is", str(date_res.output).lower())

        # System Status
        status_res = self.tools.execute("system_status", {})
        self.assertTrue(status_res.success)
        self.assertIn("JARVIS System Vitals", str(status_res.output))

    def test_note_and_reminder_tool_execution_and_verification(self):
        # Save Note
        note_res = self.tools.execute("save_note", {"content": "Buy new server rack", "language": "en"})
        self.assertTrue(note_res.success)
        self.assertTrue(note_res.is_verified)
        self.assertIn("saved and stored in persistent memory", str(note_res.output))

        # Retrieve Notes
        retrieve_res = self.tools.execute("retrieve_notes", {"limit": 5})
        self.assertTrue(retrieve_res.success)
        self.assertIn("Buy new server rack", str(retrieve_res.output))

        # Create Reminder
        rem_res = self.tools.execute(
            "create_reminder",
            {"raw_query": "remind me in 20 minutes to submit taxes", "language": "en"},
        )
        self.assertTrue(rem_res.success)
        self.assertIn("scheduled for", str(rem_res.output).lower())
        rem_id = rem_res.metadata["reminder_id"]

        # List Reminders
        list_res = self.tools.execute("list_reminders", {"language": "en"})
        self.assertTrue(list_res.success)
        self.assertIn("submit taxes", str(list_res.output))

        # Cancel Reminder
        cancel_res = self.tools.execute("cancel_reminder", {"reminder_id": rem_id, "language": "en"})
        self.assertTrue(cancel_res.success)
        self.assertIn("cancelled", str(cancel_res.output).lower())


if __name__ == "__main__":
    unittest.main()
