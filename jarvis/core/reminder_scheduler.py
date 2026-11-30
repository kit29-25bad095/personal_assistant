"""Lightweight, non-blocking reminder scheduler for JARVIS."""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional

from jarvis.memory.repository import MemoryRepository

logger = logging.getLogger("jarvis.core.reminder_scheduler")


class ReminderScheduler:
    """Monitors scheduled reminders in persistent storage and triggers notifications."""

    def __init__(
        self,
        repository: MemoryRepository,
        on_reminder_due: Optional[Callable[[Dict[str, Any]], None]] = None,
        poll_interval: float = 2.0,
    ) -> None:
        self.repository = repository
        self.on_reminder_due = on_reminder_due
        self.poll_interval = poll_interval
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        """Start background polling thread."""
        with self._lock:
            if self.is_running:
                return True
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._scheduler_loop,
                name="JarvisReminderScheduler",
                daemon=True,
            )
            self._thread.start()
            logger.info("ReminderScheduler started.")
            return True

    def stop(self, timeout: float = 3.0) -> None:
        """Cleanly terminate background polling thread."""
        with self._lock:
            if not self.is_running:
                return
            self._stop_event.set()
            if self._thread:
                self._thread.join(timeout=timeout)
                self._thread = None
            logger.info("ReminderScheduler stopped.")

    def _scheduler_loop(self) -> None:
        """Continuous polling loop."""
        while not self._stop_event.is_set():
            try:
                self.check_due_reminders()
            except Exception as exc:
                logger.error(f"Error checking due reminders: {exc}")

            # Sleep in small increments for responsive shutdown
            slept = 0.0
            while slept < self.poll_interval and not self._stop_event.is_set():
                time.sleep(0.2)
                slept += 0.2

    def check_due_reminders(self) -> int:
        """Evaluate and dispatch any reminders that have reached their target time.

        Returns:
            Number of reminders processed.
        """
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat()

        due_list = self.repository.get_due_reminders(now_iso)
        if not due_list:
            return 0

        dispatched = 0
        for item in due_list:
            rem_id = item["id"]

            # Atomic status acquisition to prevent duplicate concurrent delivery
            if not self.repository.acquire_reminder_for_processing(rem_id):
                continue

            try:
                # Check for restart overdue status
                rem_dt = datetime.fromisoformat(item["remind_at"].replace("Z", "+00:00"))
                overdue_seconds = (now - rem_dt).total_seconds()
                item["is_overdue"] = overdue_seconds > 60.0
                item["overdue_seconds"] = overdue_seconds

                if self.on_reminder_due:
                    self.on_reminder_due(item)

                self.repository.complete_reminder(rem_id)
                dispatched += 1
                logger.info(f"Delivered reminder #{rem_id}: '{item['message']}'")
            except Exception as exc:
                logger.error(f"Failed to deliver reminder #{rem_id}: {exc}")
                self.repository.fail_reminder(rem_id)

        return dispatched
