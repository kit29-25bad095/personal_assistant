"""Durable persistence repository for execution tasks, checkpoints, steps, approvals, and events."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional

from jarvis.execution.execution_events import ExecutionEvent, ExecutionEventType, redact_sensitive_data
from jarvis.execution.execution_models import (
    ApprovalRequestRecord,
    ExecutionCheckpoint,
    FailureType,
    StepExecutionRecord,
    StepExecutionState,
    TaskExecutionRecord,
    TaskState,
)
from jarvis.memory.database import DatabaseManager

logger = logging.getLogger("jarvis.execution.repository")


class ExecutionRepository:
    """Handles thread-safe persistence and querying of execution state in SQLite."""

    SCHEMA_VERSION = 1

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self._lock = threading.Lock()
        self.init_execution_schema()

    def init_execution_schema(self) -> None:
        """Create execution tables, indexes, and schema tracking."""
        with self._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.executescript(
                        """
                        CREATE TABLE IF NOT EXISTS execution_tasks (
                            task_id TEXT PRIMARY KEY,
                            title TEXT NOT NULL,
                            objective TEXT NOT NULL,
                            plan_id TEXT NOT NULL,
                            plan_version INTEGER DEFAULT 1,
                            state TEXT NOT NULL,
                            created_at REAL NOT NULL,
                            started_at REAL,
                            completed_at REAL,
                            updated_at REAL NOT NULL,
                            attempt_count INTEGER DEFAULT 0,
                            current_step_id TEXT,
                            progress_percentage REAL DEFAULT 0.0,
                            error_message TEXT,
                            final_outcome TEXT,
                            requires_approval INTEGER DEFAULT 0,
                            pending_approval_token TEXT,
                            is_paused INTEGER DEFAULT 0,
                            is_cancelled INTEGER DEFAULT 0,
                            checkpoint_id TEXT,
                            metadata_json TEXT DEFAULT '{}'
                        );

                        CREATE INDEX IF NOT EXISTS idx_exec_tasks_state 
                            ON execution_tasks(state, updated_at);

                        CREATE TABLE IF NOT EXISTS execution_steps (
                            step_id TEXT NOT NULL,
                            task_id TEXT NOT NULL,
                            sequence INTEGER NOT NULL,
                            title TEXT NOT NULL,
                            tool_name TEXT,
                            tool_input_json TEXT DEFAULT '{}',
                            state TEXT NOT NULL,
                            attempt_count INTEGER DEFAULT 0,
                            max_retries INTEGER DEFAULT 2,
                            started_at REAL,
                            completed_at REAL,
                            duration_seconds REAL DEFAULT 0.0,
                            result_data_json TEXT,
                            error_message TEXT,
                            failure_type TEXT DEFAULT 'NONE',
                            verification_passed INTEGER DEFAULT 0,
                            verification_details TEXT DEFAULT '',
                            requires_approval INTEGER DEFAULT 0,
                            approval_token TEXT,
                            approval_granted INTEGER DEFAULT 0,
                            is_reversible INTEGER DEFAULT 1,
                            has_external_effects INTEGER DEFAULT 0,
                            metadata_json TEXT DEFAULT '{}',
                            PRIMARY KEY (task_id, step_id),
                            FOREIGN KEY(task_id) REFERENCES execution_tasks(task_id) ON DELETE CASCADE
                        );

                        CREATE INDEX IF NOT EXISTS idx_exec_steps_lookup 
                            ON execution_steps(task_id, sequence);

                        CREATE TABLE IF NOT EXISTS execution_checkpoints (
                            checkpoint_id TEXT PRIMARY KEY,
                            task_id TEXT NOT NULL,
                            plan_id TEXT NOT NULL,
                            plan_version INTEGER DEFAULT 1,
                            task_state TEXT NOT NULL,
                            last_confirmed_step_id TEXT,
                            completed_step_ids_json TEXT DEFAULT '[]',
                            pending_step_ids_json TEXT DEFAULT '[]',
                            failed_step_ids_json TEXT DEFAULT '[]',
                            blocked_step_ids_json TEXT DEFAULT '[]',
                            step_records_json TEXT DEFAULT '{}',
                            timestamp REAL NOT NULL,
                            recovery_metadata_json TEXT DEFAULT '{}',
                            FOREIGN KEY(task_id) REFERENCES execution_tasks(task_id) ON DELETE CASCADE
                        );

                        CREATE INDEX IF NOT EXISTS idx_exec_chk_task 
                            ON execution_checkpoints(task_id, timestamp);

                        CREATE TABLE IF NOT EXISTS execution_approvals (
                            token TEXT PRIMARY KEY,
                            task_id TEXT NOT NULL,
                            step_id TEXT NOT NULL,
                            plan_id TEXT NOT NULL,
                            plan_version INTEGER DEFAULT 1,
                            tool_name TEXT NOT NULL,
                            tool_input_json TEXT DEFAULT '{}',
                            action_description TEXT NOT NULL,
                            risk_level TEXT NOT NULL,
                            expected_consequence TEXT NOT NULL,
                            created_at REAL NOT NULL,
                            timeout_seconds REAL DEFAULT 60.0,
                            status TEXT DEFAULT 'PENDING',
                            decision_timestamp REAL,
                            decision_reason TEXT,
                            used INTEGER DEFAULT 0,
                            FOREIGN KEY(task_id) REFERENCES execution_tasks(task_id) ON DELETE CASCADE
                        );

                        CREATE INDEX IF NOT EXISTS idx_exec_appr_lookup 
                            ON execution_approvals(task_id, step_id, status);

                        CREATE TABLE IF NOT EXISTS execution_events (
                            event_id TEXT PRIMARY KEY,
                            task_id TEXT NOT NULL,
                            step_id TEXT,
                            event_type TEXT NOT NULL,
                            timestamp REAL NOT NULL,
                            status TEXT DEFAULT 'INFO',
                            payload_json TEXT DEFAULT '{}',
                            correlation_id TEXT
                        );

                        CREATE INDEX IF NOT EXISTS idx_exec_events_task 
                            ON execution_events(task_id, timestamp);
                        """
                    )
            except Exception as exc:
                logger.error(f"Failed to initialize execution repository schema: {exc}")
                raise
            finally:
                conn.close()

    def save_task(self, task: TaskExecutionRecord) -> None:
        """Create or update a task record transactionally."""
        with self._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    # Check if task already exists
                    existing = conn.execute(
                        "SELECT 1 FROM execution_tasks WHERE task_id = ?", (task.task_id,)
                    ).fetchone()
                    if existing:
                        conn.execute(
                            """
                            UPDATE execution_tasks SET
                                title = ?, objective = ?, plan_id = ?, plan_version = ?,
                                state = ?, created_at = ?, started_at = ?, completed_at = ?, updated_at = ?,
                                attempt_count = ?, current_step_id = ?, progress_percentage = ?,
                                error_message = ?, final_outcome = ?, requires_approval = ?,
                                pending_approval_token = ?, is_paused = ?, is_cancelled = ?,
                                checkpoint_id = ?, metadata_json = ?
                            WHERE task_id = ?
                            """,
                            (
                                task.title,
                                task.objective,
                                task.plan_id,
                                task.plan_version,
                                task.state.value,
                                task.created_at,
                                task.started_at,
                                task.completed_at,
                                task.updated_at,
                                task.attempt_count,
                                task.current_step_id,
                                task.progress_percentage,
                                task.error_message,
                                task.final_outcome,
                                1 if task.requires_approval else 0,
                                task.pending_approval_token,
                                1 if task.is_paused else 0,
                                1 if task.is_cancelled else 0,
                                task.checkpoint_id,
                                json.dumps(redact_sensitive_data(task.metadata)),
                                task.task_id,
                            ),
                        )
                    else:
                        conn.execute(
                            """
                            INSERT INTO execution_tasks (
                                task_id, title, objective, plan_id, plan_version,
                                state, created_at, started_at, completed_at, updated_at,
                                attempt_count, current_step_id, progress_percentage,
                                error_message, final_outcome, requires_approval,
                                pending_approval_token, is_paused, is_cancelled,
                                checkpoint_id, metadata_json
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                task.task_id,
                                task.title,
                                task.objective,
                                task.plan_id,
                                task.plan_version,
                                task.state.value,
                                task.created_at,
                                task.started_at,
                                task.completed_at,
                                task.updated_at,
                                task.attempt_count,
                                task.current_step_id,
                                task.progress_percentage,
                                task.error_message,
                                task.final_outcome,
                                1 if task.requires_approval else 0,
                                task.pending_approval_token,
                                1 if task.is_paused else 0,
                                1 if task.is_cancelled else 0,
                                task.checkpoint_id,
                                json.dumps(redact_sensitive_data(task.metadata)),
                            ),
                        )
            finally:
                conn.close()

    def get_task(self, task_id: str) -> Optional[TaskExecutionRecord]:
        """Fetch task record by ID."""
        conn = self.db.get_connection()
        try:
            row = conn.execute("SELECT * FROM execution_tasks WHERE task_id = ?", (task_id,)).fetchone()
            if not row:
                return None
            return TaskExecutionRecord(
                task_id=row["task_id"],
                title=row["title"],
                objective=row["objective"],
                plan_id=row["plan_id"],
                plan_version=row["plan_version"],
                state=TaskState(row["state"]),
                created_at=row["created_at"],
                started_at=row["started_at"],
                completed_at=row["completed_at"],
                updated_at=row["updated_at"],
                attempt_count=row["attempt_count"],
                current_step_id=row["current_step_id"],
                progress_percentage=row["progress_percentage"],
                error_message=row["error_message"],
                final_outcome=row["final_outcome"],
                requires_approval=bool(row["requires_approval"]),
                pending_approval_token=row["pending_approval_token"],
                is_paused=bool(row["is_paused"]),
                is_cancelled=bool(row["is_cancelled"]),
                checkpoint_id=row["checkpoint_id"],
                metadata=json.loads(row["metadata_json"] or "{}"),
            )
        finally:
            conn.close()

    def list_tasks(self, state: Optional[TaskState] = None, limit: int = 50) -> List[TaskExecutionRecord]:
        """List tasks ordered by most recently updated."""
        conn = self.db.get_connection()
        try:
            if state:
                cursor = conn.execute(
                    "SELECT * FROM execution_tasks WHERE state = ? ORDER BY updated_at DESC LIMIT ?",
                    (state.value, limit),
                )
            else:
                cursor = conn.execute(
                    "SELECT * FROM execution_tasks ORDER BY updated_at DESC LIMIT ?",
                    (limit,),
                )
            results = []
            for row in cursor.fetchall():
                results.append(
                    TaskExecutionRecord(
                        task_id=row["task_id"],
                        title=row["title"],
                        objective=row["objective"],
                        plan_id=row["plan_id"],
                        plan_version=row["plan_version"],
                        state=TaskState(row["state"]),
                        created_at=row["created_at"],
                        started_at=row["started_at"],
                        completed_at=row["completed_at"],
                        updated_at=row["updated_at"],
                        attempt_count=row["attempt_count"],
                        current_step_id=row["current_step_id"],
                        progress_percentage=row["progress_percentage"],
                        error_message=row["error_message"],
                        final_outcome=row["final_outcome"],
                        requires_approval=bool(row["requires_approval"]),
                        pending_approval_token=row["pending_approval_token"],
                        is_paused=bool(row["is_paused"]),
                        is_cancelled=bool(row["is_cancelled"]),
                        checkpoint_id=row["checkpoint_id"],
                        metadata=json.loads(row["metadata_json"] or "{}"),
                    )
                )
            return results
        finally:
            conn.close()

    def save_step(self, step: StepExecutionRecord) -> None:
        """Create or update a step record."""
        with self._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO execution_steps (
                            step_id, task_id, sequence, title, tool_name,
                            tool_input_json, state, attempt_count, max_retries,
                            started_at, completed_at, duration_seconds,
                            result_data_json, error_message, failure_type,
                            verification_passed, verification_details,
                            requires_approval, approval_token, approval_granted,
                            is_reversible, has_external_effects, metadata_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            step.step_id,
                            step.task_id,
                            step.sequence,
                            step.title,
                            step.tool_name,
                            json.dumps(redact_sensitive_data(step.tool_input)),
                            step.state.value,
                            step.attempt_count,
                            step.max_retries,
                            step.started_at,
                            step.completed_at,
                            step.duration_seconds,
                            json.dumps(step.result_data) if step.result_data is not None else None,
                            step.error_message,
                            step.failure_type.value,
                            1 if step.verification_passed else 0,
                            step.verification_details,
                            1 if step.requires_approval else 0,
                            step.approval_token,
                            1 if step.approval_granted else 0,
                            1 if step.is_reversible else 0,
                            1 if step.has_external_effects else 0,
                            json.dumps(redact_sensitive_data(step.metadata)),
                        ),
                    )
            finally:
                conn.close()

    def get_steps_for_task(self, task_id: str) -> List[StepExecutionRecord]:
        """Fetch all step records for a given task, ordered by sequence."""
        conn = self.db.get_connection()
        try:
            cursor = conn.execute(
                "SELECT * FROM execution_steps WHERE task_id = ? ORDER BY sequence ASC",
                (task_id,),
            )
            steps = []
            for row in cursor.fetchall():
                result_data = json.loads(row["result_data_json"]) if row["result_data_json"] else None
                steps.append(
                    StepExecutionRecord(
                        step_id=row["step_id"],
                        task_id=row["task_id"],
                        sequence=row["sequence"],
                        title=row["title"],
                        tool_name=row["tool_name"],
                        tool_input=json.loads(row["tool_input_json"] or "{}"),
                        state=StepExecutionState(row["state"]),
                        attempt_count=row["attempt_count"],
                        max_retries=row["max_retries"],
                        started_at=row["started_at"],
                        completed_at=row["completed_at"],
                        duration_seconds=row["duration_seconds"],
                        result_data=result_data,
                        error_message=row["error_message"],
                        failure_type=FailureType(row["failure_type"]),
                        verification_passed=bool(row["verification_passed"]),
                        verification_details=row["verification_details"] or "",
                        requires_approval=bool(row["requires_approval"]),
                        approval_token=row["approval_token"],
                        approval_granted=bool(row["approval_granted"]),
                        is_reversible=bool(row["is_reversible"]),
                        has_external_effects=bool(row["has_external_effects"]),
                        metadata=json.loads(row["metadata_json"] or "{}"),
                    )
                )
            return steps
        finally:
            conn.close()

    def save_checkpoint(self, checkpoint: ExecutionCheckpoint) -> None:
        """Persist an execution checkpoint transactionally."""
        with self._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO execution_checkpoints (
                            checkpoint_id, task_id, plan_id, plan_version,
                            task_state, last_confirmed_step_id,
                            completed_step_ids_json, pending_step_ids_json,
                            failed_step_ids_json, blocked_step_ids_json,
                            step_records_json, timestamp, recovery_metadata_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            checkpoint.checkpoint_id,
                            checkpoint.task_id,
                            checkpoint.plan_id,
                            checkpoint.plan_version,
                            checkpoint.task_state.value,
                            checkpoint.last_confirmed_step_id,
                            json.dumps(checkpoint.completed_step_ids),
                            json.dumps(checkpoint.pending_step_ids),
                            json.dumps(checkpoint.failed_step_ids),
                            json.dumps(checkpoint.blocked_step_ids),
                            json.dumps(redact_sensitive_data(checkpoint.step_records)),
                            checkpoint.timestamp,
                            json.dumps(checkpoint.recovery_metadata),
                        ),
                    )
            finally:
                conn.close()

    def get_latest_checkpoint(self, task_id: str) -> Optional[ExecutionCheckpoint]:
        """Fetch the most recent checkpoint for a task."""
        conn = self.db.get_connection()
        try:
            row = conn.execute(
                "SELECT * FROM execution_checkpoints WHERE task_id = ? ORDER BY timestamp DESC LIMIT 1",
                (task_id,),
            ).fetchone()
            if not row:
                return None
            return ExecutionCheckpoint(
                checkpoint_id=row["checkpoint_id"],
                task_id=row["task_id"],
                plan_id=row["plan_id"],
                plan_version=row["plan_version"],
                task_state=TaskState(row["task_state"]),
                last_confirmed_step_id=row["last_confirmed_step_id"],
                completed_step_ids=json.loads(row["completed_step_ids_json"] or "[]"),
                pending_step_ids=json.loads(row["pending_step_ids_json"] or "[]"),
                failed_step_ids=json.loads(row["failed_step_ids_json"] or "[]"),
                blocked_step_ids=json.loads(row["blocked_step_ids_json"] or "[]"),
                step_records=json.loads(row["step_records_json"] or "{}"),
                timestamp=row["timestamp"],
                recovery_metadata=json.loads(row["recovery_metadata_json"] or "{}"),
            )
        finally:
            conn.close()

    def save_approval_request(self, approval: ApprovalRequestRecord) -> None:
        """Persist an approval request record."""
        with self._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO execution_approvals (
                            token, task_id, step_id, plan_id, plan_version,
                            tool_name, tool_input_json, action_description,
                            risk_level, expected_consequence, created_at,
                            timeout_seconds, status, decision_timestamp,
                            decision_reason, used
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            approval.token,
                            approval.task_id,
                            approval.step_id,
                            approval.plan_id,
                            approval.plan_version,
                            approval.tool_name,
                            json.dumps(redact_sensitive_data(approval.tool_input)),
                            approval.action_description,
                            approval.risk_level,
                            approval.expected_consequence,
                            approval.created_at,
                            approval.timeout_seconds,
                            approval.status,
                            approval.decision_timestamp,
                            approval.decision_reason,
                            1 if approval.used else 0,
                        ),
                    )
            finally:
                conn.close()

    def get_approval_request(self, token: str) -> Optional[ApprovalRequestRecord]:
        """Fetch approval request by unique token."""
        conn = self.db.get_connection()
        try:
            row = conn.execute("SELECT * FROM execution_approvals WHERE token = ?", (token,)).fetchone()
            if not row:
                return None
            return ApprovalRequestRecord(
                token=row["token"],
                task_id=row["task_id"],
                step_id=row["step_id"],
                plan_id=row["plan_id"],
                plan_version=row["plan_version"],
                tool_name=row["tool_name"],
                tool_input=json.loads(row["tool_input_json"] or "{}"),
                action_description=row["action_description"],
                risk_level=row["risk_level"],
                expected_consequence=row["expected_consequence"],
                created_at=row["created_at"],
                timeout_seconds=row["timeout_seconds"],
                status=row["status"],
                decision_timestamp=row["decision_timestamp"],
                decision_reason=row["decision_reason"],
                used=bool(row["used"]),
            )
        finally:
            conn.close()

    def save_event(self, event: ExecutionEvent) -> None:
        """Persist an audit event."""
        with self._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO execution_events (
                            event_id, task_id, step_id, event_type,
                            timestamp, status, payload_json, correlation_id
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            event.event_id,
                            event.task_id,
                            event.step_id,
                            event.event_type.value,
                            event.timestamp,
                            event.status,
                            json.dumps(redact_sensitive_data(event.payload)),
                            event.correlation_id,
                        ),
                    )
            finally:
                conn.close()

    def get_events_for_task(self, task_id: str) -> List[ExecutionEvent]:
        """Fetch audit events for a task."""
        conn = self.db.get_connection()
        try:
            cursor = conn.execute(
                "SELECT * FROM execution_events WHERE task_id = ? ORDER BY timestamp ASC",
                (task_id,),
            )
            events = []
            for row in cursor.fetchall():
                events.append(
                    ExecutionEvent(
                        event_id=row["event_id"],
                        task_id=row["task_id"],
                        step_id=row["step_id"],
                        event_type=ExecutionEventType(row["event_type"]),
                        timestamp=row["timestamp"],
                        status=row["status"],
                        payload=json.loads(row["payload_json"] or "{}"),
                        correlation_id=row["correlation_id"],
                    )
                )
            return events
        finally:
            conn.close()
