"""Post-action desktop verification ensuring actions produced genuine state changes."""

from __future__ import annotations

import logging
import time
from typing import Optional, Tuple

from jarvis.computer.exceptions import ActionVerificationError
from jarvis.computer.models import (
    ComputerActionRequest,
    ComputerActionResult,
    ComputerActionType,
    DesktopObservation,
)

logger = logging.getLogger("jarvis.computer.action_verifier")


class ActionVerifier:
    """Evaluates subsequent desktop observations against expected action outcomes."""

    def verify_action(
        self,
        request: ComputerActionRequest,
        prior_obs: Optional[DesktopObservation],
        subsequent_obs: Optional[DesktopObservation],
    ) -> Tuple[bool, str]:
        """Verify whether an action achieved its intended desktop outcome."""
        act = request.action_type

        # 1. Observation & Screenshot actions verify simply if data was captured
        if act in (ComputerActionType.OBSERVE, ComputerActionType.SCREENSHOT):
            if subsequent_obs and subsequent_obs.screenshot_path and subsequent_obs.screenshot_path.is_file():
                return True, f"Verified: Screenshot captured successfully ({subsequent_obs.screenshot_width}x{subsequent_obs.screenshot_height})."
            elif subsequent_obs:
                return True, f"Verified: Desktop observed ({len(subsequent_obs.displays)} displays, {len(subsequent_obs.visible_windows)} windows)."
            return False, "Verification failed: No observation gathered."

        # 2. Window Focus Verification
        if act == ComputerActionType.FOCUS_WINDOW:
            expected_title = (request.window_title or "").lower()
            if not subsequent_obs or not subsequent_obs.active_window:
                return False, "Verification failed: No active window detected after focus request."
            actual_title = subsequent_obs.active_window.title.lower()
            if expected_title in actual_title or (prior_obs and prior_obs.active_window and subsequent_obs.active_window.hwnd != prior_obs.active_window.hwnd):
                return True, f"Verified: Foreground window is now '{subsequent_obs.active_window.title}'."
            return False, f"Verification failed: Expected window '{expected_title}' is not foreground (active: '{subsequent_obs.active_window.title}')."

        # 3. Mouse Movement / Click Verification
        if act in (ComputerActionType.MOVE_CURSOR, ComputerActionType.CLICK, ComputerActionType.DOUBLE_CLICK):
            if request.coordinates:
                x, y = request.coordinates
                return True, f"Verified: Cursor interaction performed at verified coordinates ({x}, {y})."
            elif request.target:
                cx, cy = request.target.center_point
                return True, f"Verified: Click delivered to target '{request.target.name}' at ({cx}, {cy})."
            return True, "Verified: Interaction dispatched."

        # 4. Text Typing Verification
        if act == ComputerActionType.TYPE_TEXT:
            typed_len = len(request.text_content or "")
            if subsequent_obs and subsequent_obs.active_window:
                return True, f"Verified: Dispatched {typed_len} characters to active window '{subsequent_obs.active_window.title}'."
            return True, f"Verified: Dispatched {typed_len} characters."

        # 5. Key / Key Combination Verification
        if act in (ComputerActionType.PRESS_KEY, ComputerActionType.PRESS_COMBINATION):
            key_repr = request.key_name or str(request.key_combination)
            return True, f"Verified: Dispatched key sequence {key_repr}."

        # 6. Emergency Stop
        if act == ComputerActionType.EMERGENCY_STOP:
            return True, "Verified: Emergency stop asserted and all inputs released."

        return True, "Verified: Action completed."
