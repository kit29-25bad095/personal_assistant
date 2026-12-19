"""Thread-safe transactional SQLite repository for Gate 8 Distributed Scheduling (schema v9)."""

from __future__ import annotations

import json
import sqlite3
import threading
from typing import Any, Dict, List, Optional

from jarvis.distributed.exceptions import DistributedScheduleConflictError
from jarvis.distributed.identity.models import utc_now_iso
from jarvis.distributed.scheduling.schedule_models import (
    DistributedDispatchAttempt,
    DistributedMisfirePolicy,
    DistributedOccurrenceStatus,
    DistributedSchedule,
    DistributedScheduleRetryPolicy,
    DistributedScheduleStatus,
    DistributedScheduledOccurrence,
    TERMINAL_DISTRIBUTED_OCCURRENCE_STATUSES,
)
from jarvis.memory.database import DatabaseManager
from jarvis.scheduler.models import RecurrenceRule, ScheduleType
from jarvis.security.models import UnifiedRiskLevel


class DistributedScheduleRepository:
    """Persists Hub distributed schedules, idempotent occurrences, attempts & history safely."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self._lock = threading.RLock()

    @staticmethod
    def _row_to_schedule(row: sqlite3.Row) -> DistributedSchedule:
        rec_raw = row["recurrence_json"]
        rec_rule = RecurrenceRule.from_dict(json.loads(rec_raw)) if rec_raw else None
        retry_pol = DistributedScheduleRetryPolicy.from_dict(
            json.loads(row["retry_policy_json"] or "{}")
        )
        return DistributedSchedule(
            schedule_id=row["schedule_id"],
            task_id=row["task_id"],
            name=row["name"],
            description=row["description"],
            hub_id=row["hub_id"],
            target_worker_id=row["target_worker_id"],
            capability_id=row["capability_id"],
            capability_version=row["capability_version"],
            arguments=json.loads(row["arguments_json"] or "{}"),
            args_digest=row["args_digest"],
            resource=row["resource"],
            schedule_type=ScheduleType(row["schedule_type"]),
            recurrence_rule=rec_rule,
            timezone_name=row["timezone_name"],
            windows_timezone=row["windows_timezone"],
            scheduled_for_utc=float(row["scheduled_for_utc"]),
            next_run_utc=float(row["next_run_utc"]) if row["next_run_utc"] is not None else None,
            expires_at_utc=float(row["expires_at_utc"]) if row["expires_at_utc"] is not None else None,
            execution_limit=int(row["execution_limit"]) if row["execution_limit"] is not None else None,
            misfire_policy=DistributedMisfirePolicy(row["misfire_policy"]),
            retry_policy=retry_pol,
            status=DistributedScheduleStatus(row["status"]),
            requires_approval=bool(row["requires_approval"]),
            declared_risk=UnifiedRiskLevel(row["declared_risk"]),
            requested_by=row["requested_by"],
            requested_by_ai=bool(row["requested_by_ai"]),
            version=int(row["version"]),
            execution_count=int(row["execution_count"]),
            missed_count=int(row["missed_count"]),
            failure_count=int(row["failure_count"]),
            last_run_utc=float(row["last_run_utc"]) if row["last_run_utc"] is not None else None,
            last_occurrence_id=row["last_occurrence_id"],
            last_remote_task_id=row["last_remote_task_id"],
            last_error=row["last_error"],
            metadata=json.loads(row["metadata_json"] or "{}"),
            created_at_utc=row["created_at"],
            updated_at_utc=row["updated_at"],
        )

    @staticmethod
    def _row_to_occurrence(row: sqlite3.Row) -> DistributedScheduledOccurrence:
        return DistributedScheduledOccurrence(
            occurrence_id=row["occurrence_id"],
            schedule_id=row["schedule_id"],
            schedule_version=int(row["schedule_version"]),
            hub_id=row["hub_id"],
            target_worker_id=row["target_worker_id"],
            capability_id=row["capability_id"],
            arguments=json.loads(row["arguments_json"] or "{}"),
            args_digest=row["args_digest"],
            idempotency_key=row["idempotency_key"],
            scheduled_for_utc=float(row["scheduled_for_utc"]),
            scheduled_local_iso=row["scheduled_local_iso"],
            timezone_name=row["timezone_name"],
            status=DistributedOccurrenceStatus(row["status"]),
            attempt_count=int(row["attempt_count"]),
            max_retries=int(row["max_retries"]),
            is_misfire=bool(row["is_misfire"]),
            misfire_policy_applied=row["misfire_policy_applied"],
            remote_task_id=row["remote_task_id"],
            operation_id=row["operation_id"],
            approval_token_id=row["approval_token_id"],
            dispatched_at_utc=float(row["dispatched_at_utc"]) if row["dispatched_at_utc"] is not None else None,
            receipt_received_at_utc=(
                float(row["receipt_received_at_utc"]) if row["receipt_received_at_utc"] is not None else None
            ),
            completed_at_utc=float(row["completed_at_utc"]) if row["completed_at_utc"] is not None else None,
            error_code=row["error_code"],
            error_message=row["error_message"],
            outcome_summary=row["outcome_summary"],
            needs_reconciliation=bool(row["needs_reconciliation"]),
            created_at_utc=row["created_at"],
            updated_at_utc=row["updated_at"],
        )

    def save_schedule(self, schedule: DistributedSchedule, *, expected_version: Optional[int] = None) -> DistributedSchedule:
        schedule.updated_at_utc = utc_now_iso()
        rec_json = json.dumps(schedule.recurrence_rule.to_dict(), sort_keys=True) if schedule.recurrence_rule else None
        args_json = json.dumps(schedule.arguments or {}, sort_keys=True, ensure_ascii=True)
        retry_json = json.dumps(schedule.retry_policy.to_dict(), sort_keys=True)
        meta_json = json.dumps(schedule.metadata or {}, sort_keys=True, ensure_ascii=True)

        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    existing = conn.execute(
                        "SELECT version FROM distributed_schedules WHERE schedule_id = ?",
                        (schedule.schedule_id,),
                    ).fetchone()
                    if existing is None:
                        conn.execute(
                            """
                            INSERT INTO distributed_schedules (
                                schedule_id, task_id, name, description, hub_id, target_worker_id,
                                capability_id, capability_version, arguments_json, args_digest, resource,
                                schedule_type, recurrence_json, timezone_name, windows_timezone,
                                scheduled_for_utc, next_run_utc, expires_at_utc, execution_limit,
                                misfire_policy, retry_policy_json, status, requires_approval,
                                declared_risk, requested_by, requested_by_ai, version,
                                execution_count, missed_count, failure_count,
                                last_run_utc, last_occurrence_id, last_remote_task_id, last_error,
                                metadata_json, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                schedule.schedule_id,
                                schedule.task_id,
                                schedule.name,
                                schedule.description,
                                schedule.hub_id,
                                schedule.target_worker_id,
                                schedule.capability_id,
                                schedule.capability_version,
                                args_json,
                                schedule.args_digest,
                                schedule.resource,
                                schedule.schedule_type.value,
                                rec_json,
                                schedule.timezone_name,
                                schedule.windows_timezone,
                                float(schedule.scheduled_for_utc),
                                schedule.next_run_utc,
                                schedule.expires_at_utc,
                                schedule.execution_limit,
                                schedule.misfire_policy.value,
                                retry_json,
                                schedule.status.value,
                                1 if schedule.requires_approval else 0,
                                schedule.declared_risk.value,
                                schedule.requested_by,
                                1 if schedule.requested_by_ai else 0,
                                int(schedule.version),
                                int(schedule.execution_count),
                                int(schedule.missed_count),
                                int(schedule.failure_count),
                                schedule.last_run_utc,
                                schedule.last_occurrence_id,
                                schedule.last_remote_task_id,
                                schedule.last_error,
                                meta_json,
                                schedule.created_at_utc,
                                schedule.updated_at_utc,
                            ),
                        )
                    else:
                        if expected_version is not None and int(existing["version"]) != int(expected_version):
                            raise DistributedScheduleConflictError(
                                f"Concurrent modification detected on '{schedule.schedule_id}' "
                                f"(expected v{expected_version}, found v{existing['version']})."
                            )
                        conn.execute(
                            """
                            UPDATE distributed_schedules SET
                                task_id = ?, name = ?, description = ?, target_worker_id = ?,
                                capability_id = ?, capability_version = ?, arguments_json = ?, args_digest = ?, resource = ?,
                                schedule_type = ?, recurrence_json = ?, timezone_name = ?, windows_timezone = ?,
                                scheduled_for_utc = ?, next_run_utc = ?, expires_at_utc = ?, execution_limit = ?,
                                misfire_policy = ?, retry_policy_json = ?, status = ?, requires_approval = ?,
                                declared_risk = ?, version = ?, execution_count = ?, missed_count = ?, failure_count = ?,
                                last_run_utc = ?, last_occurrence_id = ?, last_remote_task_id = ?, last_error = ?,
                                metadata_json = ?, updated_at = ?
                            WHERE schedule_id = ?
                            """,
                            (
                                schedule.task_id,
                                schedule.name,
                                schedule.description,
                                schedule.target_worker_id,
                                schedule.capability_id,
                                schedule.capability_version,
                                args_json,
                                schedule.args_digest,
                                schedule.resource,
                                schedule.schedule_type.value,
                                rec_json,
                                schedule.timezone_name,
                                schedule.windows_timezone,
                                float(schedule.scheduled_for_utc),
                                schedule.next_run_utc,
                                schedule.expires_at_utc,
                                schedule.execution_limit,
                                schedule.misfire_policy.value,
                                retry_json,
                                schedule.status.value,
                                1 if schedule.requires_approval else 0,
                                schedule.declared_risk.value,
                                int(schedule.version),
                                int(schedule.execution_count),
                                int(schedule.missed_count),
                                int(schedule.failure_count),
                                schedule.last_run_utc,
                                schedule.last_occurrence_id,
                                schedule.last_remote_task_id,
                                schedule.last_error,
                                meta_json,
                                schedule.updated_at_utc,
                                schedule.schedule_id,
                            ),
                        )
            finally:
                conn.close()
        return schedule

    def get_schedule(self, schedule_id: str) -> Optional[DistributedSchedule]:
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                row = conn.execute(
                    "SELECT * FROM distributed_schedules WHERE schedule_id = ?",
                    (schedule_id,),
                ).fetchone()
                return self._row_to_schedule(row) if row else None
            finally:
                conn.close()

    def list_schedules(
        self,
        *,
        status: Optional[DistributedScheduleStatus] = None,
        worker_id: Optional[str] = None,
        limit: int = 200,
    ) -> List[DistributedSchedule]:
        clauses: List[str] = []
        params: List[Any] = []
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        if worker_id:
            clauses.append("target_worker_id = ?")
            params.append(worker_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM distributed_schedules {where} ORDER BY created_at DESC LIMIT ?"
        params.append(int(limit))
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                rows = conn.execute(sql, tuple(params)).fetchall()
                return [self._row_to_schedule(r) for r in rows]
            finally:
                conn.close()

    def count_active_schedules(self) -> int:
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM distributed_schedules WHERE status IN ('SCHEDULED', 'DUE', 'DISPATCHING', 'RUNNING', 'PAUSED')"
                ).fetchone()
                return int(row["cnt"]) if row else 0
            finally:
                conn.close()

    def get_due_schedules(self, now_utc_ts: float) -> List[DistributedSchedule]:
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                rows = conn.execute(
                    """
                    SELECT * FROM distributed_schedules
                    WHERE status IN ('SCHEDULED', 'DUE')
                      AND next_run_utc IS NOT NULL
                      AND next_run_utc <= ?
                    ORDER BY next_run_utc ASC
                    """,
                    (float(now_utc_ts),),
                ).fetchall()
                return [self._row_to_schedule(r) for r in rows]
            finally:
                conn.close()

    def try_claim_occurrence(self, occ: DistributedScheduledOccurrence) -> bool:
        """Atomically insert occurrence row once per idempotency_key (returns False on duplicate)."""
        args_json = json.dumps(occ.arguments or {}, sort_keys=True, ensure_ascii=True)
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    cur = conn.execute(
                        """
                        INSERT OR IGNORE INTO distributed_schedule_occurrences (
                            occurrence_id, schedule_id, schedule_version, hub_id, target_worker_id,
                            capability_id, arguments_json, args_digest, idempotency_key,
                            scheduled_for_utc, scheduled_local_iso, timezone_name,
                            status, attempt_count, max_retries, is_misfire, misfire_policy_applied,
                            remote_task_id, operation_id, approval_token_id,
                            dispatched_at_utc, receipt_received_at_utc, completed_at_utc,
                            error_code, error_message, outcome_summary, needs_reconciliation,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            occ.occurrence_id,
                            occ.schedule_id,
                            int(occ.schedule_version),
                            occ.hub_id,
                            occ.target_worker_id,
                            occ.capability_id,
                            args_json,
                            occ.args_digest,
                            occ.idempotency_key,
                            float(occ.scheduled_for_utc),
                            occ.scheduled_local_iso,
                            occ.timezone_name,
                            occ.status.value,
                            int(occ.attempt_count),
                            int(occ.max_retries),
                            1 if occ.is_misfire else 0,
                            occ.misfire_policy_applied,
                            occ.remote_task_id,
                            occ.operation_id,
                            occ.approval_token_id,
                            occ.dispatched_at_utc,
                            occ.receipt_received_at_utc,
                            occ.completed_at_utc,
                            occ.error_code,
                            occ.error_message,
                            occ.outcome_summary,
                            1 if occ.needs_reconciliation else 0,
                            occ.created_at_utc,
                            occ.updated_at_utc,
                        ),
                    )
                    return cur.rowcount == 1
            finally:
                conn.close()

    def save_occurrence(self, occ: DistributedScheduledOccurrence) -> DistributedScheduledOccurrence:
        occ.updated_at_utc = utc_now_iso()
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        UPDATE distributed_schedule_occurrences SET
                            status = ?, attempt_count = ?, is_misfire = ?, misfire_policy_applied = ?,
                            remote_task_id = ?, operation_id = ?, approval_token_id = ?,
                            dispatched_at_utc = ?, receipt_received_at_utc = ?, completed_at_utc = ?,
                            error_code = ?, error_message = ?, outcome_summary = ?,
                            needs_reconciliation = ?, updated_at = ?
                        WHERE occurrence_id = ?
                        """,
                        (
                            occ.status.value,
                            int(occ.attempt_count),
                            1 if occ.is_misfire else 0,
                            occ.misfire_policy_applied,
                            occ.remote_task_id,
                            occ.operation_id,
                            occ.approval_token_id,
                            occ.dispatched_at_utc,
                            occ.receipt_received_at_utc,
                            occ.completed_at_utc,
                            occ.error_code,
                            occ.error_message,
                            occ.outcome_summary,
                            1 if occ.needs_reconciliation else 0,
                            occ.updated_at_utc,
                            occ.occurrence_id,
                        ),
                    )
            finally:
                conn.close()
        return occ

    def get_occurrence(self, occurrence_id: str) -> Optional[DistributedScheduledOccurrence]:
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                row = conn.execute(
                    "SELECT * FROM distributed_schedule_occurrences WHERE occurrence_id = ?",
                    (occurrence_id,),
                ).fetchone()
                return self._row_to_occurrence(row) if row else None
            finally:
                conn.close()

    def get_occurrence_by_idempotency(self, idempotency_key: str) -> Optional[DistributedScheduledOccurrence]:
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                row = conn.execute(
                    "SELECT * FROM distributed_schedule_occurrences WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                return self._row_to_occurrence(row) if row else None
            finally:
                conn.close()

    def list_occurrences(
        self,
        *,
        schedule_id: Optional[str] = None,
        limit: int = 100,
    ) -> List[DistributedScheduledOccurrence]:
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                if schedule_id:
                    rows = conn.execute(
                        "SELECT * FROM distributed_schedule_occurrences WHERE schedule_id = ? ORDER BY scheduled_for_utc DESC LIMIT ?",
                        (schedule_id, int(limit)),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM distributed_schedule_occurrences ORDER BY created_at DESC LIMIT ?",
                        (int(limit),),
                    ).fetchall()
                return [self._row_to_occurrence(r) for r in rows]
            finally:
                conn.close()

    def list_occurrences_needing_reconciliation(self) -> List[DistributedScheduledOccurrence]:
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                rows = conn.execute(
                    """
                    SELECT * FROM distributed_schedule_occurrences
                    WHERE needs_reconciliation = 1
                       OR status IN ('DISPATCH_PENDING', 'RECEIPT_RECEIVED', 'RUNNING', 'UNKNOWN_OUTCOME')
                    ORDER BY created_at ASC
                    """
                ).fetchall()
                return [self._row_to_occurrence(r) for r in rows]
            finally:
                conn.close()

    def record_dispatch_attempt(self, attempt: DistributedDispatchAttempt) -> None:
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO distributed_schedule_dispatch_attempts (
                            attempt_id, occurrence_id, schedule_id, attempt_no,
                            remote_task_id, target_worker_id, idempotency_key,
                            status, error_code, error_message, dispatched_at_utc, finished_at_utc
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            attempt.attempt_id,
                            attempt.occurrence_id,
                            attempt.schedule_id,
                            int(attempt.attempt_no),
                            attempt.remote_task_id,
                            attempt.target_worker_id,
                            attempt.idempotency_key,
                            attempt.status,
                            attempt.error_code,
                            attempt.error_message,
                            attempt.dispatched_at_utc,
                            attempt.finished_at_utc,
                        ),
                    )
            finally:
                conn.close()

    def list_dispatch_attempts(self, occurrence_id: str) -> List[DistributedDispatchAttempt]:
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                rows = conn.execute(
                    "SELECT * FROM distributed_schedule_dispatch_attempts WHERE occurrence_id = ? ORDER BY attempt_no ASC",
                    (occurrence_id,),
                ).fetchall()
                return [
                    DistributedDispatchAttempt(
                        attempt_id=r["attempt_id"],
                        occurrence_id=r["occurrence_id"],
                        schedule_id=r["schedule_id"],
                        attempt_no=int(r["attempt_no"]),
                        remote_task_id=r["remote_task_id"],
                        target_worker_id=r["target_worker_id"],
                        idempotency_key=r["idempotency_key"],
                        status=r["status"],
                        error_code=r["error_code"],
                        error_message=r["error_message"],
                        dispatched_at_utc=r["dispatched_at_utc"],
                        finished_at_utc=r["finished_at_utc"],
                    )
                    for r in rows
                ]
            finally:
                conn.close()

    def append_history(
        self,
        *,
        schedule_id: str,
        occurrence_id: str = "",
        event_type: str,
        actor: str = "hub",
        outcome: str = "",
        details: str = "",
    ) -> None:
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO distributed_schedule_history (
                            schedule_id, occurrence_id, event_type, actor, outcome, details, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            schedule_id,
                            occurrence_id,
                            event_type,
                            actor,
                            outcome,
                            details,
                            utc_now_iso(),
                        ),
                    )
            finally:
                conn.close()

    def list_history(self, schedule_id: str, *, limit: int = 100) -> List[Dict[str, Any]]:
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                rows = conn.execute(
                    "SELECT * FROM distributed_schedule_history WHERE schedule_id = ? ORDER BY seq DESC LIMIT ?",
                    (schedule_id, int(limit)),
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def list_incomplete_schedules_for_recovery(self) -> List[DistributedSchedule]:
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                rows = conn.execute(
                    """
                    SELECT * FROM distributed_schedules
                    WHERE status IN ('SCHEDULED', 'DUE', 'DISPATCHING', 'RUNNING', 'UNKNOWN_OUTCOME')
                    ORDER BY updated_at ASC
                    """
                ).fetchall()
                return [self._row_to_schedule(r) for r in rows]
            finally:
                conn.close()
