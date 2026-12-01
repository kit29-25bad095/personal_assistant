"""Durable SQLite persistence repository for monitors, alerts, deduplication, and events."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional

from jarvis.execution.execution_events import redact_sensitive_data
from jarvis.memory.database import DatabaseManager
from jarvis.monitoring.models import (
    AlertRecord,
    AlertSeverity,
    AlertState,
    ConditionOperator,
    MonitorDefinition,
    MonitorState,
    MonitorType,
)
from jarvis.monitoring.monitoring_events import MonitorEvent, MonitorEventType

logger = logging.getLogger("jarvis.monitoring.repository")


class MonitorRepository:
    """Thread-safe SQLite repository preserving WAL mode, parameterized SQL, and bounded retention."""

    SCHEMA_VERSION = 1

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self._lock = threading.Lock()
        self.init_monitoring_schema()

    def init_monitoring_schema(self) -> None:
        """Initialize monitoring tables inside the existing JARVIS SQLite database."""
        with self._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.executescript(
                        """
                        CREATE TABLE IF NOT EXISTS monitor_schema_meta (
                            version INTEGER PRIMARY KEY,
                            migrated_at REAL NOT NULL
                        );

                        CREATE TABLE IF NOT EXISTS monitors (
                            monitor_id TEXT PRIMARY KEY,
                            name TEXT NOT NULL,
                            description TEXT DEFAULT '',
                            monitor_type TEXT NOT NULL,
                            metric TEXT NOT NULL,
                            target TEXT DEFAULT '',
                            operator TEXT NOT NULL,
                            threshold REAL,
                            duration_seconds REAL DEFAULT 0.0,
                            sample_interval_seconds REAL DEFAULT 5.0,
                            hysteresis REAL DEFAULT 0.0,
                            severity TEXT NOT NULL DEFAULT 'MEDIUM',
                            cooldown_seconds REAL DEFAULT 300.0,
                            enabled INTEGER DEFAULT 1,
                            state TEXT NOT NULL DEFAULT 'ACTIVE',
                            notify_on_trigger INTEGER DEFAULT 1,
                            notify_on_recovery INTEGER DEFAULT 1,
                            voice_alert INTEGER DEFAULT 0,
                            quiet_hours_start TEXT,
                            quiet_hours_end TEXT,
                            opt_in_confirmed INTEGER DEFAULT 0,
                            action_policy TEXT DEFAULT 'ALERT_ONLY',
                            proposed_objective TEXT,
                            version INTEGER DEFAULT 1,
                            created_at REAL NOT NULL,
                            updated_at REAL NOT NULL,
                            last_trigger_at REAL,
                            last_observed_value TEXT,
                            last_status TEXT DEFAULT 'UNKNOWN',
                            metadata_json TEXT DEFAULT '{}'
                        );

                        CREATE INDEX IF NOT EXISTS idx_monitors_state
                            ON monitors(enabled, state, monitor_type);

                        CREATE TABLE IF NOT EXISTS monitor_alerts (
                            alert_id TEXT PRIMARY KEY,
                            monitor_id TEXT NOT NULL,
                            severity TEXT NOT NULL,
                            title TEXT NOT NULL,
                            description TEXT DEFAULT '',
                            observed_value TEXT DEFAULT '',
                            expected_condition TEXT DEFAULT '',
                            timestamp REAL NOT NULL,
                            status TEXT NOT NULL,
                            dedup_key TEXT NOT NULL,
                            is_recovered INTEGER DEFAULT 0,
                            recovered_at REAL,
                            related_task_id TEXT,
                            related_schedule_id TEXT,
                            acknowledged_at REAL,
                            dismissed_at REAL,
                            notification_count INTEGER DEFAULT 0,
                            ai_explanation TEXT,
                            ai_recommendation TEXT,
                            metadata_json TEXT DEFAULT '{}',
                            FOREIGN KEY(monitor_id) REFERENCES monitors(monitor_id) ON DELETE CASCADE
                        );

                        CREATE INDEX IF NOT EXISTS idx_alerts_status_time
                            ON monitor_alerts(status, timestamp DESC);
                        CREATE INDEX IF NOT EXISTS idx_alerts_dedup
                            ON monitor_alerts(dedup_key, status);

                        CREATE TABLE IF NOT EXISTS monitor_dedup_state (
                            dedup_key TEXT PRIMARY KEY,
                            monitor_id TEXT NOT NULL,
                            active_alert_id TEXT,
                            last_triggered_at REAL NOT NULL,
                            last_notified_at REAL,
                            resolved INTEGER DEFAULT 0,
                            updated_at REAL NOT NULL
                        );

                        CREATE TABLE IF NOT EXISTS monitor_events (
                            event_id TEXT PRIMARY KEY,
                            monitor_id TEXT NOT NULL,
                            alert_id TEXT,
                            event_type TEXT NOT NULL,
                            outcome TEXT DEFAULT 'INFO',
                            timestamp REAL NOT NULL,
                            metadata_json TEXT DEFAULT '{}'
                        );

                        CREATE INDEX IF NOT EXISTS idx_mon_events_lookup
                            ON monitor_events(monitor_id, timestamp DESC);
                        """
                    )
                    conn.execute(
                        "INSERT OR REPLACE INTO monitor_schema_meta (version, migrated_at) VALUES (?, ?)",
                        (self.SCHEMA_VERSION, time.time()),
                    )
            finally:
                conn.close()

    # -------------------------------------------------------------------------
    # Monitors CRUD (Atomic UPDATE vs INSERT)
    # -------------------------------------------------------------------------

    def save_monitor(self, mon: MonitorDefinition) -> None:
        with self._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    exists = conn.execute(
                        "SELECT 1 FROM monitors WHERE monitor_id = ?",
                        (mon.monitor_id,),
                    ).fetchone()
                    meta_json = json.dumps(redact_sensitive_data(mon.metadata))
                    if exists:
                        conn.execute(
                            """
                            UPDATE monitors SET
                                name = ?, description = ?, monitor_type = ?, metric = ?, target = ?,
                                operator = ?, threshold = ?, duration_seconds = ?, sample_interval_seconds = ?,
                                hysteresis = ?, severity = ?, cooldown_seconds = ?, enabled = ?, state = ?,
                                notify_on_trigger = ?, notify_on_recovery = ?, voice_alert = ?,
                                quiet_hours_start = ?, quiet_hours_end = ?, opt_in_confirmed = ?,
                                action_policy = ?, proposed_objective = ?, version = ?,
                                updated_at = ?, last_trigger_at = ?, last_observed_value = ?,
                                last_status = ?, metadata_json = ?
                            WHERE monitor_id = ?
                            """,
                            (
                                mon.name, mon.description, mon.monitor_type.value, mon.metric, mon.target,
                                mon.operator.value, mon.threshold, mon.duration_seconds, mon.sample_interval_seconds,
                                mon.hysteresis, mon.severity.value, mon.cooldown_seconds,
                                1 if mon.enabled else 0, mon.state.value,
                                1 if mon.notify_on_trigger else 0, 1 if mon.notify_on_recovery else 0,
                                1 if mon.voice_alert else 0, mon.quiet_hours_start, mon.quiet_hours_end,
                                1 if mon.opt_in_confirmed else 0, mon.action_policy, mon.proposed_objective,
                                mon.version, mon.updated_at, mon.last_trigger_at, mon.last_observed_value,
                                mon.last_status, meta_json, mon.monitor_id,
                            ),
                        )
                    else:
                        conn.execute(
                            """
                            INSERT INTO monitors (
                                monitor_id, name, description, monitor_type, metric, target,
                                operator, threshold, duration_seconds, sample_interval_seconds,
                                hysteresis, severity, cooldown_seconds, enabled, state,
                                notify_on_trigger, notify_on_recovery, voice_alert,
                                quiet_hours_start, quiet_hours_end, opt_in_confirmed,
                                action_policy, proposed_objective, version, created_at,
                                updated_at, last_trigger_at, last_observed_value,
                                last_status, metadata_json
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                mon.monitor_id, mon.name, mon.description, mon.monitor_type.value, mon.metric, mon.target,
                                mon.operator.value, mon.threshold, mon.duration_seconds, mon.sample_interval_seconds,
                                mon.hysteresis, mon.severity.value, mon.cooldown_seconds,
                                1 if mon.enabled else 0, mon.state.value,
                                1 if mon.notify_on_trigger else 0, 1 if mon.notify_on_recovery else 0,
                                1 if mon.voice_alert else 0, mon.quiet_hours_start, mon.quiet_hours_end,
                                1 if mon.opt_in_confirmed else 0, mon.action_policy, mon.proposed_objective,
                                mon.version, mon.created_at, mon.updated_at, mon.last_trigger_at,
                                mon.last_observed_value, mon.last_status, meta_json,
                            ),
                        )
            finally:
                conn.close()

    def get_monitor(self, monitor_id: str) -> Optional[MonitorDefinition]:
        conn = self.db.get_connection()
        try:
            row = conn.execute("SELECT * FROM monitors WHERE monitor_id = ?", (monitor_id,)).fetchone()
            return self._row_to_monitor(row) if row else None
        finally:
            conn.close()

    def list_monitors(
        self,
        enabled_only: bool = False,
        monitor_type: Optional[MonitorType] = None,
        limit: int = 100,
    ) -> List[MonitorDefinition]:
        conn = self.db.get_connection()
        try:
            clauses = []
            params: List[Any] = []
            if enabled_only:
                clauses.append("enabled = 1")
            if monitor_type is not None:
                clauses.append("monitor_type = ?")
                params.append(monitor_type.value)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            params.append(limit)
            cur = conn.execute(
                f"SELECT * FROM monitors {where} ORDER BY created_at DESC LIMIT ?",
                tuple(params),
            )
            return [self._row_to_monitor(r) for r in cur.fetchall()]
        finally:
            conn.close()

    def count_monitors(self) -> int:
        conn = self.db.get_connection()
        try:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM monitors").fetchone()
            return int(row["cnt"]) if row else 0
        finally:
            conn.close()

    def delete_monitor(self, monitor_id: str) -> bool:
        with self._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute("DELETE FROM monitor_dedup_state WHERE monitor_id = ?", (monitor_id,))
                    cur = conn.execute("DELETE FROM monitors WHERE monitor_id = ?", (monitor_id,))
                    return cur.rowcount > 0
            finally:
                conn.close()

    # -------------------------------------------------------------------------
    # Alerts & Bounded Retention
    # -------------------------------------------------------------------------

    def save_alert(self, alert: AlertRecord) -> None:
        with self._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    exists = conn.execute(
                        "SELECT 1 FROM monitor_alerts WHERE alert_id = ?",
                        (alert.alert_id,),
                    ).fetchone()
                    meta_json = json.dumps(redact_sensitive_data(alert.metadata))
                    if exists:
                        conn.execute(
                            """
                            UPDATE monitor_alerts SET
                                severity = ?, title = ?, description = ?, observed_value = ?,
                                expected_condition = ?, status = ?, is_recovered = ?, recovered_at = ?,
                                related_task_id = ?, related_schedule_id = ?, acknowledged_at = ?,
                                dismissed_at = ?, notification_count = ?, ai_explanation = ?,
                                ai_recommendation = ?, metadata_json = ?
                            WHERE alert_id = ?
                            """,
                            (
                                alert.severity.value, alert.title, alert.description, alert.observed_value,
                                alert.expected_condition, alert.status.value,
                                1 if alert.is_recovered else 0, alert.recovered_at,
                                alert.related_task_id, alert.related_schedule_id,
                                alert.acknowledged_at, alert.dismissed_at, alert.notification_count,
                                alert.ai_explanation, alert.ai_recommendation, meta_json, alert.alert_id,
                            ),
                        )
                    else:
                        conn.execute(
                            """
                            INSERT INTO monitor_alerts (
                                alert_id, monitor_id, severity, title, description,
                                observed_value, expected_condition, timestamp, status,
                                dedup_key, is_recovered, recovered_at, related_task_id,
                                related_schedule_id, acknowledged_at, dismissed_at,
                                notification_count, ai_explanation, ai_recommendation, metadata_json
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                alert.alert_id, alert.monitor_id, alert.severity.value, alert.title, alert.description,
                                alert.observed_value, alert.expected_condition, alert.timestamp, alert.status.value,
                                alert.dedup_key, 1 if alert.is_recovered else 0, alert.recovered_at,
                                alert.related_task_id, alert.related_schedule_id,
                                alert.acknowledged_at, alert.dismissed_at, alert.notification_count,
                                alert.ai_explanation, alert.ai_recommendation, meta_json,
                            ),
                        )
            finally:
                conn.close()

    def get_alert(self, alert_id: str) -> Optional[AlertRecord]:
        conn = self.db.get_connection()
        try:
            row = conn.execute("SELECT * FROM monitor_alerts WHERE alert_id = ?", (alert_id,)).fetchone()
            return self._row_to_alert(row) if row else None
        finally:
            conn.close()

    def list_alerts(
        self,
        monitor_id: Optional[str] = None,
        status: Optional[AlertState] = None,
        active_only: bool = False,
        limit: int = 100,
    ) -> List[AlertRecord]:
        conn = self.db.get_connection()
        try:
            clauses = []
            params: List[Any] = []
            if monitor_id:
                clauses.append("monitor_id = ?")
                params.append(monitor_id)
            if status is not None:
                clauses.append("status = ?")
                params.append(status.value)
            elif active_only:
                clauses.append("status NOT IN ('RESOLVED', 'DISMISSED')")
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            params.append(limit)
            cur = conn.execute(
                f"SELECT * FROM monitor_alerts {where} ORDER BY timestamp DESC LIMIT ?",
                tuple(params),
            )
            return [self._row_to_alert(r) for r in cur.fetchall()]
        finally:
            conn.close()

    def prune_old_alerts(self, max_keep: int = 500) -> int:
        """Delete oldest resolved/dismissed alerts beyond bounded retention limit."""
        with self._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    cur = conn.execute(
                        """
                        DELETE FROM monitor_alerts
                        WHERE status IN ('RESOLVED', 'DISMISSED')
                        AND alert_id NOT IN (
                            SELECT alert_id FROM monitor_alerts
                            ORDER BY timestamp DESC
                            LIMIT ?
                        )
                        """,
                        (max(10, max_keep),),
                    )
                    return cur.rowcount
            finally:
                conn.close()

    # -------------------------------------------------------------------------
    # Deduplication & Cooldown State Persistence
    # -------------------------------------------------------------------------

    def get_dedup_state(self, dedup_key: str) -> Optional[Dict[str, Any]]:
        conn = self.db.get_connection()
        try:
            row = conn.execute(
                "SELECT * FROM monitor_dedup_state WHERE dedup_key = ?",
                (dedup_key,),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def save_dedup_state(
        self,
        dedup_key: str,
        monitor_id: str,
        active_alert_id: Optional[str],
        last_triggered_at: float,
        last_notified_at: Optional[float],
        resolved: bool,
    ) -> None:
        now = time.time()
        with self._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO monitor_dedup_state (
                            dedup_key, monitor_id, active_alert_id,
                            last_triggered_at, last_notified_at, resolved, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(dedup_key) DO UPDATE SET
                            active_alert_id = excluded.active_alert_id,
                            last_triggered_at = excluded.last_triggered_at,
                            last_notified_at = COALESCE(excluded.last_notified_at, monitor_dedup_state.last_notified_at),
                            resolved = excluded.resolved,
                            updated_at = excluded.updated_at
                        """,
                        (
                            dedup_key, monitor_id, active_alert_id,
                            last_triggered_at, last_notified_at, 1 if resolved else 0, now,
                        ),
                    )
            finally:
                conn.close()

    def list_active_dedup_states(self) -> List[Dict[str, Any]]:
        conn = self.db.get_connection()
        try:
            cur = conn.execute("SELECT * FROM monitor_dedup_state WHERE resolved = 0")
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()

    # -------------------------------------------------------------------------
    # Events
    # -------------------------------------------------------------------------

    def save_event(self, event: MonitorEvent) -> None:
        with self._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO monitor_events (
                            event_id, monitor_id, alert_id, event_type,
                            outcome, timestamp, metadata_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            event.event_id, event.monitor_id, event.alert_id,
                            event.event_type.value, event.outcome, event.timestamp,
                            json.dumps(redact_sensitive_data(event.metadata)),
                        ),
                    )
            finally:
                conn.close()

    def list_events(self, monitor_id: Optional[str] = None, limit: int = 100) -> List[MonitorEvent]:
        conn = self.db.get_connection()
        try:
            if monitor_id:
                cur = conn.execute(
                    "SELECT * FROM monitor_events WHERE monitor_id = ? ORDER BY timestamp DESC LIMIT ?",
                    (monitor_id, limit),
                )
            else:
                cur = conn.execute(
                    "SELECT * FROM monitor_events ORDER BY timestamp DESC LIMIT ?",
                    (limit,),
                )
            return [
                MonitorEvent(
                    event_id=r["event_id"],
                    monitor_id=r["monitor_id"],
                    alert_id=r["alert_id"],
                    event_type=MonitorEventType(r["event_type"]),
                    outcome=r["outcome"],
                    timestamp=r["timestamp"],
                    metadata=json.loads(r["metadata_json"] or "{}"),
                )
                for r in cur.fetchall()
            ]
        finally:
            conn.close()

    # -------------------------------------------------------------------------
    # Mappers
    # -------------------------------------------------------------------------

    @staticmethod
    def _row_to_monitor(row: sqlite3.Row) -> MonitorDefinition:
        return MonitorDefinition(
            monitor_id=row["monitor_id"],
            name=row["name"],
            description=row["description"] or "",
            monitor_type=MonitorType(row["monitor_type"]),
            metric=row["metric"],
            target=row["target"] or "",
            operator=ConditionOperator(row["operator"]),
            threshold=row["threshold"],
            duration_seconds=float(row["duration_seconds"] or 0.0),
            sample_interval_seconds=float(row["sample_interval_seconds"] or 5.0),
            hysteresis=float(row["hysteresis"] or 0.0),
            severity=AlertSeverity(row["severity"] or "MEDIUM"),
            cooldown_seconds=float(row["cooldown_seconds"] or 300.0),
            enabled=bool(row["enabled"]),
            state=MonitorState(row["state"] or "ACTIVE"),
            notify_on_trigger=bool(row["notify_on_trigger"]),
            notify_on_recovery=bool(row["notify_on_recovery"]),
            voice_alert=bool(row["voice_alert"]),
            quiet_hours_start=row["quiet_hours_start"],
            quiet_hours_end=row["quiet_hours_end"],
            opt_in_confirmed=bool(row["opt_in_confirmed"]),
            action_policy=row["action_policy"] or "ALERT_ONLY",
            proposed_objective=row["proposed_objective"],
            version=int(row["version"] or 1),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            last_trigger_at=row["last_trigger_at"],
            last_observed_value=row["last_observed_value"],
            last_status=row["last_status"] or "UNKNOWN",
            metadata=json.loads(row["metadata_json"] or "{}"),
        )

    @staticmethod
    def _row_to_alert(row: sqlite3.Row) -> AlertRecord:
        return AlertRecord(
            alert_id=row["alert_id"],
            monitor_id=row["monitor_id"],
            severity=AlertSeverity(row["severity"]),
            title=row["title"],
            description=row["description"] or "",
            observed_value=row["observed_value"] or "",
            expected_condition=row["expected_condition"] or "",
            timestamp=float(row["timestamp"]),
            status=AlertState(row["status"]),
            dedup_key=row["dedup_key"],
            is_recovered=bool(row["is_recovered"]),
            recovered_at=row["recovered_at"],
            related_task_id=row["related_task_id"],
            related_schedule_id=row["related_schedule_id"],
            acknowledged_at=row["acknowledged_at"],
            dismissed_at=row["dismissed_at"],
            notification_count=int(row["notification_count"] or 0),
            ai_explanation=row["ai_explanation"],
            ai_recommendation=row["ai_recommendation"],
            metadata=json.loads(row["metadata_json"] or "{}"),
        )
