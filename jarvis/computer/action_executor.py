"""Executes authorized atomic desktop interaction commands with timeouts and verification."""

from __future__ import annotations

import logging
import time
from typing import Optional

from jarvis.computer.action_verifier import ActionVerifier
from jarvis.computer.automation_state import AutomationState, AutomationStateMachine
from jarvis.computer.desktop_observer import DesktopObserver
from jarvis.computer.exceptions import ActionAuthorizationError, AutomationCancelledError, ComputerUseError
from jarvis.computer.input_controller import InputController
from jarvis.computer.models import (
    ActionRiskLevel,
    ComputerActionRequest,
    ComputerActionResult,
    ComputerActionType,
    DesktopObservation,
)
from jarvis.computer.safety_policy import ComputerSafetyPolicy
from jarvis.computer.ui_target_resolver import UITargetResolver
from jarvis.computer.window_manager import WindowManager

logger = logging.getLogger("jarvis.computer.action_executor")


class ActionExecutor:
    """Coordinates observation, safety authorization, input execution, and verification."""

    def __init__(
        self,
        observer: Optional[DesktopObserver] = None,
        input_controller: Optional[InputController] = None,
        window_manager: Optional[WindowManager] = None,
        target_resolver: Optional[UITargetResolver] = None,
        safety_policy: Optional[ComputerSafetyPolicy] = None,
        state_machine: Optional[AutomationStateMachine] = None,
        verifier: Optional[ActionVerifier] = None,
    ) -> None:
        self.observer = observer or DesktopObserver()
        self.input_controller = input_controller or InputController()
        self.window_manager = window_manager or WindowManager()
        self.target_resolver = target_resolver or UITargetResolver()
        self.safety_policy = safety_policy or ComputerSafetyPolicy()
        self.state_machine = state_machine or AutomationStateMachine()
        self.verifier = verifier or ActionVerifier()

    def execute(self, request: ComputerActionRequest) -> ComputerActionResult:
        """Execute a desktop interaction request through authorization, execution, and verification."""
        t0 = time.time()
        prior_obs: Optional[DesktopObservation] = None
        subsequent_obs: Optional[DesktopObservation] = None

        try:
            # 1. State transition to OBSERVING / TARGET_RESOLUTION
            self.state_machine.force_state(AutomationState.OBSERVING)

            # Observe desktop prior to action (unless it's an emergency stop)
            if request.action_type != ComputerActionType.EMERGENCY_STOP:
                prior_obs = self.observer.observe(capture_screenshot=False)

            # 2. Safety Authorization Check
            self.state_machine.force_state(AutomationState.TARGET_RESOLUTION)
            is_authorized = self.safety_policy.authorize_action(request)
            if not is_authorized:
                self.state_machine.force_state(AutomationState.WAITING_FOR_APPROVAL)
                return ComputerActionResult(
                    success=False,
                    action_type=request.action_type,
                    message=f"Action '{request.action_type.value}' requires explicit user confirmation.",
                    verified=False,
                    latency_seconds=time.time() - t0,
                    error="AuthorizationRequired",
                )

            # 3. Execution
            self.state_machine.force_state(AutomationState.EXECUTING)
            msg = self._dispatch_action(request, prior_obs)

            # 4. Subsequent Observation & Verification
            self.state_machine.force_state(AutomationState.VERIFYING)
            time.sleep(0.1)
            subsequent_obs = self.observer.observe(capture_screenshot=(request.action_type == ComputerActionType.SCREENSHOT))

            verified, evidence = self.verifier.verify_action(request, prior_obs, subsequent_obs)

            self.state_machine.force_state(AutomationState.COMPLETED)
            return ComputerActionResult(
                success=True,
                action_type=request.action_type,
                message=msg,
                verified=verified,
                verification_evidence=evidence,
                prior_observation=prior_obs,
                subsequent_observation=subsequent_obs,
                latency_seconds=time.time() - t0,
            )

        except Exception as exc:
            logger.error(f"Action execution error: {exc}")
            self.input_controller.release_all_inputs()
            self.state_machine.force_state(AutomationState.FAILED)
            return ComputerActionResult(
                success=False,
                action_type=request.action_type,
                message=f"Execution failed: {exc}",
                verified=False,
                prior_observation=prior_obs,
                subsequent_observation=subsequent_obs,
                latency_seconds=time.time() - t0,
                error=str(exc),
            )
        finally:
            # Return state machine to IDLE if completed
            if self.state_machine.current_state in (AutomationState.COMPLETED, AutomationState.FAILED):
                self.state_machine.force_state(AutomationState.IDLE)

    def emergency_stop(self) -> ComputerActionResult:
        """Halt in-flight interactions, release all held inputs, and lock safety policy."""
        t0 = time.time()
        self.state_machine.force_state(AutomationState.CANCELLED, "Emergency Stop")
        self.input_controller.release_all_inputs()
        self.safety_policy.trigger_emergency_stop()
        self.state_machine.force_state(AutomationState.IDLE)
        return ComputerActionResult(
            success=True,
            action_type=ComputerActionType.EMERGENCY_STOP,
            message="Emergency stop asserted. All mouse and keyboard inputs released. Safety policy locked.",
            verified=True,
            latency_seconds=time.time() - t0,
        )

    def _dispatch_action(
        self,
        request: ComputerActionRequest,
        obs: Optional[DesktopObservation],
    ) -> str:
        """Dispatch concrete input or window actions based on request parameters."""
        act = request.action_type

        if act == ComputerActionType.OBSERVE:
            return "Desktop observation gathered."

        if act == ComputerActionType.SCREENSHOT:
            return "Desktop screenshot captured."

        if act == ComputerActionType.FOCUS_WINDOW:
            title = request.window_title or (request.target.name if request.target else "")
            success = self.window_manager.focus_window(title)
            return f"Focused window '{title}' (success={success})."

        if act == ComputerActionType.MOVE_CURSOR:
            x, y = self._extract_coords(request, obs)
            self.input_controller.move_cursor(x, y)
            return f"Moved cursor to ({x}, {y})."

        if act == ComputerActionType.CLICK:
            x, y = self._extract_coords(request, obs)
            self.input_controller.click(x, y, button="left")
            return f"Clicked left mouse button at ({x}, {y})."

        if act == ComputerActionType.DOUBLE_CLICK:
            x, y = self._extract_coords(request, obs)
            self.input_controller.double_click(x, y)
            return f"Double-clicked left mouse button at ({x}, {y})."

        if act == ComputerActionType.SCROLL:
            amount = request.scroll_amount or 1
            self.input_controller.scroll(amount)
            return f"Scrolled vertical wheel by {amount} notches."

        if act == ComputerActionType.TYPE_TEXT:
            text = request.text_content or ""
            self.input_controller.type_text(text)
            return f"Typed {len(text)} characters."

        if act == ComputerActionType.PRESS_KEY:
            key = request.key_name or ""
            self.input_controller.press_key(key)
            return f"Pressed key '{key}'."

        if act == ComputerActionType.PRESS_COMBINATION:
            keys = request.key_combination or []
            self.input_controller.press_combination(keys)
            return f"Pressed combination: {keys}."

        if act == ComputerActionType.EMERGENCY_STOP:
            self.emergency_stop()
            return "Emergency stop asserted."

        return f"Unknown action: {act}"

    def _extract_coords(
        self,
        request: ComputerActionRequest,
        obs: Optional[DesktopObservation],
    ) -> Tuple[int, int]:
        if request.coordinates:
            return request.coordinates
        if request.target:
            return request.target.center_point
        raise ComputerUseError("Action requires either coordinates or a resolved target.")
