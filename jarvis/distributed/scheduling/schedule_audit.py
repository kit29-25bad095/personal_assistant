"""Audit bridge linking Gate 8 distributed scheduling with T15 DistributedAuditRepository and local history."""

from __future__ import annotations

import logging
from typing import Optional

from jarvis.distributed.scheduling.schedule_repository import DistributedScheduleRepository
from jarvis.distributed.security.audit_repository import DistributedAuditRepository
from jarvis.security.secret_detection import redact_text

logger = logging.getLogger("jarvis.distributed.scheduling.audit")


class DistributedScheduleAudit:
    """Records tamper-evident Gate 8 schedule lifecycle & dispatch audit events."""

    def __init__(
        self,
        *,
        hub_id: str,
        repository: DistributedScheduleRepository,
        audit_repo: DistributedAuditRepository,
    ) -> None:
        self.hub_id = hub_id
        self.repository = repository
        self.audit = audit_repo

    def record(
        self,
        *,
        schedule_id: str,
        event_type: str,
        decision: str,
        reason_code: str,
        details: str,
        worker_node_id: str = "",
        occurrence_id: str = "",
        actor: str = "hub",
        correlation_id: str = "",
    ) -> str:
        clean_details = redact_text(str(details or ""))[:400]
        try:
            self.repository.append_history(
                schedule_id=schedule_id,
                occurrence_id=occurrence_id,
                event_type=event_type,
                actor=actor,
                outcome=f"{decision}:{reason_code}",
                details=clean_details,
            )
        except Exception as exc:
            logger.debug(f"Schedule history write skipped (likely deleted parent): {exc}")

        ev = self.audit.append_event(
            hub_id=self.hub_id,
            node_id=worker_node_id,
            operation_id=occurrence_id or schedule_id,
            event_type=event_type,
            decision=decision,
            reason_code=reason_code,
            details=clean_details,
            correlation_id=correlation_id or schedule_id,
        )
        return ev.event_id
