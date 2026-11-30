"""Lifecycle state machine for desktop automation sequences."""

from __future__ import annotations

import logging
import threading
import time
from enum import Enum
from typing import Callable, Dict, List, Optional, Set

from jarvis.computer.exceptions import ComputerUseError

logger = logging.getLogger("jarvis.computer.automation_state")


class AutomationState(str, Enum):
    """Lifecycle states of desktop automation."""
    IDLE = "IDLE"
    OBSERVING = "OBSERVING"
    TARGET_RESOLUTION = "TARGET_RESOLUTION"
    WAITING_FOR_APPROVAL = "WAITING_FOR_APPROVAL"
    EXECUTING = "EXECUTING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    RECOVERING = "RECOVERING"


class InvalidAutomationStateTransitionError(ComputerUseError):
    """Raised when an illegal automation state transition is attempted."""
    pass


class AutomationStateMachine:
    """Thread-safe lifecycle coordinator for desktop interaction execution."""

    ALLOWED_TRANSITIONS: Dict[AutomationState, Set[AutomationState]] = {
        AutomationState.IDLE: {
            AutomationState.OBSERVING,
            AutomationState.TARGET_RESOLUTION,
            AutomationState.EXECUTING,
            AutomationState.WAITING_FOR_APPROVAL,
            AutomationState.CANCELLED,
            AutomationState.FAILED,
        },
        AutomationState.OBSERVING: {
            AutomationState.TARGET_RESOLUTION,
            AutomationState.EXECUTING,
            AutomationState.WAITING_FOR_APPROVAL,
            AutomationState.COMPLETED,
            AutomationState.FAILED,
            AutomationState.CANCELLED,
            AutomationState.IDLE,
        },
        AutomationState.TARGET_RESOLUTION: {
            AutomationState.WAITING_FOR_APPROVAL,
            AutomationState.EXECUTING,
            AutomationState.FAILED,
            AutomationState.CANCELLED,
            AutomationState.IDLE,
        },
        AutomationState.WAITING_FOR_APPROVAL: {
            AutomationState.EXECUTING,
            AutomationState.CANCELLED,
            AutomationState.FAILED,
            AutomationState.IDLE,
        },
        AutomationState.EXECUTING: {
            AutomationState.VERIFYING,
            AutomationState.COMPLETED,
            AutomationState.FAILED,
            AutomationState.CANCELLED,
        },
        AutomationState.VERIFYING: {
            AutomationState.COMPLETED,
            AutomationState.FAILED,
            AutomationState.CANCELLED,
        },
        AutomationState.COMPLETED: {
            AutomationState.IDLE,
            AutomationState.OBSERVING,
        },
        AutomationState.FAILED: {
            AutomationState.RECOVERING,
            AutomationState.IDLE,
        },
        AutomationState.CANCELLED: {
            AutomationState.RECOVERING,
            AutomationState.IDLE,
        },
        AutomationState.RECOVERING: {
            AutomationState.IDLE,
        },
    }

    def __init__(self, initial_state: AutomationState = AutomationState.IDLE) -> None:
        self._current_state = initial_state
        self._previous_state = initial_state
        self._entered_time = time.time()
        self._lock = threading.RLock()
        self._listeners: List[Callable[[AutomationState, AutomationState, str], None]] = []

    @property
    def current_state(self) -> AutomationState:
        with self._lock:
            return self._current_state

    @property
    def state_name(self) -> str:
        with self._lock:
            return self._current_state.value

    def add_listener(self, callback: Callable[[AutomationState, AutomationState, str], None]) -> None:
        with self._lock:
            if callback not in self._listeners:
                self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[AutomationState, AutomationState, str], None]) -> None:
        with self._lock:
            if callback in self._listeners:
                self._listeners.remove(callback)

    def transition_to(
        self,
        new_state: AutomationState | str,
        details: str = "",
        force: bool = False,
    ) -> bool:
        """Safely transition to target state with validation and notification."""
        if isinstance(new_state, str):
            try:
                target = AutomationState(new_state.upper())
            except ValueError:
                logger.warning(f"Unknown automation state string: '{new_state}'")
                return False
        else:
            target = new_state

        with self._lock:
            old = self._current_state
            if old == target:
                return True

            if not force:
                allowed = self.ALLOWED_TRANSITIONS.get(old, set())
                if target not in allowed:
                    msg = f"Invalid automation state transition: '{old.value}' -> '{target.value}' rejected."
                    logger.warning(msg)
                    raise InvalidAutomationStateTransitionError(msg)

            self._previous_state = old
            self._current_state = target
            self._entered_time = time.time()
            listeners = list(self._listeners)

        # Notify outside lock
        for listener in listeners:
            try:
                listener(old, target, details)
            except Exception as exc:
                logger.error(f"Error in automation state listener: {exc}")

        return True

    def force_state(self, new_state: AutomationState | str, details: str = "") -> bool:
        return self.transition_to(new_state, details=details, force=True)

    def reset_to_idle(self) -> None:
        self.force_state(AutomationState.IDLE, "Reset")
