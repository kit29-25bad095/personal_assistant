"""Global Emergency Stop primitive and thread-safe cancellation hook for JARVIS."""

from __future__ import annotations

import logging
import threading
from typing import Callable, List, Optional

logger = logging.getLogger("jarvis.computer.emergency_stop")


class EmergencyStop:
    """Thread-safe emergency stop coordinator (singleton by default, optionally isolated)."""

    _instance: Optional[EmergencyStop] = None
    _singleton_lock = threading.Lock()

    def __new__(
        cls,
        isolated: bool = False,
        external_check: Optional[Callable[[], bool]] = None,
    ) -> EmergencyStop:
        if isolated:
            inst = super().__new__(cls)
            inst._initialized = False
            return inst

        with cls._singleton_lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._initialized = False
            return cls._instance

    def __init__(
        self,
        isolated: bool = False,
        external_check: Optional[Callable[[], bool]] = None,
    ) -> None:
        if getattr(self, "_initialized", False):
            if external_check is not None:
                self._external_check = external_check
            return
        self._stop_event = threading.Event()
        self._listeners: List[Callable[[str], None]] = []
        self._lock = threading.Lock()
        self._external_check = external_check
        self._initialized = True

    def trigger(self, reason: str = "User triggered emergency stop") -> None:
        """Immediately activate emergency stop."""
        self._stop_event.set()
        logger.warning(f"EMERGENCY STOP TRIGGERED: {reason}")
        with self._lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(reason)
            except Exception as exc:
                logger.error(f"Error in emergency stop listener: {exc}")

    def reset(self) -> None:
        """Clear emergency stop flag."""
        self._stop_event.clear()
        logger.info("Emergency stop flag reset.")

    def is_stopped(self) -> bool:
        """Check whether emergency stop is currently active."""
        if self._stop_event.is_set():
            return True
        if self._external_check is not None:
            try:
                return bool(self._external_check())
            except Exception:
                return False
        return False

    def register_listener(self, callback: Callable[[str], None]) -> None:
        """Register callback for emergency stop events."""
        with self._lock:
            if callback not in self._listeners:
                self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[str], None]) -> None:
        """Unregister callback."""
        with self._lock:
            if callback in self._listeners:
                self._listeners.remove(callback)
