"""Centralized Companion State Machine and Visual State Controller for Personal JARVIS."""

from __future__ import annotations

import logging
import threading
from enum import Enum
from typing import Dict, Optional, Set

from PySide6.QtCore import QObject, QTimer, Signal

logger = logging.getLogger("jarvis.ui.companion_state")


class CompanionState(str, Enum):
    """Explicit operational and visual states of the JARVIS desktop companion."""

    IDLE = "IDLE"
    LISTENING = "LISTENING"
    THINKING = "THINKING"
    WORKING = "WORKING"
    SPEAKING = "SPEAKING"
    ALERT = "ALERT"
    WAITING_FOR_APPROVAL = "WAITING_FOR_APPROVAL"
    ERROR = "ERROR"
    SLEEPING = "SLEEPING"


# Human-readable labels for UI status badges
STATE_DESCRIPTIONS: Dict[CompanionState, str] = {
    CompanionState.IDLE: "STANDBY // ONLINE",
    CompanionState.LISTENING: "VOICE ACQUISITION ACTIVE",
    CompanionState.THINKING: "NEURAL REASONING & ROUTING",
    CompanionState.WORKING: "EXECUTING ACTION",
    CompanionState.SPEAKING: "SPEECH SYNTHESIS ACTIVE",
    CompanionState.ALERT: "ATTENTION REQUIRED",
    CompanionState.WAITING_FOR_APPROVAL: "SECURITY CONFIRMATION REQUIRED",
    CompanionState.ERROR: "SUBROUTINE ANOMALY",
    CompanionState.SLEEPING: "LOW-POWER HIBERNATION",
}


