"""Standard Computer-Use and Desktop Automation Tools for ToolRegistry."""

from __future__ import annotations

import logging
from typing import Any, Dict

from jarvis.agent.tool_registry import RiskLevel, ToolDefinition, ToolRegistry, ToolResult

logger = logging.getLogger("jarvis.computer.tools")


def register_computer_tools(tools: ToolRegistry, assistant: Any) -> None:
    """Register desktop observation and computer interaction tools into the ToolRegistry."""

    # Lazily ensure assistant has computer_controller
    if not hasattr(assistant, "computer") or assistant.computer is None:
        from jarvis.computer.computer_controller import ComputerController
        assistant.computer = ComputerController(
            security_gate=assistant.security,
            allowed_apps=assistant.config.allowed_applications,
        )

    # 1. desktop_observe
    def _observe_handler(params: Dict[str, Any]) -> ToolResult:
        capture = params.get("capture_screenshot", True)
        obs = assistant.computer.observe(capture_screenshot=capture)
        summary = (
            f"Desktop observed: {len(obs.displays)} displays, "
            f"{len(obs.visible_windows)} visible windows. "
            f"Active window: '{obs.active_window.title if obs.active_window else 'None'}'."
        )
        return ToolResult(
            success=True,
            output=summary,
            metadata={
                "screenshot_path": str(obs.screenshot_path) if obs.screenshot_path else None,
                "display_count": len(obs.displays),
                "visible_windows": [w.title for w in obs.visible_windows[:5]],
            },
        )

    tools.register(
        ToolDefinition(
            name="desktop_observe",
            description="Capture observation snapshot of the Windows desktop including active window and displays.",
            input_schema={"capture_screenshot": {"type": "bool", "required": False}},
            output_schema={"summary": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_observe_handler,
        )
    )

    # 2. desktop_screenshot
    def _screenshot_handler(params: Dict[str, Any]) -> ToolResult:
        path, w, h = assistant.computer.capture_screenshot()
        return ToolResult(
            success=True,
            output=f"Screenshot captured: {w}x{h} saved to {path.name}",
            metadata={"path": str(path), "width": w, "height": h},
        )

    tools.register(
        ToolDefinition(
            name="desktop_screenshot",
            description="Capture a full desktop screenshot and save to temporary storage.",
            input_schema={},
            output_schema={"path": {"type": "str"}, "width": {"type": "int"}, "height": {"type": "int"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_screenshot_handler,
        )
    )

    # 3. desktop_get_active_window
    def _get_active_window_handler(params: Dict[str, Any]) -> ToolResult:
        win = assistant.computer.get_active_window()
        if not win:
            return ToolResult(success=True, output="No active foreground window found.")
        msg = f"Active window: '{win.title}' (HWND: {win.hwnd}, Process ID: {win.process_id}, Bounds: {win.bounds.width}x{win.bounds.height})"
        return ToolResult(
            success=True,
            output=msg,
            metadata={"hwnd": win.hwnd, "title": win.title, "pid": win.process_id},
        )

    tools.register(
        ToolDefinition(
            name="desktop_get_active_window",
            description="Inspect the title, coordinates, and metadata of the current foreground application window.",
            input_schema={},
            output_schema={"title": {"type": "str"}, "hwnd": {"type": "int"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_get_active_window_handler,
        )
    )

    # 4. desktop_list_windows
    def _list_windows_handler(params: Dict[str, Any]) -> ToolResult:
        windows = assistant.computer.list_windows()
        titles = [w.title for w in windows if w.title.strip()]
        msg = f"Found {len(titles)} open desktop windows: {', '.join(titles[:7])}"
        return ToolResult(
            success=True,
            output=msg,
            metadata={"count": len(titles), "windows": titles},
        )

    tools.register(
        ToolDefinition(
            name="desktop_list_windows",
            description="Enumerate all open, visible top-level desktop windows.",
            input_schema={},
            output_schema={"windows": {"type": "list"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_list_windows_handler,
        )
    )

    # 5. desktop_focus_window
    def _focus_window_handler(params: Dict[str, Any]) -> ToolResult:
        title = params.get("window_title", "")
        res = assistant.computer.focus_window(title)
        return ToolResult(success=res.success, output=res.message, error=res.error)

    tools.register(
        ToolDefinition(
            name="desktop_focus_window",
            description="Activate and bring an open application window to the foreground by title.",
            input_schema={"window_title": {"type": "str", "required": True}},
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.REVERSIBLE,
            handler=_focus_window_handler,
        )
    )

    # 6. desktop_move_cursor
    def _move_cursor_handler(params: Dict[str, Any]) -> ToolResult:
        x = params.get("x", 0)
        y = params.get("y", 0)
        res = assistant.computer.move_cursor(x, y)
        return ToolResult(success=res.success, output=res.message, error=res.error)

    tools.register(
        ToolDefinition(
            name="desktop_move_cursor",
            description="Move mouse cursor to verified screen coordinates (x, y).",
            input_schema={"x": {"type": "int", "required": True}, "y": {"type": "int", "required": True}},
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.REVERSIBLE,
            handler=_move_cursor_handler,
        )
    )

    # 7. desktop_click
    def _click_handler(params: Dict[str, Any]) -> ToolResult:
        x = params.get("x")
        y = params.get("y")
        res = assistant.computer.click(x, y)
        return ToolResult(success=res.success, output=res.message, error=res.error)

    tools.register(
        ToolDefinition(
            name="desktop_click",
            description="Click left mouse button at current position or specified coordinates.",
            input_schema={"x": {"type": "int", "required": False}, "y": {"type": "int", "required": False}},
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.REVERSIBLE,
            handler=_click_handler,
        )
    )

    # 8. desktop_double_click
    def _double_click_handler(params: Dict[str, Any]) -> ToolResult:
        x = params.get("x")
        y = params.get("y")
        res = assistant.computer.double_click(x, y)
        return ToolResult(success=res.success, output=res.message, error=res.error)

    tools.register(
        ToolDefinition(
            name="desktop_double_click",
            description="Double-click left mouse button at current position or specified coordinates.",
            input_schema={"x": {"type": "int", "required": False}, "y": {"type": "int", "required": False}},
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.REVERSIBLE,
            handler=_double_click_handler,
        )
    )

    # 9. desktop_scroll
    def _scroll_handler(params: Dict[str, Any]) -> ToolResult:
        amount = params.get("amount", 1)
        res = assistant.computer.scroll(amount)
        return ToolResult(success=res.success, output=res.message, error=res.error)

    tools.register(
        ToolDefinition(
            name="desktop_scroll",
            description="Scroll vertical mouse wheel by specified notches (positive for up, negative for down).",
            input_schema={"amount": {"type": "int", "required": True}},
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.REVERSIBLE,
            handler=_scroll_handler,
        )
    )

    # 10. desktop_type_text
    def _type_text_handler(params: Dict[str, Any]) -> ToolResult:
        text = params.get("text", "")
        res = assistant.computer.type_text(text)
        return ToolResult(success=res.success, output=res.message, error=res.error)

    tools.register(
        ToolDefinition(
            name="desktop_type_text",
            description="Type text string into currently focused application input field.",
            input_schema={"text": {"type": "str", "required": True}},
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.REVERSIBLE,
            handler=_type_text_handler,
        )
    )

    # 11. desktop_press_key
    def _press_key_handler(params: Dict[str, Any]) -> ToolResult:
        key = params.get("key", "")
        res = assistant.computer.press_key(key)
        return ToolResult(success=res.success, output=res.message, error=res.error)

    tools.register(
        ToolDefinition(
            name="desktop_press_key",
            description="Press and release a keyboard key (e.g., 'enter', 'tab', 'esc', 'down').",
            input_schema={"key": {"type": "str", "required": True}},
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.REVERSIBLE,
            handler=_press_key_handler,
        )
    )

    # 12. desktop_press_combination
    def _press_combination_handler(params: Dict[str, Any]) -> ToolResult:
        keys = params.get("keys", [])
        res = assistant.computer.press_combination(keys)
        return ToolResult(success=res.success, output=res.message, error=res.error)

    tools.register(
        ToolDefinition(
            name="desktop_press_combination",
            description="Press an approved keyboard key combination (e.g. ['ctrl', 's'], ['alt', 'tab']).",
            input_schema={"keys": {"type": "list", "required": True}},
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.REVERSIBLE,
            handler=_press_combination_handler,
        )
    )

    # 13. desktop_stop_automation (Emergency Stop)
    def _stop_automation_handler(params: Dict[str, Any]) -> ToolResult:
        res = assistant.computer.emergency_stop()
        return ToolResult(success=True, output=res.message)

    tools.register(
        ToolDefinition(
            name="desktop_stop_automation",
            description="Emergency stop: immediately halt in-flight desktop automation and release held mouse/keyboard inputs.",
            input_schema={},
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_stop_automation_handler,
        )
    )

    logger.info("Registered 13 Computer-Use tools in ToolRegistry.")
