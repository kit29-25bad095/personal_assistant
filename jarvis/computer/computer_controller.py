"""Unified public controller for Personal JARVIS Windows desktop computer-use."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import List, Optional, Tuple

from jarvis.computer.action_executor import ActionExecutor
from jarvis.computer.action_verifier import ActionVerifier
from jarvis.computer.automation_state import AutomationState, AutomationStateMachine
from jarvis.computer.desktop_observer import DesktopObserver
from jarvis.computer.input_controller import InputController
from jarvis.computer.models import (
    ActionRiskLevel,
    ComputerActionRequest,
    ComputerActionResult,
    ComputerActionType,
    DesktopObservation,
    DisplayInfo,
    UITarget,
    WindowInfo,
)
from jarvis.computer.safety_policy import ComputerSafetyPolicy
from jarvis.computer.screenshot_service import ScreenshotService
from jarvis.computer.ui_target_resolver import UITargetResolver
from jarvis.computer.window_manager import WindowManager
from jarvis.automation.permissions import SecurityGate

logger = logging.getLogger("jarvis.computer.computer_controller")


class ComputerController:
    """High-level facade orchestrating observation, input control, and verification."""

    def __init__(
        self,
        security_gate: Optional[SecurityGate] = None,
        allowed_apps: Optional[List[str]] = None,
    ) -> None:
        self.screenshot_service = ScreenshotService()
        self.window_manager = WindowManager()
        self.desktop_observer = DesktopObserver(
            screenshot_service=self.screenshot_service,
            window_manager=self.window_manager,
        )
        self.input_controller = InputController()
        self.target_resolver = UITargetResolver()
        self.safety_policy = ComputerSafetyPolicy(
            security_gate=security_gate,
            allowed_apps=allowed_apps,
        )
        self.state_machine = AutomationStateMachine(AutomationState.IDLE)
        self.verifier = ActionVerifier()

        self.executor = ActionExecutor(
            observer=self.desktop_observer,
            input_controller=self.input_controller,
            window_manager=self.window_manager,
            target_resolver=self.target_resolver,
            safety_policy=self.safety_policy,
            state_machine=self.state_machine,
            verifier=self.verifier,
        )

    # -------------------------------------------------------------------------
    # Observation Methods (Observation without interaction)
    # -------------------------------------------------------------------------

    def observe(self, capture_screenshot: bool = True) -> DesktopObservation:
        """Gather current desktop observation snapshot."""
        return self.desktop_observer.observe(capture_screenshot=capture_screenshot)

    def capture_screenshot(self) -> Tuple[Path, int, int]:
        """Capture full desktop screenshot and return path and dimensions."""
        return self.screenshot_service.capture_fullscreen()

    def get_active_window(self) -> Optional[WindowInfo]:
        """Inspect the current foreground application window."""
        return self.window_manager.get_foreground_window()

    def list_windows(self) -> List[WindowInfo]:
        """Enumerate all open, visible top-level desktop windows."""
        return self.window_manager.list_visible_windows()

    def get_displays(self) -> List[DisplayInfo]:
        """List connected display monitors and geometry."""
        return self.desktop_observer.get_displays()

    # -------------------------------------------------------------------------
    # Controlled Interaction Methods
    # -------------------------------------------------------------------------

    def focus_window(self, window_title: str) -> ComputerActionResult:
        """Focus an application window by title."""
        req = ComputerActionRequest(
            action_type=ComputerActionType.FOCUS_WINDOW,
            window_title=window_title,
            risk_level=ActionRiskLevel.MEDIUM,
        )
        return self.executor.execute(req)

    def move_cursor(self, x: int, y: int) -> ComputerActionResult:
        """Position cursor at validated screen coordinates."""
        req = ComputerActionRequest(
            action_type=ComputerActionType.MOVE_CURSOR,
            coordinates=(x, y),
            risk_level=ActionRiskLevel.LOW,
        )
        return self.executor.execute(req)

    def click(self, x: Optional[int] = None, y: Optional[int] = None) -> ComputerActionResult:
        """Click left mouse button at current or specified coordinate."""
        coords = (x, y) if (x is not None and y is not None) else None
        req = ComputerActionRequest(
            action_type=ComputerActionType.CLICK,
            coordinates=coords,
            risk_level=ActionRiskLevel.MEDIUM,
        )
        return self.executor.execute(req)

    def double_click(self, x: Optional[int] = None, y: Optional[int] = None) -> ComputerActionResult:
        """Double click left mouse button at current or specified coordinate."""
        coords = (x, y) if (x is not None and y is not None) else None
        req = ComputerActionRequest(
            action_type=ComputerActionType.DOUBLE_CLICK,
            coordinates=coords,
            risk_level=ActionRiskLevel.MEDIUM,
        )
        return self.executor.execute(req)

    def scroll(self, amount: int = 1) -> ComputerActionResult:
        """Scroll vertical wheel."""
        req = ComputerActionRequest(
            action_type=ComputerActionType.SCROLL,
            scroll_amount=amount,
            risk_level=ActionRiskLevel.LOW,
        )
        return self.executor.execute(req)

    def type_text(self, text: str) -> ComputerActionResult:
        """Type text string into foreground active field."""
        req = ComputerActionRequest(
            action_type=ComputerActionType.TYPE_TEXT,
            text_content=text,
            risk_level=ActionRiskLevel.MEDIUM,
        )
        return self.executor.execute(req)

    def press_key(self, key_name: str) -> ComputerActionResult:
        """Press and release a named key."""
        req = ComputerActionRequest(
            action_type=ComputerActionType.PRESS_KEY,
            key_name=key_name,
            risk_level=ActionRiskLevel.MEDIUM,
        )
        return self.executor.execute(req)

    def press_combination(self, keys: List[str]) -> ComputerActionResult:
        """Press a keyboard combination (e.g. ['ctrl', 's'])."""
        req = ComputerActionRequest(
            action_type=ComputerActionType.PRESS_COMBINATION,
            key_combination=keys,
            risk_level=ActionRiskLevel.MEDIUM,
        )
        return self.executor.execute(req)

    # -------------------------------------------------------------------------
    # Emergency Stop
    # -------------------------------------------------------------------------

    def emergency_stop(self) -> ComputerActionResult:
        """Immediately abort desktop interactions and release all inputs."""
        return self.executor.emergency_stop()

    def reset_emergency_stop(self) -> None:
        """Reset emergency stop lock."""
        self.safety_policy.reset_emergency_stop()
