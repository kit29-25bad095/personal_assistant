"""Discovers and matches registered capabilities from ToolRegistry to plan steps."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from jarvis.agent.tool_registry import ToolDefinition, ToolRegistry
from jarvis.planner.exceptions import UnsupportedStepError

logger = logging.getLogger("jarvis.planner.tool_selector")


class ToolSelector:
    """Discovers and validates tools from the actual ToolRegistry instance."""

    def __init__(self, tool_registry: ToolRegistry) -> None:
        self.tool_registry = tool_registry

    def find_tool_for_action(
        self,
        action_intent: str,
        preferred_tool_name: Optional[str] = None,
    ) -> Optional[ToolDefinition]:
        """Find an existing registered tool that satisfies the step objective."""
        # 1. Direct tool name lookup if specified
        if preferred_tool_name:
            t = self.tool_registry.get(preferred_tool_name)
            if t:
                return t

        norm = action_intent.lower()

        # Semantic matching against real registered tool names in registry
        if "open notepad" in norm or "launch notepad" in norm:
            return self.tool_registry.get("open_notepad")

        if "open calculator" in norm or "launch calc" in norm:
            return self.tool_registry.get("open_calculator")

        if "open browser" in norm or "open website" in norm:
            return self.tool_registry.get("open_website")

        if "screenshot" in norm:
            return self.tool_registry.get("desktop_screenshot")

        if "observe" in norm or "desktop" in norm:
            return self.tool_registry.get("desktop_observe")

        if "active window" in norm or "foreground" in norm:
            return self.tool_registry.get("desktop_get_active_window")

        if "list windows" in norm or "check windows" in norm or "windows open" in norm:
            return self.tool_registry.get("desktop_list_windows")

        if "focus" in norm or "switch to" in norm:
            return self.tool_registry.get("desktop_focus_window")

        if "click" in norm:
            return self.tool_registry.get("desktop_click")

        if "type" in norm or "write" in norm:
            return self.tool_registry.get("desktop_type_text")

        if "key combination" in norm or "shortcut" in norm:
            return self.tool_registry.get("desktop_press_combination")

        if "press key" in norm or "key" in norm:
            return self.tool_registry.get("desktop_press_key")

        if "scroll" in norm:
            return self.tool_registry.get("desktop_scroll")

        if "remind" in norm:
            return self.tool_registry.get("set_reminder")

        if "note" in norm:
            return self.tool_registry.get("add_note")

        if "status" in norm or "vitals" in norm or "cpu" in norm:
            return self.tool_registry.get("system_status")

        if "emergency stop" in norm or "stop automation" in norm:
            return self.tool_registry.get("desktop_stop_automation")

        return None

    def validate_tool_inputs(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
    ) -> Tuple[bool, Optional[str]]:
        """Validate proposed arguments against registered input schema."""
        return self.tool_registry.validate_arguments(tool_name, arguments)
