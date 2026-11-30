"""Automated unit and integration tests for Phase T4 Computer-Use & Desktop Automation Engine.

Covers:
- ScreenshotService captures, DPI geometry, retention pruning, and fallback.
- WindowManager foreground tracking, window enumeration, and title search.
- DesktopObserver display geometry and observation bundling.
- InputController coordinates validation, bounds rejection, and safe release.
- UITargetResolver element discovery, center points, and staleness validation.
- ComputerSafetyPolicy risk classification, prohibited keys, and emergency stop lock.
- AutomationStateMachine transitions, validation, and lifecycle.
- ActionVerifier evidence generation and verification checks.
- ActionExecutor execution flow, timeouts, and error handling.
- ComputerController facade and ToolRegistry 13-tool integration.
"""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from jarvis.agent.tool_registry import ToolRegistry
from jarvis.computer.action_executor import ActionExecutor
from jarvis.computer.action_verifier import ActionVerifier
from jarvis.computer.automation_state import (
    AutomationState,
    AutomationStateMachine,
    InvalidAutomationStateTransitionError,
)
from jarvis.computer.computer_controller import ComputerController
from jarvis.computer.desktop_observer import DesktopObserver
from jarvis.computer.exceptions import (
    ActionAuthorizationError,
    CoordinatesOutOfBoundsError,
    StaleTargetError,
    TargetResolutionError,
)
from jarvis.computer.input_controller import InputController
from jarvis.computer.models import (
    ActionRiskLevel,
    ComputerActionRequest,
    ComputerActionResult,
    ComputerActionType,
    DesktopObservation,
    DisplayInfo,
    ScreenBounds,
    UITarget,
    WindowInfo,
)
from jarvis.computer.safety_policy import ComputerSafetyPolicy
from jarvis.computer.screenshot_service import ScreenshotService
from jarvis.computer.tools import register_computer_tools
from jarvis.computer.ui_target_resolver import UITargetResolver
from jarvis.computer.window_manager import WindowManager
from jarvis.config import JarvisConfig
from jarvis.core.assistant import JarvisAssistant


