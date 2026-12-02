"""SQLite WAL persistence for integration state, scopes, metrics, and redacted audit events."""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from jarvis.integrations.credential_store import SENSITIVE_KEY_WORDS, redact_secrets_recursive
from jarvis.integrations.integration_events import IntegrationAuditEvent
from jarvis.integrations.models import (
    ErrorCategory,
    ExecutionMetrics,
    IntegrationState,
    IntegrationStatusRecord,
    utc_now_iso,
)
from jarvis.memory.database import DatabaseManager

logger = logging.getLogger("jarvis.integrations.repository")


def _strip_secret_keys(config: Dict[str, Any]) -> Dict[str, Any]:
    """Never persist credential keys into SQLite integration configuration JSON."""
    clean: Dict[str, Any] = {}
    for k, v in (config or {}).items():
        if any(w in str(k).lower() for w in SENSITIVE_KEY_WORDS):
            continue
        clean[k] = v
    return clean


class IntegrationRepository:
    """Thread-safe SQLite repository inside DatabaseManager for Phase T10 integration state."""

    SCHEMA_VERSION = 1

    def __init__(self, db: Optional[DatabaseManager] = None) -> None:
        self.db = db or DatabaseManager()
        self.init_schema()

    def init_schema(self) -> None:
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.executescript(
                        """
                        CREATE TABLE IF NOT EXISTS integration_schema_meta (
                            version INTEGER PRIMARY KEY,
                            updated_at TEXT NOT NULL
                        );

                        CREATE TABLE IF NOT EXISTS integrations (
                            integration_id TEXT PRIMARY KEY,
                            state TEXT NOT NULL,
                            enabled INTEGER NOT NULL DEFAULT 1,
                            config_json TEXT NOT NULL DEFAULT '{}',
                            granted_scopes_json TEXT NOT NULL DEFAULT '[]',
                            health_status TEXT NOT NULL DEFAULT 'UNKNOWN',
                            last_error TEXT NOT NULL DEFAULT '',
                            last_error_category TEXT NOT NULL DEFAULT 'NONE',
                            last_success_at TEXT,
                            last_failure_at TEXT,
                            last_health_check_at TEXT,
                            created_at TEXT NOT NULL,
                            updated_at TEXT NOT NULL
                        );

                        CREATE TABLE IF NOT EXISTS integration_metrics (
                            tool_name TEXT PRIMARY KEY,
                            integration_id TEXT NOT NULL,
                            total_calls INTEGER NOT NULL DEFAULT 0,
                            success_count INTEGER NOT NULL DEFAULT 0,
                            failure_count INTEGER NOT NULL DEFAULT 0,
                            unknown_outcome_count INTEGER NOT NULL DEFAULT 0,
                            total_duration_ms REAL NOT NULL DEFAULT 0.0,
                            last_error TEXT NOT NULL DEFAULT '',
                            last_executed_at TEXT
                        );

                        CREATE TABLE IF NOT EXISTS integration_audit_events (
                            event_id TEXT PRIMARY KEY,
                            timestamp REAL NOT NULL,
                            integration_id TEXT NOT NULL,
                            tool_id TEXT NOT NULL,
                            operation_category TEXT NOT NULL,
                            risk_level TEXT NOT NULL,
                            authorization_result TEXT NOT NULL,
                            execution_status TEXT NOT NULL,
                            duration_ms REAL NOT NULL,
                            error_category TEXT NOT NULL,
                            correlation_id TEXT NOT NULL,
                            details_json TEXT NOT NULL DEFAULT '{}'
                        );

                        CREATE INDEX IF NOT EXISTS idx_intg_audit_time
                            ON integration_audit_events(timestamp DESC);
                        CREATE INDEX IF NOT EXISTS idx_intg_audit_id
                            ON integration_audit_events(integration_id, timestamp DESC);
                        """
                    )
                    conn.execute(
                        "INSERT OR REPLACE INTO integration_schema_meta (version, updated_at) VALUES (?, ?)",
                        (self.SCHEMA_VERSION, utc_now_iso()),
                    )
            finally:
                conn.close()

    def save_status(self, status: IntegrationStatusRecord) -> None:
        now = utc_now_iso()
        status.updated_at = now
        safe_cfg = _strip_secret_keys(status.config)
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO integrations (
                            integration_id, state, enabled, config_json, granted_scopes_json,
                            health_status, last_error, last_error_category, last_success_at,
                            last_failure_at, last_health_check_at, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(integration_id) DO UPDATE SET
                            state = excluded.state,
                            enabled = excluded.enabled,
                            config_json = excluded.config_json,
                            granted_scopes_json = excluded.granted_scopes_json,
                            health_status = excluded.health_status,
                            last_error = excluded.last_error,
                            last_error_category = excluded.last_error_category,
                            last_success_at = excluded.last_success_at,
                            last_failure_at = excluded.last_failure_at,
                            last_health_check_at = excluded.last_health_check_at,
                            updated_at = excluded.updated_at
                        """,
                        (
                            status.integration_id,
                            status.state.value,
                            1 if status.enabled else 0,
                            json.dumps(safe_cfg, ensure_ascii=False),
                            json.dumps(sorted(set(status.granted_scopes)), ensure_ascii=False),
                            status.health_status,
                            redact_secrets_recursive(status.last_error)[:400],
                            status.last_error_category.value,
                            status.last_success_at,
                            status.last_failure_at,
                            status.last_health_check_at,
                            status.created_at or now,
                            now,
                        ),
                    )
            finally:
                conn.close()

    def get_status(self, integration_id: str) -> Optional[IntegrationStatusRecord]:
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                row = conn.execute(
                    "SELECT * FROM integrations WHERE integration_id = ?",
                    (integration_id,),
                ).fetchone()
                if not row:
                    return None
                return IntegrationStatusRecord(
                    integration_id=row["integration_id"],
                    state=IntegrationState(row["state"]),
                    enabled=bool(row["enabled"]),
                    config=json.loads(row["config_json"] or "{}"),
                    granted_scopes=json.loads(row["granted_scopes_json"] or "[]"),
                    health_status=row["health_status"],
                    last_error=row["last_error"],
                    last_error_category=ErrorCategory(row["last_error_category"]),
                    last_success_at=row["last_success_at"],
                    last_failure_at=row["last_failure_at"],
                    last_health_check_at=row["last_health_check_at"],
                    created_at=row["created_at"],
                    updated_at=row["updated_at"],
                )
            finally:
                conn.close()

    def list_statuses(self) -> List[IntegrationStatusRecord]:
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                rows = conn.execute("SELECT integration_id FROM integrations ORDER BY integration_id").fetchall()
            finally:
                conn.close()
        out = []
        for r in rows:
            st = self.get_status(r["integration_id"])
            if st:
                out.append(st)
        return out

    def delete_status(self, integration_id: str) -> bool:
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute("DELETE FROM integration_metrics WHERE integration_id = ?", (integration_id,))
                    cur = conn.execute("DELETE FROM integrations WHERE integration_id = ?", (integration_id,))
                    return cur.rowcount > 0
            finally:
                conn.close()

    def record_metric(
        self,
        *,
        tool_name: str,
        integration_id: str,
        success: bool,
        unknown_outcome: bool,
        duration_ms: float,
        last_error: str = "",
    ) -> None:
        now = utc_now_iso()
        safe_err = redact_secrets_recursive(last_error)[:300]
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO integration_metrics (
                            tool_name, integration_id, total_calls, success_count,
                            failure_count, unknown_outcome_count, total_duration_ms,
                            last_error, last_executed_at
                        ) VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(tool_name) DO UPDATE SET
                            total_calls = integration_metrics.total_calls + 1,
                            success_count = integration_metrics.success_count + excluded.success_count,
                            failure_count = integration_metrics.failure_count + excluded.failure_count,
                            unknown_outcome_count = integration_metrics.unknown_outcome_count + excluded.unknown_outcome_count,
                            total_duration_ms = integration_metrics.total_duration_ms + excluded.total_duration_ms,
                            last_error = CASE WHEN excluded.last_error != '' THEN excluded.last_error ELSE integration_metrics.last_error END,
                            last_executed_at = excluded.last_executed_at
                        """,
                        (
                            tool_name,
                            integration_id,
                            1 if success else 0,
                            0 if (success or unknown_outcome) else 1,
                            1 if unknown_outcome else 0,
                            float(duration_ms),
                            safe_err,
                            now,
                        ),
                    )
            finally:
                conn.close()

    def get_metrics(self, integration_id: Optional[str] = None) -> List[ExecutionMetrics]:
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                if integration_id:
                    rows = conn.execute(
                        "SELECT * FROM integration_metrics WHERE integration_id = ? ORDER BY tool_name",
                        (integration_id,),
                    ).fetchall()
                else:
                    rows = conn.execute("SELECT * FROM integration_metrics ORDER BY tool_name").fetchall()
                return [
                    ExecutionMetrics(
                        tool_name=r["tool_name"],
                        integration_id=r["integration_id"],
                        total_calls=int(r["total_calls"]),
                        success_count=int(r["success_count"]),
                        failure_count=int(r["failure_count"]),
                        unknown_outcome_count=int(r["unknown_outcome_count"]),
                        total_duration_ms=float(r["total_duration_ms"]),
                        last_error=r["last_error"],
                        last_executed_at=r["last_executed_at"],
                    )
                    for r in rows
                ]
            finally:
                conn.close()

    def save_audit_event(self, event: IntegrationAuditEvent) -> None:
        safe_details = redact_secrets_recursive(event.details)
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO integration_audit_events (
                            event_id, timestamp, integration_id, tool_id, operation_category,
                            risk_level, authorization_result, execution_status, duration_ms,
                            error_category, correlation_id, details_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            event.event_id,
                            float(event.timestamp),
                            event.integration_id,
                            event.tool_id,
                            event.operation_category,
                            event.risk_level,
                            event.authorization_result,
                            event.execution_status,
                            float(event.duration_ms),
                            event.error_category,
                            event.correlation_id,
                            json.dumps(safe_details, ensure_ascii=False)[:1000],
                        ),
                    )
            finally:
                conn.close()

    def list_audit_events(self, integration_id: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        bounded = max(1, min(int(limit), 500))
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                if integration_id:
                    rows = conn.execute(
                        "SELECT * FROM integration_audit_events WHERE integration_id = ? ORDER BY timestamp DESC LIMIT ?",
                        (integration_id, bounded),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM integration_audit_events ORDER BY timestamp DESC LIMIT ?",
                        (bounded,),
                    ).fetchall()
                return [
                    {
                        "event_id": r["event_id"],
                        "timestamp": r["timestamp"],
                        "integration_id": r["integration_id"],
                        "tool_id": r["tool_id"],
                        "operation_category": r["operation_category"],
                        "risk_level": r["risk_level"],
                        "authorization_result": r["authorization_result"],
                        "execution_status": r["execution_status"],
                        "duration_ms": r["duration_ms"],
                        "error_category": r["error_category"],
                        "correlation_id": r["correlation_id"],
                        "details": json.loads(r["details_json"] or "{}"),
                    }
                    for r in rows
                ]
            finally:
                conn.close()
