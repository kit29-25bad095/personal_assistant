"""Deterministic idempotency keys and database-backed duplicate dispatch prevention."""

from __future__ import annotations

import hashlib
import logging

from jarvis.scheduler.models import ScheduleOccurrence
from jarvis.scheduler.schedule_events import ScheduleEventEmitter, ScheduleEventType
from jarvis.scheduler.schedule_repository import ScheduleRepository

logger = logging.getLogger("jarvis.scheduler.idempotency")


class IdempotencyGuard:
    """Enforces atomic single-claim occurrence guarantees via SQLite unique constraints."""

    def __init__(
        self,
        repository: ScheduleRepository,
        events: ScheduleEventEmitter,
    ) -> None:
        self.repository = repository
        self.events = events

    @staticmethod
    def build_idempotency_key(schedule_id: str, scheduled_for_utc: float) -> str:
        """Build a stable, canonical idempotency key for a schedule slot."""
        # Rounded to whole seconds to avoid floating-point drift across restarts
        slot_sec = int(round(scheduled_for_utc))
        raw = f"{schedule_id}:{slot_sec}"
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
        return f"idem_{schedule_id}_{slot_sec}_{digest}"

    def try_claim(self, occurrence: ScheduleOccurrence, worker_id: str) -> bool:
        """Attempt an atomic claim; emits duplicate-prevention event if already claimed."""
        if not occurrence.idempotency_key:
            occurrence.idempotency_key = self.build_idempotency_key(
                occurrence.schedule_id,
                occurrence.scheduled_for_utc,
            )

        claimed = self.repository.atomic_claim_occurrence(occurrence, worker_id)
        if not claimed:
            logger.warning(
                f"Duplicate dispatch prevented for schedule '{occurrence.schedule_id}' "
                f"key '{occurrence.idempotency_key}'."
            )
            self.events.emit(
                ScheduleEventType.DUPLICATE_DISPATCH_PREVENTED,
                schedule_id=occurrence.schedule_id,
                occurrence_id=occurrence.occurrence_id,
                outcome="PREVENTED",
                metadata={"idempotency_key": occurrence.idempotency_key, "worker_id": worker_id},
            )
            return False

        self.events.emit(
            ScheduleEventType.OCCURRENCE_CLAIMED,
            schedule_id=occurrence.schedule_id,
            occurrence_id=occurrence.occurrence_id,
            outcome="CLAIMED",
            metadata={"idempotency_key": occurrence.idempotency_key, "worker_id": worker_id},
        )
        return True