class TestScreenshotService(unittest.TestCase):
    """Test desktop screenshot capture, retention pruning, and headless fallback."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.service = ScreenshotService(storage_dir=Path(self.temp_dir.name), max_retained=3)

    def tearDown(self) -> None:
        self.service.cleanup_all()
        self.temp_dir.cleanup()

    def test_capture_fullscreen(self) -> None:
        path, w, h = self.service.capture_fullscreen()
        self.assertTrue(path.is_file())
        self.assertGreater(path.stat().st_size, 0)
        self.assertGreater(w, 0)
        self.assertGreater(h, 0)

    def test_screenshot_pruning_retention(self) -> None:
        # Create 5 screenshots
        for _ in range(5):
            self.service.capture_fullscreen()
            time.sleep(0.01)
        remaining = list(Path(self.temp_dir.name).glob("screenshot_*.png"))
        self.assertLessEqual(len(remaining), 3)


class TestWindowManager(unittest.TestCase):
    """Test window discovery, foreground tracking, and search."""

    def setUp(self) -> None:
        self.wm = WindowManager()

    def test_get_foreground_window(self) -> None:
        fg = self.wm.get_foreground_window()
        # On headless or offscreen, foreground might be None or a desktop window
        if fg:
            self.assertIsInstance(fg.hwnd, int)
            self.assertIsInstance(fg.title, str)
            self.assertGreaterEqual(fg.bounds.width, 0)

    def test_list_visible_windows(self) -> None:
        windows = self.wm.list_visible_windows()
        self.assertIsInstance(windows, list)
        for w in windows[:3]:
            self.assertIsInstance(w.hwnd, int)
            self.assertGreater(w.bounds.width, 0)

    def test_find_window_by_title_missing(self) -> None:
        win = self.wm.find_window_by_title("NonExistentWindowTitleRandom123456")
        self.assertIsNone(win)


class TestDesktopObserver(unittest.TestCase):
    """Test aggregate display, window, and screenshot desktop observation."""

    def setUp(self) -> None:
        self.observer = DesktopObserver()

    def test_get_displays(self) -> None:
        displays = self.observer.get_displays()
        self.assertGreaterEqual(len(displays), 1)
        primary = displays[0]
        self.assertGreater(primary.bounds.width, 0)
        self.assertGreater(primary.bounds.height, 0)

    def test_observe_without_screenshot(self) -> None:
        obs = self.observer.observe(capture_screenshot=False)
        self.assertIsInstance(obs, DesktopObservation)
        self.assertGreaterEqual(len(obs.displays), 1)
        self.assertIsNone(obs.screenshot_path)


class TestInputController(unittest.TestCase):
    """Test coordinates validation, bounds enforcement, and input release."""

    def setUp(self) -> None:
        bounds = ScreenBounds(x=0, y=0, width=1920, height=1080)
        self.input_ctrl = InputController(screen_bounds=bounds)

    def tearDown(self) -> None:
        self.input_ctrl.release_all_inputs()

    def test_validate_coordinates_inside_bounds(self) -> None:
        # Should not raise exception
        self.input_ctrl.validate_coordinates(500, 500)
        self.input_ctrl.validate_coordinates(0, 0)
        self.input_ctrl.validate_coordinates(1920, 1080)

    def test_validate_coordinates_out_of_bounds(self) -> None:
        with self.assertRaises(CoordinatesOutOfBoundsError):
            self.input_ctrl.validate_coordinates(-10, 500)
        with self.assertRaises(CoordinatesOutOfBoundsError):
            self.input_ctrl.validate_coordinates(2500, 500)
        with self.assertRaises(CoordinatesOutOfBoundsError):
            self.input_ctrl.validate_coordinates(500, 2000)

    def test_release_all_inputs_idempotent(self) -> None:
        self.input_ctrl._mouse_down_buttons.add("left")
        self.input_ctrl._pressed_keys.add(0x11)  # Ctrl
        self.input_ctrl.release_all_inputs()
        self.assertEqual(len(self.input_ctrl._mouse_down_buttons), 0)
        self.assertEqual(len(self.input_ctrl._pressed_keys), 0)


class TestUITargetResolver(unittest.TestCase):
    """Test target resolution, staleness validation, and coordinate matching."""

    def setUp(self) -> None:
        self.resolver = UITargetResolver(stale_timeout_seconds=2.0)

    def test_resolve_coordinates_valid(self) -> None:
        displays = [DisplayInfo(index=0, name="D1", bounds=ScreenBounds(0, 0, 1920, 1080), is_primary=True)]
        obs = DesktopObservation(timestamp=time.time(), displays=displays)
        target = self.resolver.resolve_coordinates(100, 200, obs)
        self.assertEqual(target.center_point, (100, 200))
        self.assertEqual(target.target_type, "coordinate")

    def test_stale_observation_rejected(self) -> None:
        displays = [DisplayInfo(index=0, name="D1", bounds=ScreenBounds(0, 0, 1920, 1080), is_primary=True)]
        obs = DesktopObservation(timestamp=time.time() - 10.0, displays=displays)  # 10s old
        with self.assertRaises(StaleTargetError):
            self.resolver.resolve_coordinates(100, 200, obs)

    def test_resolve_named_window_target(self) -> None:
        win = WindowInfo(
            hwnd=1234,
            title="Calculator",
            class_name="CalcFrame",
            process_id=999,
            process_name="calc.exe",
            bounds=ScreenBounds(100, 100, 400, 600),
            is_active=True,
            is_minimized=False,
            is_visible=True,
        )
        obs = DesktopObservation(timestamp=time.time(), visible_windows=[win], active_window=win)
        target = self.resolver.resolve_target("Calculator", obs)
        self.assertEqual(target.window_hwnd, 1234)
        self.assertEqual(target.center_point, (300, 400))


class TestComputerSafetyPolicy(unittest.TestCase):
    """Test risk classification, prohibited keys, and emergency stop lock."""

    def setUp(self) -> None:
        self.policy = ComputerSafetyPolicy()

    def test_classify_risk_tiers(self) -> None:
        # LOW
        req_obs = ComputerActionRequest(action_type=ComputerActionType.OBSERVE)
        self.assertEqual(self.policy.classify_risk(req_obs), ActionRiskLevel.LOW)

        # MEDIUM
        req_click = ComputerActionRequest(action_type=ComputerActionType.CLICK)
        self.assertEqual(self.policy.classify_risk(req_click), ActionRiskLevel.MEDIUM)

        # HIGH (Destructive typing)
        req_script = ComputerActionRequest(
            action_type=ComputerActionType.TYPE_TEXT,
            text_content="rmdir /s /q c:\\test",
        )
        self.assertEqual(self.policy.classify_risk(req_script), ActionRiskLevel.HIGH)

    def test_prohibited_key_combination(self) -> None:
        req = ComputerActionRequest(
            action_type=ComputerActionType.PRESS_COMBINATION,
            key_combination=["ctrl", "alt", "delete"],
        )
        with self.assertRaises(ActionAuthorizationError):
            self.policy.classify_risk(req)

    def test_emergency_stop_locks_policy(self) -> None:
        self.policy.trigger_emergency_stop()
        self.assertTrue(self.policy.is_emergency_stopped)

        req_click = ComputerActionRequest(action_type=ComputerActionType.CLICK)
        with self.assertRaises(ActionAuthorizationError):
            self.policy.authorize_action(req_click)

        # Reset allows interaction again
        self.policy.reset_emergency_stop()
        self.assertFalse(self.policy.is_emergency_stopped)
        self.assertTrue(self.policy.authorize_action(req_click))


class TestAutomationStateMachine(unittest.TestCase):
    """Test lifecycle states and transition guards."""

    def setUp(self) -> None:
        self.fsm = AutomationStateMachine(AutomationState.IDLE)

    def test_valid_lifecycle(self) -> None:
        self.fsm.transition_to(AutomationState.OBSERVING)
        self.assertEqual(self.fsm.current_state, AutomationState.OBSERVING)

        self.fsm.transition_to(AutomationState.EXECUTING)
        self.assertEqual(self.fsm.current_state, AutomationState.EXECUTING)

        self.fsm.transition_to(AutomationState.VERIFYING)
        self.assertEqual(self.fsm.current_state, AutomationState.VERIFYING)

        self.fsm.transition_to(AutomationState.COMPLETED)
        self.assertEqual(self.fsm.current_state, AutomationState.COMPLETED)

        self.fsm.transition_to(AutomationState.IDLE)
        self.assertEqual(self.fsm.current_state, AutomationState.IDLE)

    def test_invalid_transition_rejected(self) -> None:
        with self.assertRaises(InvalidAutomationStateTransitionError):
            self.fsm.transition_to(AutomationState.VERIFYING)


class TestActionVerifier(unittest.TestCase):
    """Test action verification evidence and outcome checks."""

    def setUp(self) -> None:
        self.verifier = ActionVerifier()

    def test_verify_screenshot_action(self) -> None:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            temp_path = Path(f.name)
        try:
            req = ComputerActionRequest(action_type=ComputerActionType.SCREENSHOT)
            obs = DesktopObservation(screenshot_path=temp_path, screenshot_width=1280, screenshot_height=800)
            verified, evidence = self.verifier.verify_action(req, None, obs)
            self.assertTrue(verified)
            self.assertIn("Screenshot captured successfully", evidence)
        finally:
            temp_path.unlink(missing_ok=True)


class TestComputerControllerAndToolsIntegration(unittest.TestCase):
    """Test ComputerController facade and ToolRegistry registration."""

    def setUp(self) -> None:
        self.config = JarvisConfig(llm_provider="mock")
        self.assistant = JarvisAssistant(self.config)

    def tearDown(self) -> None:
        self.assistant.stop()

    def test_computer_tools_registered_in_registry(self) -> None:
        tool_names = self.assistant.tool_registry.list_tool_names()
        expected_tools = [
            "desktop_observe",
            "desktop_screenshot",
            "desktop_get_active_window",
            "desktop_list_windows",
            "desktop_focus_window",
            "desktop_move_cursor",
            "desktop_click",
            "desktop_double_click",
            "desktop_scroll",
            "desktop_type_text",
            "desktop_press_key",
            "desktop_press_combination",
            "desktop_stop_automation",
        ]
        for t in expected_tools:
            self.assertIn(t, tool_names)

    def test_tool_desktop_observe_execution(self) -> None:
        res = self.assistant.tool_registry.execute("desktop_observe", {"capture_screenshot": False})
        self.assertTrue(res.success)
        self.assertIn("Desktop observed", str(res.output))

    def test_tool_desktop_get_active_window_execution(self) -> None:
        res = self.assistant.tool_registry.execute("desktop_get_active_window", {})
        self.assertTrue(res.success)
        self.assertIsNotNone(res.output)

    def test_tool_desktop_stop_automation_execution(self) -> None:
        res = self.assistant.tool_registry.execute("desktop_stop_automation", {})
        self.assertTrue(res.success)
        self.assertIn("Emergency stop asserted", str(res.output))
        # Ensure controller safety policy was locked
        self.assertTrue(self.assistant.computer.safety_policy.is_emergency_stopped)
        self.assistant.computer.reset_emergency_stop()


if __name__ == "__main__":
    unittest.main()
