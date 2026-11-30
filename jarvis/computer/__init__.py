"""JARVIS Computer-Use & Desktop Automation Engine."""

from __future__ import annotations

from jarvis.computer.action_executor import ActionExecutor
from jarvis.computer.action_verifier import ActionVerifier
from jarvis.computer.automation_state import AutomationState, AutomationStateMachine
from jarvis.computer.computer_controller import ComputerController
from jarvis.computer.desktop_observer import DesktopObserver
from jarvis.computer.exceptions import (
    ActionAuthorizationError,
    ActionVerificationError,
    AmbiguousTargetError,
    AutomationCancelledError,
    AutomationTimeoutError,
    ComputerUseError,
    CoordinatesOutOfBoundsError,
    InputExecutionError,
    ObservationError,
    ScreenshotError,
    StaleTargetError,
    TargetResolutionError,
    WindowNotFoundError,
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
from jarvis.computer.ui_target_resolver import UITargetResolver
from jarvis.computer.window_manager import WindowManager

__all__ = [
    "ComputerController",
    "DesktopObserver",
    "ScreenshotService",
    "WindowManager",
    "InputController",
    "UITargetResolver",
    "ActionExecutor",
    "ActionVerifier",
    "ComputerSafetyPolicy",
    "AutomationStateMachine",
    "AutomationState",
    "ActionRiskLevel",
    "ComputerActionType",
    "ScreenBounds",
    "DisplayInfo",
    "WindowInfo",
    "DesktopObservation",
    "UITarget",
    "ComputerActionRequest",
    "ComputerActionResult",
    "ComputerUseError",
    "ObservationError",
    "ScreenshotError",
    "WindowNotFoundError",
    "TargetResolutionError",
    "AmbiguousTargetError",
    "StaleTargetError",
    "InputExecutionError",
    "CoordinatesOutOfBoundsError",
    "ActionAuthorizationError",
    "ActionVerificationError",
    "AutomationCancelledError",
    "AutomationTimeoutError",
]
