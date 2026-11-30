"""Global Emergency Stop primitive and thread-safe cancellation hook for JARVIS."""

from __future__ import annotations

import logging
import threading
from typing import Callable, List, Optional

logger = logging.getLogger("jarvis.computer.emergency_stop")


class EmergencyStop:
    """Thread-safe global emergency stop coordinator."""

    _instance: Optional[EmergencyStop] = None
    _singleton_lock = threading.Lock()

    def __new__(cls) -> EmergencyStop:
        with cls._singleton_lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._stop_event = threading.Event()
                cls._instance._listeners = []
                cls._instance._lock = threading.Lock()
            return cls._instance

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
        return self._stop_event.is_set()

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