class CompanionStateManager(QObject):
    """Centralized, thread-safe state machine governing the companion's visual states."""

    # Qt Signals for safe cross-thread GUI updates
    state_changed = Signal(object, object)  # (old_state: CompanionState, new_state: CompanionState)
    status_text_changed = Signal(str)      # description message
    audio_level_changed = Signal(float)    # normalized level (0.0 - 1.0)

    # Permitted state transition map
    ALLOWED_TRANSITIONS: Dict[CompanionState, Set[CompanionState]] = {
        CompanionState.IDLE: {
            CompanionState.LISTENING,
            CompanionState.THINKING,
            CompanionState.WORKING,
            CompanionState.SPEAKING,
            CompanionState.ALERT,
            CompanionState.WAITING_FOR_APPROVAL,
            CompanionState.ERROR,
            CompanionState.SLEEPING,
        },
        CompanionState.LISTENING: {
            CompanionState.IDLE,
            CompanionState.THINKING,
            CompanionState.ERROR,
            CompanionState.SLEEPING,
        },
        CompanionState.THINKING: {
            CompanionState.WORKING,
            CompanionState.SPEAKING,
            CompanionState.WAITING_FOR_APPROVAL,
            CompanionState.ALERT,
            CompanionState.ERROR,
            CompanionState.IDLE,
        },
        CompanionState.WORKING: {
            CompanionState.SPEAKING,
            CompanionState.ALERT,
            CompanionState.ERROR,
            CompanionState.IDLE,
        },
        CompanionState.SPEAKING: {
            CompanionState.IDLE,
            CompanionState.LISTENING,
            CompanionState.ALERT,
            CompanionState.ERROR,
            CompanionState.SLEEPING,
        },
        CompanionState.ALERT: {
            CompanionState.IDLE,
            CompanionState.SPEAKING,
            CompanionState.LISTENING,
            CompanionState.ERROR,
        },
        CompanionState.WAITING_FOR_APPROVAL: {
            CompanionState.WORKING,
            CompanionState.IDLE,
            CompanionState.SPEAKING,
            CompanionState.ERROR,
        },
        CompanionState.ERROR: {
            CompanionState.IDLE,
            CompanionState.ALERT,
            CompanionState.SLEEPING,
        },
        CompanionState.SLEEPING: {
            CompanionState.IDLE,
            CompanionState.LISTENING,
            CompanionState.ALERT,
        },
    }

    def __init__(self, initial_state: CompanionState = CompanionState.IDLE, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._current_state: CompanionState = initial_state
        self._previous_state: CompanionState = initial_state
        self._status_text: str = STATE_DESCRIPTIONS.get(initial_state, "")
        self._lock = threading.Lock()
        self._temp_timer: Optional[QTimer] = None

    @property
    def current_state(self) -> CompanionState:
        with self._lock:
            return self._current_state

    @property
    def previous_state(self) -> CompanionState:
        with self._lock:
            return self._previous_state

    @property
    def status_text(self) -> str:
        with self._lock:
            return self._status_text

    def is_state(self, state: CompanionState | str) -> bool:
        """Check if companion is currently in the specified state."""
        st_val = state.value if isinstance(state, CompanionState) else str(state).upper()
        with self._lock:
            return self._current_state.value == st_val

    def transition_to(
        self,
        new_state: CompanionState | str,
        custom_message: Optional[str] = None,
        duration_seconds: Optional[float] = None,
        force: bool = False,
    ) -> bool:
        """Execute a state transition with validation and signal emission.

        Args:
            new_state: Target CompanionState or matching string name.
            custom_message: Optional specific status text to display.
            duration_seconds: If set, automatically reverts to previous state after this duration.
            force: If True, bypass transition validation table.

        Returns:
            bool: True if transition succeeded, False if rejected.
        """
        if isinstance(new_state, str):
            try:
                target_state = CompanionState(new_state.upper())
            except ValueError:
                logger.warning(f"Invalid companion state string: '{new_state}'")
                return False
        else:
            target_state = new_state

        with self._lock:
            old_state = self._current_state

            if old_state == target_state and not custom_message:
                return True

            # Validate transition
            if not force:
                allowed = self.ALLOWED_TRANSITIONS.get(old_state, set())
                if target_state not in allowed:
                    logger.warning(
                        f"CompanionState transition rejected: '{old_state.value}' -> '{target_state.value}' "
                        f"is not in allowed transitions."
                    )
                    return False

            # Cancel any existing temporary revert timer
            if self._temp_timer:
                self._temp_timer.stop()
                self._temp_timer = None

            self._previous_state = old_state
            self._current_state = target_state
            self._status_text = custom_message or STATE_DESCRIPTIONS.get(target_state, target_state.value)

            logger.debug(f"Companion State Changed: {old_state.value} -> {target_state.value} ({self._status_text})")

        # Emit signals on Qt event loop
        self.state_changed.emit(old_state, target_state)
        self.status_text_changed.emit(self._status_text)

        # Handle temporary timed states (e.g. ALERT or transient ERROR)
        if duration_seconds and duration_seconds > 0:
            ms = int(duration_seconds * 1000)
            self._temp_timer = QTimer(self)
            self._temp_timer.setSingleShot(True)
            self._temp_timer.timeout.connect(self.revert_to_previous)
            self._temp_timer.start(ms)

        return True

    def revert_to_previous(self) -> bool:
        """Revert back to previous steady state (or IDLE)."""
        with self._lock:
            prev = self._previous_state
            # Don't revert into temporary or error states
            if prev in (CompanionState.ALERT, CompanionState.ERROR, CompanionState.WAITING_FOR_APPROVAL):
                target = CompanionState.IDLE
            else:
                target = prev

        return self.transition_to(target, force=True)

    def set_audio_level(self, level: float) -> None:
        """Update voice acoustic amplitude level (0.0 to 1.0)."""
        clamped = max(0.0, min(1.0, float(level)))
        self.audio_level_changed.emit(clamped)

    def trigger_approval_required(self, action_description: str) -> None:
        """Convenience method to set WAITING_FOR_APPROVAL state."""
        msg = f"APPROVAL REQUIRED: {action_description}"
        self.transition_to(CompanionState.WAITING_FOR_APPROVAL, custom_message=msg, force=True)

    def trigger_alert(self, alert_text: str, duration_seconds: float = 4.0) -> None:
        """Trigger an attention-demanding ALERT state."""
        self.transition_to(
            CompanionState.ALERT,
            custom_message=f"ALERT: {alert_text}",
            duration_seconds=duration_seconds,
            force=True,
        )

    def trigger_error(self, error_text: str, duration_seconds: float = 3.5) -> None:
        """Indicate an error state without silent failure."""
        self.transition_to(
            CompanionState.ERROR,
            custom_message=f"ERROR: {error_text}",
            duration_seconds=duration_seconds,
            force=True,
        )

    def trigger_working(self, task_description: str) -> None:
        """Indicate an active execution / tool running state."""
        self.transition_to(
            CompanionState.WORKING,
            custom_message=f"EXECUTING: {task_description}",
            force=True,
        )
