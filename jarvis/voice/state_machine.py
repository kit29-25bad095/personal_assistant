"""Centralized Voice Interaction State Machine for Personal JARVIS."""

from __future__ import annotations

import logging
import threading
import time
from enum import Enum
from typing import Callable, Dict, List, Optional, Set

logger = logging.getLogger("jarvis.voice.state_machine")


class VoiceState(str, Enum):
    """Explicit lifecycle states of the voice interaction pipeline."""

    IDLE = "IDLE"
    WAKE_WORD_DETECTED = "WAKE_WORD_DETECTED"
    LISTENING = "LISTENING"
    RECORDING = "RECORDING"
    TRANSCRIBING = "TRANSCRIBING"
    PROCESSING = "PROCESSING"
    SPEAKING = "SPEAKING"
    INTERRUPTED = "INTERRUPTED"
    WAITING_FOR_APPROVAL = "WAITING_FOR_APPROVAL"
    ERROR = "ERROR"
    RECOVERING = "RECOVERING"


class InvalidVoiceStateTransitionError(Exception):
    """Raised when an illegal voice state transition is attempted in strict mode."""
    pass


# Alias for backward-compatibility in tests
InvalidStateTransitionError = InvalidVoiceStateTransitionError


class VoiceStateMachine:
    """Thread-safe state coordinator governing the voice interaction lifecycle."""

    # Explicit permitted transitions preventing erratic state leaps
    ALLOWED_TRANSITIONS: Dict[VoiceState, Set[VoiceState]] = {
        VoiceState.IDLE: {
            VoiceState.WAKE_WORD_DETECTED,
            VoiceState.LISTENING,
            VoiceState.RECORDING,
            VoiceState.ERROR,
        },
        VoiceState.WAKE_WORD_DETECTED: {
            VoiceState.LISTENING,
            VoiceState.RECORDING,
            VoiceState.IDLE,
            VoiceState.ERROR,
        },
        VoiceState.LISTENING: {
            VoiceState.RECORDING,
            VoiceState.PROCESSING,
            VoiceState.WAKE_WORD_DETECTED,
            VoiceState.IDLE,
            VoiceState.ERROR,
        },
        VoiceState.RECORDING: {
            VoiceState.TRANSCRIBING,
            VoiceState.IDLE,
            VoiceState.ERROR,
        },
        VoiceState.TRANSCRIBING: {
            VoiceState.PROCESSING,
            VoiceState.IDLE,
            VoiceState.ERROR,
        },
        VoiceState.PROCESSING: {
            VoiceState.SPEAKING,
            VoiceState.WAITING_FOR_APPROVAL,
            VoiceState.IDLE,
            VoiceState.ERROR,
        },
        VoiceState.SPEAKING: {
            VoiceState.IDLE,
            VoiceState.INTERRUPTED,
            VoiceState.WAKE_WORD_DETECTED,
            VoiceState.LISTENING,
            VoiceState.ERROR,
        },
        VoiceState.INTERRUPTED: {
            VoiceState.RECOVERING,
            VoiceState.IDLE,
            VoiceState.LISTENING,
            VoiceState.ERROR,
        },
        VoiceState.WAITING_FOR_APPROVAL: {
            VoiceState.PROCESSING,
            VoiceState.SPEAKING,
            VoiceState.IDLE,
            VoiceState.ERROR,
        },
        VoiceState.ERROR: {
            VoiceState.RECOVERING,
            VoiceState.IDLE,
        },
        VoiceState.RECOVERING: {
            VoiceState.IDLE,
            VoiceState.LISTENING,
        },
    }

    def __init__(self, initial_state: VoiceState = VoiceState.IDLE) -> None:
        self._current_state = initial_state
        self._previous_state = initial_state
        self._state_entered_time = time.time()
        self._lock = threading.RLock()
        self._listeners: List[Callable[[VoiceState, VoiceState, str], None]] = []

    @property
    def current_state(self) -> VoiceState:
        with self._lock:
            return self._current_state

    @property
    def previous_state(self) -> VoiceState:
        with self._lock:
            return self._previous_state

    @property
    def time_in_state(self) -> float:
        with self._lock:
            return time.time() - self._state_entered_time

    def is_state(self, state: VoiceState | str) -> bool:
        st_val = state.value if isinstance(state, VoiceState) else str(state).upper()
        with self._lock:
            return self._current_state.value == st_val

    def register_listener(self, callback: Callable[[VoiceState, VoiceState, str], None]) -> None:
        """Register listener for state changes: callback(old_state, new_state, details)."""
        with self._lock:
            if callback not in self._listeners:
                self._listeners.append(callback)

    @property
    def state_name(self) -> str:
        with self._lock:
            return self._current_state.value

    def add_listener(self, callback: Callable[[VoiceState, VoiceState, str], None]) -> None:
        """Alias for register_listener."""
        self.register_listener(callback)

    def remove_listener(self, callback: Callable[[VoiceState, VoiceState, str], None]) -> None:
        """Unregister a state listener."""
        with self._lock:
            if callback in self._listeners:
                self._listeners.remove(callback)

    def force_state(self, new_state: VoiceState | str, details: str = "") -> bool:
        """Force a transition to any state, bypassing validation checks."""
        return self.transition_to(new_state, details=details, force=True)

    def transition_to(
        self,
        new_state: VoiceState | str,
        details: str = "",
        force: bool = False,
        strict: bool = False,
    ) -> bool:
        """Transition safely to a new state with validation and notification."""
        if isinstance(new_state, str):
            try:
                target_state = VoiceState(new_state.upper())
            except ValueError:
                logger.warning(f"Unknown voice state string: '{new_state}'")
                if strict:
                    raise InvalidVoiceStateTransitionError(f"Unknown voice state: {new_state}")
                return False
        else:
            target_state = new_state

        with self._lock:
            old_state = self._current_state

            if old_state == target_state:
                return True

            if not force:
                allowed = self.ALLOWED_TRANSITIONS.get(old_state, set())
                if target_state not in allowed:
                    msg = f"Invalid voice state transition: '{old_state.value}' -> '{target_state.value}' rejected."
                    logger.warning(msg)
                    if strict:
                        raise InvalidVoiceStateTransitionError(msg)
                    return False

            self._previous_state = old_state
            self._current_state = target_state
            self._state_entered_time = time.time()

            logger.debug(f"VoiceState changed: {old_state.value} -> {target_state.value} ({details})")
            listeners_copy = list(self._listeners)

        # Notify callbacks outside lock
        for listener in listeners_copy:
            try:
                listener(old_state, target_state, details)
            except TypeError:
                try:
                    # Support 2-arg callbacks (old_state, new_state)
                    listener(old_state, target_state)  # type: ignore
                except Exception as exc:
                    logger.error(f"Error in voice state change listener: {exc}")
            except Exception as exc:
                logger.error(f"Error in voice state change listener: {exc}")

        return True

    def recover_to_idle(self, reason: str = "Recovered") -> None:
        """Clean recovery back to IDLE state."""
        self.transition_to(VoiceState.RECOVERING, details=reason, force=True)
        self.transition_to(VoiceState.IDLE, details=reason, force=True)
