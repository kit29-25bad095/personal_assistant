"""Durable SQLite persistence repository for schedules, occurrences, and audit events."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional

from jarvis.execution.execution_events import redact_sensitive_data
from jarvis.memory.database import DatabaseManager
from jarvis.scheduler.models import (
    MissedRunPolicyType,
    OccurrenceState,
    RecurrenceRule,
    ScheduleOccurrence,
    ScheduleRecord,
    ScheduleRiskTier,
    ScheduleState,
    ScheduleType,
)
from jarvis.scheduler.schedule_events import ScheduleEvent, ScheduleEventType

logger = logging.getLogger("jarvis.scheduler.repository")


class ScheduleRepository:
    """Thread-safe SQLite repository preserving WAL mode, parameterized SQL, and FK integrity."""

    SCHEMA_VERSION = 1

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self._lock = threading.Lock()
        self.init_scheduler_schema()

    def init_scheduler_schema(self) -> None:
        """Initialize and migrate scheduler tables inside the existing JARVIS SQLite database."""
        with self._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.executescript(
                        """
                        CREATE TABLE IF NOT EXISTS scheduler_schema_meta (
                            version INTEGER PRIMARY KEY,
                            migrated_at REAL NOT NULL
                        );

                        CREATE TABLE IF NOT EXISTS schedules (
                            schedule_id TEXT PRIMARY KEY,
                            name TEXT NOT NULL,
                            description TEXT DEFAULT '',
                            schedule_type TEXT NOT NULL,
                            status TEXT NOT NULL,
                            objective TEXT NOT NULL,
                            action_type TEXT DEFAULT 'plan',
                            tool_name TEXT,
                            tool_input_json TEXT DEFAULT '{}',
                            linked_plan_id TEXT,
                            linked_plan_json TEXT,
                            linked_plan_version INTEGER DEFAULT 1,
                            recurrence_json TEXT,
                            timezone_name TEXT NOT NULL DEFAULT 'UTC',
                            windows_timezone TEXT,
                            missed_run_policy TEXT NOT NULL DEFAULT 'SKIP_MISSED',
                            max_catch_up INTEGER DEFAULT 3,
                            execution_policy_json TEXT DEFAULT '{}',
                            risk_tier TEXT NOT NULL DEFAULT 'LOW',
                            requires_approval INTEGER DEFAULT 0,
                            next_run_utc REAL,
                            last_run_utc REAL,
                            last_occurrence_id TEXT,
                            last_execution_id TEXT,
                            version INTEGER DEFAULT 1,
                            execution_count INTEGER DEFAULT 0,
                            missed_count INTEGER DEFAULT 0,
                            failure_count INTEGER DEFAULT 0,
                            last_error TEXT,
                            created_at REAL NOT NULL,
                            updated_at REAL NOT NULL,
                            end_date_utc REAL,
                            execution_limit INTEGER,
                            metadata_json TEXT DEFAULT '{}'
                        );

                        CREATE INDEX IF NOT EXISTS idx_schedules_due
                            ON schedules(status, next_run_utc);

                        CREATE TABLE IF NOT EXISTS schedule_occurrences (
                            occurrence_id TEXT PRIMARY KEY,
                            schedule_id TEXT NOT NULL,
                            schedule_version INTEGER DEFAULT 1,
                            idempotency_key TEXT NOT NULL UNIQUE,
                            scheduled_for_utc REAL NOT NULL,
                            scheduled_local_iso TEXT DEFAULT '',
                            timezone_name TEXT NOT NULL DEFAULT 'UTC',
                            state TEXT NOT NULL,
                            is_missed INTEGER DEFAULT 0,
                            missed_reason TEXT,
                            claimed_by TEXT,
                            claimed_at REAL,
                            dispatched_at REAL,
                            completed_at REAL,
                            t6_task_id TEXT,
                            plan_id TEXT,
                            plan_version INTEGER,
                            approval_required INTEGER DEFAULT 0,
                            approval_token TEXT,
                            error_message TEXT,
                            outcome_summary TEXT,
                            retry_count INTEGER DEFAULT 0,
                            created_at REAL NOT NULL,
                            updated_at REAL NOT NULL,
                            metadata_json TEXT DEFAULT '{}',
                            FOREIGN KEY(schedule_id) REFERENCES schedules(schedule_id) ON DELETE CASCADE
                        );

                        CREATE INDEX IF NOT EXISTS idx_occ_sched_time
                            ON schedule_occurrences(schedule_id, scheduled_for_utc DESC);
                        CREATE INDEX IF NOT EXISTS idx_occ_state
                            ON schedule_occurrences(state, updated_at);

                        CREATE TABLE IF NOT EXISTS schedule_events (
                            event_id TEXT PRIMARY KEY,
                            schedule_id TEXT NOT NULL,
                            occurrence_id TEXT,
                            t6_task_id TEXT,
                            event_type TEXT NOT NULL,
                            outcome TEXT DEFAULT 'INFO',
                            timestamp REAL NOT NULL,
                            metadata_json TEXT DEFAULT '{}',
                            correlation_id TEXT
                        );

                        CREATE INDEX IF NOT EXISTS idx_sched_events_lookup
                            ON schedule_events(schedule_id, timestamp DESC);
                        """
                    )
                    conn.execute(
                        "INSERT OR REPLACE INTO scheduler_schema_meta (version, migrated_at) VALUES (?, ?)",
                        (self.SCHEMA_VERSION, time.time()),
                    )
            except Exception as exc:
                logger.error(f"Failed to initialize scheduler SQLite schema: {exc}")
                raise
            finally:
                conn.close()

    # -------------------------------------------------------------------------
    # Schedules CRUD (Atomic UPDATE vs INSERT, avoiding CASCADE deletes)
    # -------------------------------------------------------------------------

    def save_schedule(self, schedule: ScheduleRecord) -> None:
        """Create or update a schedule atomically without cascading deletes."""
        with self._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    exists = conn.execute(
                        "SELECT 1 FROM schedules WHERE schedule_id = ?",
                        (schedule.schedule_id,),
                    ).fetchone()
                    rec_json = (
                        json.dumps(schedule.recurrence_rule.to_dict())
                        if schedule.recurrence_rule
                        else None
                    )
                    tool_in_json = json.dumps(redact_sensitive_data(schedule.tool_input))
                    exec_pol_json = json.dumps(redact_sensitive_data(schedule.execution_policy_meta))
                    meta_json = json.dumps(redact_sensitive_data(schedule.metadata))

                    if exists:
                        conn.execute(
                            """
                            UPDATE schedules SET
                                name = ?, description = ?, schedule_type = ?, status = ?,
                                objective = ?, action_type = ?, tool_name = ?, tool_input_json = ?,
                                linked_plan_id = ?, linked_plan_json = ?, linked_plan_version = ?,
                                recurrence_json = ?, timezone_name = ?, windows_timezone = ?,
                                missed_run_policy = ?, max_catch_up = ?, execution_policy_json = ?,
                                risk_tier = ?, requires_approval = ?, next_run_utc = ?,
                                last_run_utc = ?, last_occurrence_id = ?, last_execution_id = ?,
                                version = ?, execution_count = ?, missed_count = ?, failure_count = ?,
                                last_error = ?, updated_at = ?, end_date_utc = ?,
                                execution_limit = ?, metadata_json = ?
                            WHERE schedule_id = ?
                            """,
                            (
                                schedule.name,
                                schedule.description,
                                schedule.schedule_type.value,
                                schedule.status.value,
                                schedule.objective,
                                schedule.action_type,
                                schedule.tool_name,
                                tool_in_json,
                                schedule.linked_plan_id,
                                schedule.linked_plan_json,
                                schedule.linked_plan_version,
                                rec_json,
                                schedule.timezone_name,
                                schedule.windows_timezone,
                                schedule.missed_run_policy.value,
                                schedule.max_catch_up,
                                exec_pol_json,
                                schedule.risk_tier.value,
                                1 if schedule.requires_approval else 0,
                                schedule.next_run_utc,
                                schedule.last_run_utc,
                                schedule.last_occurrence_id,
                                schedule.last_execution_id,
                                schedule.version,
                                schedule.execution_count,
                                schedule.missed_count,
                                schedule.failure_count,
                                schedule.last_error,
                                schedule.updated_at,
                                schedule.end_date_utc,
                                schedule.execution_limit,
                                meta_json,
                                schedule.schedule_id,
                            ),
                        )
                    else:
                        conn.execute(
                            """
                            INSERT INTO schedules (
                                schedule_id, name, description, schedule_type, status,
                                objective, action_type, tool_name, tool_input_json,
                                linked_plan_id, linked_plan_json, linked_plan_version,
                                recurrence_json, timezone_name, windows_timezone,
                                missed_run_policy, max_catch_up, execution_policy_json,
                                risk_tier, requires_approval, next_run_utc, last_run_utc,
                                last_occurrence_id, last_execution_id, version,
                                execution_count, missed_count, failure_count, last_error,
                                created_at, updated_at, end_date_utc, execution_limit,
                                metadata_json
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                schedule.schedule_id,
                                schedule.name,
                                schedule.description,
                                schedule.schedule_type.value,
                                schedule.status.value,
                                schedule.objective,
                                schedule.action_type,
                                schedule.tool_name,
                                tool_in_json,
                                schedule.linked_plan_id,
                                schedule.linked_plan_json,
                                schedule.linked_plan_version,
                                rec_json,
                                schedule.timezone_name,
                                schedule.windows_timezone,
                                schedule.missed_run_policy.value,
                                schedule.max_catch_up,
                                exec_pol_json,
                                schedule.risk_tier.value,
                                1 if schedule.requires_approval else 0,
                                schedule.next_run_utc,
                                schedule.last_run_utc,
                                schedule.last_occurrence_id,
                                schedule.last_execution_id,
                                schedule.version,
                                schedule.execution_count,
                                schedule.missed_count,
                                schedule.failure_count,
                                schedule.last_error,
                                schedule.created_at,
                                schedule.updated_at,
                                schedule.end_date_utc,
                                schedule.execution_limit,
                                meta_json,
                            ),
                        )
            finally:
                conn.close()

    def get_schedule(self, schedule_id: str) -> Optional[ScheduleRecord]:
        """Fetch a schedule by ID."""
        conn = self.db.get_connection()
        try:
            row = conn.execute(
                "SELECT * FROM schedules WHERE schedule_id = ?",
                (schedule_id,),
            ).fetchone()
            return self._row_to_schedule(row) if row else None
        finally:
            conn.close()

    def list_schedules(
        self,
        status: Optional[ScheduleState] = None,
        limit: int = 100,
    ) -> List[ScheduleRecord]:
        """List persisted schedules ordered by next run / updated time."""
        conn = self.db.get_connection()
        try:
            if status is not None:
                cur = conn.execute(
                    "SELECT * FROM schedules WHERE status = ? ORDER BY COALESCE(next_run_utc, 99999999999.0) ASC, updated_at DESC LIMIT ?",
                    (status.value, limit),
                )
            else:
                cur = conn.execute(
                    "SELECT * FROM schedules ORDER BY COALESCE(next_run_utc, 99999999999.0) ASC, updated_at DESC LIMIT ?",
                    (limit,),
                )
            return [self._row_to_schedule(r) for r in cur.fetchall()]
        finally:
            conn.close()

    def get_due_schedules(self, now_utc: float) -> List[ScheduleRecord]:
        """Fetch all ACTIVE schedules whose next_run_utc is <= now_utc."""
        conn = self.db.get_connection()
        try:
            cur = conn.execute(
                """
                SELECT * FROM schedules
                WHERE status = 'ACTIVE' AND next_run_utc IS NOT NULL AND next_run_utc <= ?
                ORDER BY next_run_utc ASC
                """,
                (now_utc,),
            )
            return [self._row_to_schedule(r) for r in cur.fetchall()]
        finally:
            conn.close()

    def count_active_schedules(self) -> int:
        conn = self.db.get_connection()
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM schedules WHERE status = 'ACTIVE'"
            ).fetchone()
            return int(row["cnt"]) if row else 0
        finally:
            conn.close()

    def delete_schedule(self, schedule_id: str) -> bool:
        """Delete a schedule and its child occurrences cleanly."""
        with self._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    cur = conn.execute(
                        "DELETE FROM schedules WHERE schedule_id = ?",
                        (schedule_id,),
                    )
                    return cur.rowcount > 0
            finally:
                conn.close()

    # -------------------------------------------------------------------------
    # Occurrences & Atomic Idempotency Claiming
    # -------------------------------------------------------------------------

    def save_occurrence(self, occ: ScheduleOccurrence) -> None:
        """Insert or update an occurrence without violating unique idempotency constraint."""
        with self._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    exists = conn.execute(
                        "SELECT 1 FROM schedule_occurrences WHERE occurrence_id = ?",
                        (occ.occurrence_id,),
                    ).fetchone()
                    meta_json = json.dumps(redact_sensitive_data(occ.metadata))
                    if exists:
                        conn.execute(
                            """
                            UPDATE schedule_occurrences SET
                                schedule_version = ?, scheduled_for_utc = ?, scheduled_local_iso = ?,
                                timezone_name = ?, state = ?, is_missed = ?, missed_reason = ?,
                                claimed_by = ?, claimed_at = ?, dispatched_at = ?, completed_at = ?,
                                t6_task_id = ?, plan_id = ?, plan_version = ?, approval_required = ?,
                                approval_token = ?, error_message = ?, outcome_summary = ?,
                                retry_count = ?, updated_at = ?, metadata_json = ?
                            WHERE occurrence_id = ?
                            """,
                            (
                                occ.schedule_version,
                                occ.scheduled_for_utc,
                                occ.scheduled_local_iso,
                                occ.timezone_name,
                                occ.state.value,
                                1 if occ.is_missed else 0,
                                occ.missed_reason,
                                occ.claimed_by,
                                occ.claimed_at,
                                occ.dispatched_at,
                                occ.completed_at,
                                occ.t6_task_id,
                                occ.plan_id,
                                occ.plan_version,
                                1 if occ.approval_required else 0,
                                occ.approval_token,
                                occ.error_message,
                                occ.outcome_summary,
                                occ.retry_count,
                                occ.updated_at,
                                meta_json,
                                occ.occurrence_id,
                            ),
                        )
                    else:
                        conn.execute(
                            """
                            INSERT INTO schedule_occurrences (
                                occurrence_id, schedule_id, schedule_version, idempotency_key,
                                scheduled_for_utc, scheduled_local_iso, timezone_name, state,
                                is_missed, missed_reason, claimed_by, claimed_at, dispatched_at,
                                completed_at, t6_task_id, plan_id, plan_version, approval_required,
                                approval_token, error_message, outcome_summary, retry_count,
                                created_at, updated_at, metadata_json
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                occ.occurrence_id,
                                occ.schedule_id,
                                occ.schedule_version,
                                occ.idempotency_key,
                                occ.scheduled_for_utc,
                                occ.scheduled_local_iso,
                                occ.timezone_name,
                                occ.state.value,
                                1 if occ.is_missed else 0,
                                occ.missed_reason,
                                occ.claimed_by,
                                occ.claimed_at,
                                occ.dispatched_at,
                                occ.completed_at,
                                occ.t6_task_id,
                                occ.plan_id,
                                occ.plan_version,
                                1 if occ.approval_required else 0,
                                occ.approval_token,
                                occ.error_message,
                                occ.outcome_summary,
                                occ.retry_count,
                                occ.created_at,
                                occ.updated_at,
                                meta_json,
                            ),
                        )
            finally:
                conn.close()

    def atomic_claim_occurrence(self, occ: ScheduleOccurrence, worker_id: str) -> bool:
        """Atomically claim a scheduled occurrence by idempotency_key inside SQLite transaction.

        Guarantees that two workers or scheduler instances cannot claim or dispatch
        the same scheduled occurrence twice.
        """
        now = time.time()
        with self._lock:
            conn = self.db.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                existing = conn.execute(
                    "SELECT occurrence_id, state, claimed_by FROM schedule_occurrences WHERE idempotency_key = ?",
                    (occ.idempotency_key,),
                ).fetchone()

                if existing:
                    existing_state = existing["state"]
                    if existing["claimed_by"] is not None or existing_state not in ("PENDING", "DUE"):
                        conn.rollback()
                        return False
                    cur = conn.execute(
                        """
                        UPDATE schedule_occurrences
                        SET state = 'QUEUED', claimed_by = ?, claimed_at = ?, updated_at = ?
                        WHERE occurrence_id = ? AND claimed_by IS NULL AND state IN ('PENDING', 'DUE')
                        """,
                        (worker_id, now, now, existing["occurrence_id"]),
                    )
                    conn.commit()
                    if cur.rowcount > 0:
                        occ.occurrence_id = existing["occurrence_id"]
                        occ.state = OccurrenceState.QUEUED
                        occ.claimed_by = worker_id
                        occ.claimed_at = now
                        occ.updated_at = now
                        return True
                    return False

                # Insert fresh claimed occurrence with UNIQUE(idempotency_key) enforcement
                occ.state = OccurrenceState.QUEUED
                occ.claimed_by = worker_id
                occ.claimed_at = now
                occ.updated_at = now
                try:
                    conn.execute(
                        """
                        INSERT INTO schedule_occurrences (
                            occurrence_id, schedule_id, schedule_version, idempotency_key,
                            scheduled_for_utc, scheduled_local_iso, timezone_name, state,
                            is_missed, missed_reason, claimed_by, claimed_at, dispatched_at,
                            completed_at, t6_task_id, plan_id, plan_version, approval_required,
                            approval_token, error_message, outcome_summary, retry_count,
                            created_at, updated_at, metadata_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            occ.occurrence_id,
                            occ.schedule_id,
                            occ.schedule_version,
                            occ.idempotency_key,
                            occ.scheduled_for_utc,
                            occ.scheduled_local_iso,
                            occ.timezone_name,
                            occ.state.value,
                            1 if occ.is_missed else 0,
                            occ.missed_reason,
                            occ.claimed_by,
                            occ.claimed_at,
                            occ.dispatched_at,
                            occ.completed_at,
                            occ.t6_task_id,
                            occ.plan_id,
                            occ.plan_version,
                            1 if occ.approval_required else 0,
                            occ.approval_token,
                            occ.error_message,
                            occ.outcome_summary,
                            occ.retry_count,
                            occ.created_at,
                            occ.updated_at,
                            json.dumps(redact_sensitive_data(occ.metadata)),
                        ),
                    )
                    conn.commit()
                    return True
                except sqlite3.IntegrityError:
                    conn.rollback()
                    return False
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise
            finally:
                conn.close()

    def get_occurrence_by_idempotency_key(self, idempotency_key: str) -> Optional[ScheduleOccurrence]:
        conn = self.db.get_connection()
        try:
            row = conn.execute(
                "SELECT * FROM schedule_occurrences WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            return self._row_to_occurrence(row) if row else None
        finally:
            conn.close()

    def get_occurrence(self, occurrence_id: str) -> Optional[ScheduleOccurrence]:
        conn = self.db.get_connection()
        try:
            row = conn.execute(
                "SELECT * FROM schedule_occurrences WHERE occurrence_id = ?",
                (occurrence_id,),
            ).fetchone()
            return self._row_to_occurrence(row) if row else None
        finally:
            conn.close()

    def list_occurrences(
        self,
        schedule_id: Optional[str] = None,
        state: Optional[OccurrenceState] = None,
        limit: int = 50,
    ) -> List[ScheduleOccurrence]:
        conn = self.db.get_connection()
        try:
            if schedule_id and state:
                cur = conn.execute(
                    "SELECT * FROM schedule_occurrences WHERE schedule_id = ? AND state = ? ORDER BY scheduled_for_utc DESC LIMIT ?",
                    (schedule_id, state.value, limit),
                )
            elif schedule_id:
                cur = conn.execute(
                    "SELECT * FROM schedule_occurrences WHERE schedule_id = ? ORDER BY scheduled_for_utc DESC LIMIT ?",
                    (schedule_id, limit),
                )
            elif state:
                cur = conn.execute(
                    "SELECT * FROM schedule_occurrences WHERE state = ? ORDER BY scheduled_for_utc DESC LIMIT ?",
                    (state.value, limit),
                )
            else:
                cur = conn.execute(
                    "SELECT * FROM schedule_occurrences ORDER BY scheduled_for_utc DESC LIMIT ?",
                    (limit,),
                )
            return [self._row_to_occurrence(r) for r in cur.fetchall()]
        finally:
            conn.close()

    # -------------------------------------------------------------------------
    # Events
    # -------------------------------------------------------------------------

    def save_event(self, event: ScheduleEvent) -> None:
        with self._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO schedule_events (
                            event_id, schedule_id, occurrence_id, t6_task_id,
                            event_type, outcome, timestamp, metadata_json, correlation_id
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            event.event_id,
                            event.schedule_id,
                            event.occurrence_id,
                            event.t6_task_id,
                            event.event_type.value,
                            event.outcome,
                            event.timestamp,
                            json.dumps(redact_sensitive_data(event.metadata)),
                            event.correlation_id,
                        ),
                    )
            finally:
                conn.close()

    def list_events(self, schedule_id: Optional[str] = None, limit: int = 100) -> List[ScheduleEvent]:
        conn = self.db.get_connection()
        try:
            if schedule_id:
                cur = conn.execute(
                    "SELECT * FROM schedule_events WHERE schedule_id = ? ORDER BY timestamp DESC LIMIT ?",
                    (schedule_id, limit),
                )
            else:
                cur = conn.execute(
                    "SELECT * FROM schedule_events ORDER BY timestamp DESC LIMIT ?",
                    (limit,),
                )
            return [
                ScheduleEvent(
                    event_id=r["event_id"],
                    schedule_id=r["schedule_id"],
                    occurrence_id=r["occurrence_id"],
                    t6_task_id=r["t6_task_id"],
                    event_type=ScheduleEventType(r["event_type"]),
                    outcome=r["outcome"],
                    timestamp=r["timestamp"],
                    metadata=json.loads(r["metadata_json"] or "{}"),
                    correlation_id=r["correlation_id"],
                )
                for r in cur.fetchall()
            ]
        finally:
            conn.close()

    # -------------------------------------------------------------------------
    # Mappers
    # -------------------------------------------------------------------------

    @staticmethod
    def _row_to_schedule(row: sqlite3.Row) -> ScheduleRecord:
        rec_raw = row["recurrence_json"]
        rec_rule = RecurrenceRule.from_dict(json.loads(rec_raw)) if rec_raw else None
        return ScheduleRecord(
            schedule_id=row["schedule_id"],
            name=row["name"],
            description=row["description"] or "",
            schedule_type=ScheduleType(row["schedule_type"]),
            status=ScheduleState(row["status"]),
            objective=row["objective"],
            action_type=row["action_type"] or "plan",
            tool_name=row["tool_name"],
            tool_input=json.loads(row["tool_input_json"] or "{}"),
            linked_plan_id=row["linked_plan_id"],
            linked_plan_json=row["linked_plan_json"],
            linked_plan_version=int(row["linked_plan_version"] or 1),
            recurrence_rule=rec_rule,
            timezone_name=row["timezone_name"] or "UTC",
            windows_timezone=row["windows_timezone"],
            missed_run_policy=MissedRunPolicyType(row["missed_run_policy"] or "SKIP_MISSED"),
            max_catch_up=int(row["max_catch_up"] or 3),
            execution_policy_meta=json.loads(row["execution_policy_json"] or "{}"),
            risk_tier=ScheduleRiskTier(row["risk_tier"] or "LOW"),
            requires_approval=bool(row["requires_approval"]),
            next_run_utc=row["next_run_utc"],
            last_run_utc=row["last_run_utc"],
            last_occurrence_id=row["last_occurrence_id"],
            last_execution_id=row["last_execution_id"],
            version=int(row["version"] or 1),
            execution_count=int(row["execution_count"] or 0),
            missed_count=int(row["missed_count"] or 0),
            failure_count=int(row["failure_count"] or 0),
            last_error=row["last_error"],
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            end_date_utc=row["end_date_utc"],
            execution_limit=row["execution_limit"],
            metadata=json.loads(row["metadata_json"] or "{}"),
        )

    @staticmethod
    def _row_to_occurrence(row: sqlite3.Row) -> ScheduleOccurrence:
        return ScheduleOccurrence(
            occurrence_id=row["occurrence_id"],
            schedule_id=row["schedule_id"],
            schedule_version=int(row["schedule_version"] or 1),
            idempotency_key=row["idempotency_key"],
            scheduled_for_utc=float(row["scheduled_for_utc"]),
            scheduled_local_iso=row["scheduled_local_iso"] or "",
            timezone_name=row["timezone_name"] or "UTC",
            state=OccurrenceState(row["state"]),
            is_missed=bool(row["is_missed"]),
            missed_reason=row["missed_reason"],
            claimed_by=row["claimed_by"],
            claimed_at=row["claimed_at"],
            dispatched_at=row["dispatched_at"],
            completed_at=row["completed_at"],
            t6_task_id=row["t6_task_id"],
            plan_id=row["plan_id"],
            plan_version=row["plan_version"],
            approval_required=bool(row["approval_required"]),
            approval_token=row["approval_token"],
            error_message=row["error_message"],
            outcome_summary=row["outcome_summary"],
            retry_count=int(row["retry_count"] or 0),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            metadata=json.loads(row["metadata_json"] or "{}"),
        )
