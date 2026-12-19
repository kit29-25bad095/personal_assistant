"""Transactional SQLite persistence for Gate 6 remote tasks, receipts, idempotency & crash recovery."""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from jarvis.distributed.exceptions import RemoteTaskStateError, RemoteTaskValidationError
from jarvis.distributed.execution.models import (
    RemoteExecutionReceipt,
    RemoteTaskRequest,
    RemoteTaskState,
    validate_remote_task_transition,
)
from jarvis.distributed.identity.models import utc_now_iso
from jarvis.memory.database import DatabaseManager
from jarvis.security.secret_detection import redact_text

logger = logging.getLogger("jarvis.distributed.execution.repository")


class DistributedTaskRepository:
    """Thread-safe SQLite repository backing SQLite v7 remote task and idempotency tables."""

    def __init__(self, db: DatabaseManager, *, history_retention: int = 200) -> None:
        self.db = db
        self.history_retention = max(10, int(history_retention))
        self._lock = threading.RLock()

    @staticmethod
    def _scope_key(role: str, hub_id: str, worker_node_id: str, capability_id: str) -> str:
        return f"{role}:{hub_id}:{worker_node_id}:{capability_id.strip().lower()}"

    def create_task(
        self,
        *,
        request: RemoteTaskRequest,
        role: str,
        initial_state: RemoteTaskState,
        supports_cancellation: bool,
        is_idempotent: bool,
        has_external_effects: bool,
    ) -> None:
        if role not in ("HUB", "WORKER"):
            raise RemoteTaskValidationError(f"Invalid repository role '{role}'.")
        now = utc_now_iso()
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    existing = conn.execute(
                        "SELECT task_id FROM distributed_remote_tasks WHERE task_id = ?",
                        (request.task_id,),
                    ).fetchone()
                    if existing is not None:
                        raise RemoteTaskValidationError(f"Duplicate remote task_id '{request.task_id}'.")
                    conn.execute(
                        """
                        INSERT INTO distributed_remote_tasks (
                            task_id, role, hub_id, worker_node_id, operation_id,
                            capability_id, capability_version, args_digest, idempotency_key,
                            state, supports_cancellation, is_idempotent, has_external_effects,
                            created_at, updated_at, expires_at, correlation_id
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            request.task_id,
                            role,
                            request.hub_id,
                            request.worker_node_id,
                            request.operation_id,
                            request.capability_id,
                            request.capability_version,
                            request.args_digest,
                            request.idempotency_key,
                            initial_state.value,
                            1 if supports_cancellation else 0,
                            1 if is_idempotent else 0,
                            1 if has_external_effects else 0,
                            now,
                            now,
                            request.expires_at_utc,
                            request.correlation_id,
                        ),
                    )
            finally:
                conn.close()
        self.trim_history()

    def transition_task(
        self,
        task_id: str,
        target_state: RemoteTaskState,
        *,
        started_at: Optional[str] = None,
        completed_at: Optional[str] = None,
        duration_seconds: Optional[float] = None,
        receipt: Optional[RemoteExecutionReceipt] = None,
        error_code: Optional[str] = None,
        sanitized_error: Optional[str] = None,
        audit_event_id: Optional[str] = None,
        needs_reconciliation: Optional[bool] = None,
    ) -> RemoteTaskState:
        now = utc_now_iso()
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT * FROM distributed_remote_tasks WHERE task_id = ?",
                    (task_id,),
                ).fetchone()
                if row is None:
                    raise RemoteTaskStateError(f"Unknown remote task '{task_id}'.")
                cur_state = RemoteTaskState(row["state"])
                validate_remote_task_transition(cur_state, target_state, task_id=task_id)

                rec_json = row["receipt_json"]
                res_digest = row["result_digest"]
                if receipt is not None:
                    rec_json = json.dumps(receipt.to_wire_dict(), sort_keys=True, default=str)
                    res_digest = receipt.result_digest

                clean_err = (
                    redact_text(sanitized_error)[:300]
                    if sanitized_error is not None
                    else row["sanitized_error"]
                )
                conn.execute(
                    """
                    UPDATE distributed_remote_tasks
                    SET state = ?,
                        started_at = COALESCE(?, started_at),
                        completed_at = COALESCE(?, completed_at),
                        updated_at = ?,
                        duration_seconds = COALESCE(?, duration_seconds),
                        result_digest = ?,
                        receipt_json = ?,
                        error_code = COALESCE(?, error_code),
                        sanitized_error = ?,
                        audit_event_id = COALESCE(?, audit_event_id),
                        needs_reconciliation = COALESCE(?, needs_reconciliation)
                    WHERE task_id = ?
                    """,
                    (
                        target_state.value,
                        started_at,
                        completed_at,
                        now,
                        duration_seconds,
                        res_digest,
                        rec_json,
                        error_code,
                        clean_err,
                        audit_event_id,
                        (1 if needs_reconciliation else 0) if needs_reconciliation is not None else None,
                        task_id,
                    ),
                )
                conn.commit()
                return target_state
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()

    def save_idempotency_record(
        self,
        *,
        role: str,
        request: RemoteTaskRequest,
        receipt: RemoteExecutionReceipt,
        ttl_seconds: float = 3600.0,
    ) -> None:
        if not request.idempotency_key:
            return
        now = utc_now_iso()
        exp = (datetime.now(timezone.utc) + timedelta(seconds=max(60.0, ttl_seconds))).isoformat()
        scope = self._scope_key(role, request.hub_id, request.worker_node_id, request.capability_id)
        rec_json = json.dumps(receipt.to_wire_dict(), sort_keys=True, default=str)

        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO distributed_task_idempotency (
                            scope_key, idempotency_key, task_id, operation_id,
                            args_digest, final_state, receipt_json, created_at, expires_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            scope,
                            request.idempotency_key,
                            request.task_id,
                            request.operation_id,
                            request.args_digest,
                            receipt.final_state.value,
                            rec_json,
                            now,
                            exp,
                        ),
                    )
            finally:
                conn.close()

    def lookup_idempotency(
        self,
        *,
        role: str,
        hub_id: str,
        worker_node_id: str,
        capability_id: str,
        idempotency_key: str,
    ) -> Optional[Dict[str, Any]]:
        if not idempotency_key:
            return None
        scope = self._scope_key(role, hub_id, worker_node_id, capability_id)
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                row = conn.execute(
                    "SELECT * FROM distributed_task_idempotency WHERE scope_key = ? AND idempotency_key = ?",
                    (scope, idempotency_key),
                ).fetchone()
                if row is None:
                    return None
                d = dict(row)
                d["receipt"] = RemoteExecutionReceipt.from_wire_dict(json.loads(d["receipt_json"]))
                return d
            finally:
                conn.close()

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                row = conn.execute(
                    "SELECT * FROM distributed_remote_tasks WHERE task_id = ?",
                    (task_id,),
                ).fetchone()
                if row is None:
                    return None
                d = dict(row)
                if d.get("receipt_json") and d["receipt_json"] != "{}":
                    try:
                        d["receipt"] = RemoteExecutionReceipt.from_wire_dict(json.loads(d["receipt_json"]))
                    except Exception:
                        d["receipt"] = None
                else:
                    d["receipt"] = None
                return d
            finally:
                conn.close()

    def list_tasks(
        self,
        *,
        role: Optional[str] = None,
        state: Optional[RemoteTaskState] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if role:
            clauses.append("role = ?")
            params.append(role)
        if state is not None:
            clauses.append("state = ?")
            params.append(state.value)
        sql = "SELECT * FROM distributed_remote_tasks"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, min(int(limit), 200)))

        with self.db._lock:
            conn = self.db.get_connection()
            try:
                rows = conn.execute(sql, tuple(params)).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def recover_incomplete_on_startup(self, *, role: str) -> List[str]:
        """Mark interrupted in-flight tasks safely across crashes/restarts without blind retry."""
        now = utc_now_iso()
        recovered: List[str] = []
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                rows = conn.execute(
                    """
                    SELECT task_id, state FROM distributed_remote_tasks
                    WHERE role = ? AND state IN ('RECEIVED', 'VALIDATING', 'AUTHORIZED', 'QUEUED', 'RUNNING', 'CANCEL_REQUESTED')
                    """,
                    (role,),
                ).fetchall()
                for row in rows:
                    tid = row["task_id"]
                    st = row["state"]
                    if st in ("RUNNING", "CANCEL_REQUESTED", "AUTHORIZED", "QUEUED"):
                        conn.execute(
                            """
                            UPDATE distributed_remote_tasks
                            SET state = 'UNKNOWN_OUTCOME',
                                error_code = 'PROCESS_INTERRUPTED',
                                sanitized_error = 'Process restarted while remote task outcome was uncertain; reconcile before retry.',
                                needs_reconciliation = 1,
                                updated_at = ?
                            WHERE task_id = ?
                            """,
                            (now, tid),
                        )
                    else:
                        conn.execute(
                            """
                            UPDATE distributed_remote_tasks
                            SET state = 'FAILED',
                                error_code = 'INTERRUPTED_PRE_EXECUTION',
                                sanitized_error = 'Process restarted before remote task execution began.',
                                completed_at = ?,
                                updated_at = ?
                            WHERE task_id = ?
                            """,
                            (now, now, tid),
                        )
                    recovered.append(tid)
                conn.commit()
                return recovered
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()

    def trim_history(self) -> int:
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    total = conn.execute("SELECT COUNT(*) FROM distributed_remote_tasks").fetchone()[0]
                    excess = int(total) - self.history_retention
                    if excess <= 0:
                        return 0
                    cur = conn.execute(
                        """
                        DELETE FROM distributed_remote_tasks
                        WHERE task_id IN (
                            SELECT task_id FROM distributed_remote_tasks
                            WHERE state IN ('COMPLETED', 'FAILED', 'CANCELLED', 'TIMED_OUT', 'REJECTED')
                            ORDER BY created_at ASC
                            LIMIT ?
                        )
                        """,
                        (excess,),
                    )
                    return int(cur.rowcount)
            finally:
                conn.close()
