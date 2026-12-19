"""Thread-safe SQLite database manager for JARVIS."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("jarvis.memory.database")


class IncompatibleSchemaError(sqlite3.DatabaseError):
    """Raised when an existing database schema version exceeds supported application schema."""


class DatabaseManager:
    """Manages SQLite connection lifecycle, versioned migrations, backups, and thread safety."""

    SCHEMA_VERSION = 9

    def __init__(self, db_path: str | Path = "data/jarvis.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.init_schema()

    def get_connection(self) -> sqlite3.Connection:
        """Create and configure a thread-safe connection with WAL mode."""
        conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            timeout=15.0,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def init_schema(self) -> None:
        """Create tables, indexes, and schema tracking metadata."""
        with self._lock:
            conn = self.get_connection()
            try:
                with conn:
                    conn.executescript(
                        """
                        CREATE TABLE IF NOT EXISTS schema_meta (
                            version INTEGER PRIMARY KEY,
                            updated_at TEXT NOT NULL
                        );

                        CREATE TABLE IF NOT EXISTS conversations (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            session_id TEXT NOT NULL,
                            timestamp TEXT NOT NULL,
                            role TEXT NOT NULL, -- 'user', 'assistant', 'system'
                            content TEXT NOT NULL,
                            language TEXT DEFAULT 'en',
                            metadata_json TEXT DEFAULT '{}'
                        );

                        CREATE INDEX IF NOT EXISTS idx_conv_session 
                            ON conversations(session_id, id);

                        CREATE TABLE IF NOT EXISTS notes (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            title TEXT NOT NULL,
                            content TEXT NOT NULL,
                            category TEXT DEFAULT 'general',
                            tags TEXT DEFAULT '',
                            created_at TEXT NOT NULL,
                            updated_at TEXT NOT NULL
                        );

                        CREATE INDEX IF NOT EXISTS idx_notes_search 
                            ON notes(title, content, tags);

                        CREATE TABLE IF NOT EXISTS settings (
                            key TEXT PRIMARY KEY,
                            value TEXT NOT NULL,
                            updated_at TEXT NOT NULL
                        );

                        CREATE TABLE IF NOT EXISTS reminders (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            message TEXT NOT NULL,
                            remind_at TEXT NOT NULL,
                            status TEXT DEFAULT 'pending', -- 'pending', 'processing', 'completed', 'cancelled', 'failed'
                            created_at TEXT NOT NULL,
                            delivered_at TEXT
                        );

                        CREATE INDEX IF NOT EXISTS idx_reminders_due 
                            ON reminders(status, remind_at);

                        CREATE TABLE IF NOT EXISTS audit_log (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            timestamp TEXT NOT NULL,
                            action_type TEXT NOT NULL,
                            command TEXT NOT NULL,
                            status TEXT NOT NULL, -- 'executed', 'rejected', 'blocked', 'pending'
                            confirmed_by_user INTEGER DEFAULT 0,
                            details TEXT DEFAULT ''
                        );
                        """
                    )
                    # Ordered schema version compatibility check & migrations
                    existing_ver = self._read_schema_version_unlocked(conn)
                    if existing_ver is not None and existing_ver > self.SCHEMA_VERSION:
                        raise IncompatibleSchemaError(
                            f"Database schema version v{existing_ver} is newer than supported v{self.SCHEMA_VERSION}. "
                            "Upgrade application before opening this database."
                        )

                # Create automatic pre-upgrade backup before opening migration transaction
                current = existing_ver or 0
                if 0 < current < self.SCHEMA_VERSION and self.db_path.exists() and self.db_path.stat().st_size > 0:
                    try:
                        bdir = self.db_path.parent / "backups"
                        bdir.mkdir(parents=True, exist_ok=True)
                        pre_bak = bdir / f"pre_migrate_v{current}_to_v{self.SCHEMA_VERSION}.db"
                        dst_conn = sqlite3.connect(str(pre_bak), timeout=10.0)
                        try:
                            conn.backup(dst_conn)
                        finally:
                            dst_conn.close()
                    except Exception as exc:
                        logger.warning(f"Pre-migration backup note: {exc}")

                if current < self.SCHEMA_VERSION or existing_ver is None:
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        self._run_migrations_unlocked(conn, existing_ver)
                        conn.commit()
                    except Exception:
                        if conn.in_transaction:
                            conn.rollback()
                        raise
            except Exception as exc:
                logger.error(f"Failed to initialize SQLite schema: {exc}")
                raise
            finally:
                conn.close()

    def _read_schema_version_unlocked(self, conn: sqlite3.Connection) -> Optional[int]:
        row = conn.execute("SELECT MAX(version) AS ver FROM schema_meta").fetchone()
        if row and row["ver"] is not None:
            return int(row["ver"])
        return None

    def get_schema_version(self) -> int:
        """Return currently recorded schema version."""
        with self._lock:
            conn = self.get_connection()
            try:
                return self._read_schema_version_unlocked(conn) or 0
            finally:
                conn.close()

    def _run_migrations_unlocked(self, conn: sqlite3.Connection, existing_ver: Optional[int]) -> None:
        """Execute transactional ordered migrations while preserving existing user data."""
        current = existing_ver or 0
        now_iso = datetime.now(timezone.utc).isoformat()

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS migration_history (
                version INTEGER PRIMARY KEY,
                description TEXT NOT NULL,
                applied_at TEXT NOT NULL
            )
            """
        )

        if current < 2:
            cols = [row["name"] for row in conn.execute("PRAGMA table_info(reminders)").fetchall()]
            if "delivered_at" not in cols:
                conn.execute("ALTER TABLE reminders ADD COLUMN delivered_at TEXT")
            conn.execute(
                "INSERT OR IGNORE INTO migration_history (version, description, applied_at) VALUES (?, ?, ?)",
                (2, "Add reminders.delivered_at column", now_iso),
            )

        if current < 3:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS db_backup_meta (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    backup_path TEXT NOT NULL,
                    schema_version INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "INSERT OR IGNORE INTO migration_history (version, description, applied_at) VALUES (?, ?, ?)",
                (3, "Add versioned migration_history and db_backup_meta tracking", now_iso),
            )

        if current < 4:
            self._apply_v4_migration_unlocked(conn, now_iso)

        if current < 5:
            self._apply_v5_migration_unlocked(conn, now_iso)

        if current < 6:
            self._apply_v6_migration_unlocked(conn, now_iso)

        if current < 7:
            self._apply_v7_migration_unlocked(conn, now_iso)

        if current < 8:
            self._apply_v8_migration_unlocked(conn, now_iso)

        if current < 9:
            self._apply_v9_migration_unlocked(conn, now_iso)

        conn.execute(
            "INSERT OR REPLACE INTO schema_meta (version, updated_at) VALUES (?, ?)",
            (self.SCHEMA_VERSION, now_iso),
        )

    def _apply_v4_migration_unlocked(self, conn: sqlite3.Connection, now_iso: str) -> None:
        """Apply v3 -> v4 schema migration atomically for Gate 2 distributed tables."""
        statements = (
            """
            CREATE TABLE IF NOT EXISTS distributed_nodes (
                node_id TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('hub', 'worker')),
                hostname TEXT NOT NULL DEFAULT '',
                platform TEXT NOT NULL DEFAULT '',
                arch TEXT NOT NULL DEFAULT '',
                os_version TEXT NOT NULL DEFAULT '',
                app_version TEXT NOT NULL DEFAULT '1.0.0',
                protocol_version TEXT NOT NULL DEFAULT '1.0',
                min_protocol_version TEXT NOT NULL DEFAULT '1.0',
                max_protocol_version TEXT NOT NULL DEFAULT '1.0',
                schema_version INTEGER NOT NULL DEFAULT 4 CHECK(schema_version >= 1),
                registration_state TEXT NOT NULL CHECK(
                    registration_state IN ('UNREGISTERED', 'PENDING', 'REGISTERED', 'REMOVED')
                ),
                trust_state TEXT NOT NULL CHECK(
                    trust_state IN ('UNTRUSTED', 'PAIRING_PENDING', 'TRUSTED', 'DEGRADED', 'INCOMPATIBLE', 'REVOKED')
                ),
                connection_state TEXT NOT NULL DEFAULT 'OFFLINE' CHECK(
                    connection_state IN ('ONLINE', 'DEGRADED', 'OFFLINE', 'UNTRUSTED', 'REVOKED', 'INCOMPATIBLE')
                ),
                capabilities_hash TEXT NOT NULL DEFAULT '',
                metadata_json TEXT NOT NULL DEFAULT '{}',
                last_seen_at TEXT,
                registered_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                revoked_at TEXT,
                revoked_by TEXT NOT NULL DEFAULT '',
                revocation_reason TEXT NOT NULL DEFAULT ''
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_dist_nodes_trust ON distributed_nodes(trust_state, connection_state)",
            "CREATE INDEX IF NOT EXISTS idx_dist_nodes_role ON distributed_nodes(role, registration_state)",
            """
            CREATE TABLE IF NOT EXISTS node_capabilities (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                node_id TEXT NOT NULL REFERENCES distributed_nodes(node_id) ON DELETE CASCADE,
                capability_name TEXT NOT NULL,
                capability_version TEXT NOT NULL DEFAULT '1.0.0',
                risk_tier TEXT NOT NULL CHECK(
                    risk_tier IN ('READ_ONLY', 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL')
                ),
                requires_local_approval INTEGER NOT NULL DEFAULT 1 CHECK(requires_local_approval IN (0, 1)),
                platform_constraints_json TEXT NOT NULL DEFAULT '{}',
                description TEXT NOT NULL DEFAULT '',
                declared_at TEXT NOT NULL,
                UNIQUE(node_id, capability_name)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_node_caps_node ON node_capabilities(node_id)",
            "CREATE INDEX IF NOT EXISTS idx_node_caps_name ON node_capabilities(capability_name)",
            """
            CREATE TABLE IF NOT EXISTS node_credentials_metadata (
                cred_id TEXT PRIMARY KEY,
                node_id TEXT NOT NULL REFERENCES distributed_nodes(node_id) ON DELETE CASCADE,
                credential_kind TEXT NOT NULL,
                credential_target TEXT NOT NULL UNIQUE,
                backend_name TEXT NOT NULL,
                fingerprint_sha256 TEXT NOT NULL DEFAULT '',
                issued_at TEXT NOT NULL,
                expires_at TEXT,
                revoked INTEGER NOT NULL DEFAULT 0 CHECK(revoked IN (0, 1)),
                revoked_at TEXT
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_node_creds_node ON node_credentials_metadata(node_id, revoked)",
        )
        for stmt in statements:
            conn.execute(stmt)
        conn.execute(
            "INSERT OR IGNORE INTO migration_history (version, description, applied_at) VALUES (?, ?, ?)",
            (4, "Add Gate 2 distributed device identity, capability, and credential metadata tables", now_iso),
        )

    def _apply_v5_migration_unlocked(self, conn: sqlite3.Connection, now_iso: str) -> None:
        """Apply v4 -> v5 schema migration atomically for Gate 4 pairing_sessions persistence."""
        statements = (
            """
            CREATE TABLE IF NOT EXISTS pairing_sessions (
                session_id TEXT PRIMARY KEY,
                hub_id TEXT NOT NULL,
                candidate_node_id TEXT NOT NULL,
                candidate_display_name TEXT NOT NULL DEFAULT '',
                requested_role TEXT NOT NULL DEFAULT 'worker' CHECK(requested_role IN ('worker')),
                candidate_pubkey_b64 TEXT NOT NULL DEFAULT '',
                candidate_pubkey_fingerprint TEXT NOT NULL DEFAULT '',
                requested_capabilities_json TEXT NOT NULL DEFAULT '[]',
                bootstrap_code_hash TEXT NOT NULL,
                bootstrap_salt TEXT NOT NULL,
                sas_verification_code TEXT NOT NULL DEFAULT '',
                challenge_id TEXT NOT NULL DEFAULT '',
                challenge_hash TEXT NOT NULL DEFAULT '',
                state TEXT NOT NULL CHECK(
                    state IN (
                        'CREATED',
                        'CHALLENGE_ISSUED',
                        'RESPONSE_VERIFIED',
                        'AWAITING_APPROVAL',
                        'APPROVED',
                        'REJECTED',
                        'EXPIRED',
                        'CANCELLED',
                        'FAILED'
                    )
                ),
                attempt_count INTEGER NOT NULL DEFAULT 0 CHECK(attempt_count >= 0),
                max_attempts INTEGER NOT NULL DEFAULT 5 CHECK(max_attempts >= 1),
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                approval_ref TEXT NOT NULL DEFAULT '',
                approved_by TEXT NOT NULL DEFAULT '',
                approved_at TEXT,
                termination_reason TEXT NOT NULL DEFAULT '',
                terminated_by TEXT NOT NULL DEFAULT ''
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_pairing_state_exp ON pairing_sessions(state, expires_at)",
            "CREATE INDEX IF NOT EXISTS idx_pairing_candidate ON pairing_sessions(candidate_node_id, state)",
        )
        for stmt in statements:
            conn.execute(stmt)
        conn.execute(
            "INSERT OR IGNORE INTO migration_history (version, description, applied_at) VALUES (?, ?, ?)",
            (5, "Add Gate 4 pairing_sessions table with strict state and attempt bounds", now_iso),
        )

    def _apply_v6_migration_unlocked(self, conn: sqlite3.Connection, now_iso: str) -> None:
        """Apply v5 -> v6 schema migration atomically for Gate 5 authorization, leases, EmergencyStop & audit."""
        statements = (
            """
            CREATE TABLE IF NOT EXISTS distributed_emergency_stop_state (
                hub_id TEXT PRIMARY KEY,
                generation INTEGER NOT NULL DEFAULT 1 CHECK(generation >= 1),
                state TEXT NOT NULL CHECK(state IN ('CLEAR', 'STOPPED')),
                reason TEXT NOT NULL DEFAULT '',
                activated_by TEXT NOT NULL DEFAULT '',
                activated_at TEXT,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS distributed_auth_tokens (
                token_id TEXT PRIMARY KEY,
                t11_approval_ref TEXT NOT NULL DEFAULT '',
                hub_id TEXT NOT NULL,
                worker_node_id TEXT NOT NULL,
                worker_cert_fingerprint TEXT NOT NULL,
                operation_id TEXT NOT NULL,
                operation_type TEXT NOT NULL,
                approved_capability TEXT NOT NULL,
                resource_scope TEXT NOT NULL,
                args_digest TEXT NOT NULL,
                risk_level TEXT NOT NULL CHECK(
                    risk_level IN ('READ_ONLY', 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL')
                ),
                issuing_authority TEXT NOT NULL,
                emergency_stop_generation INTEGER NOT NULL CHECK(emergency_stop_generation >= 1),
                signature_digest_sha256 TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                max_uses INTEGER NOT NULL DEFAULT 1 CHECK(max_uses >= 1),
                use_count INTEGER NOT NULL DEFAULT 0 CHECK(use_count >= 0),
                status TEXT NOT NULL CHECK(status IN ('ACTIVE', 'CONSUMED', 'REVOKED', 'EXPIRED')),
                revoked_reason TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_dist_tokens_worker_status ON distributed_auth_tokens(worker_node_id, status)",
            "CREATE INDEX IF NOT EXISTS idx_dist_tokens_op ON distributed_auth_tokens(operation_id)",
            """
            CREATE TABLE IF NOT EXISTS worker_leases (
                worker_node_id TEXT PRIMARY KEY REFERENCES distributed_nodes(node_id) ON DELETE CASCADE,
                hub_id TEXT NOT NULL,
                lease_id TEXT NOT NULL UNIQUE,
                lease_version INTEGER NOT NULL DEFAULT 1 CHECK(lease_version >= 1),
                emergency_stop_generation INTEGER NOT NULL DEFAULT 1 CHECK(emergency_stop_generation >= 1),
                emergency_stop_state TEXT NOT NULL CHECK(emergency_stop_state IN ('CLEAR', 'STOPPED')),
                issued_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                last_ack_at TEXT,
                revoked INTEGER NOT NULL DEFAULT 0 CHECK(revoked IN (0, 1))
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS distributed_audit_chain (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL UNIQUE,
                timestamp_utc TEXT NOT NULL,
                hub_id TEXT NOT NULL,
                node_id TEXT NOT NULL DEFAULT '',
                operation_id TEXT NOT NULL DEFAULT '',
                event_type TEXT NOT NULL,
                decision TEXT NOT NULL,
                reason_code TEXT NOT NULL DEFAULT '',
                details TEXT NOT NULL DEFAULT '',
                correlation_id TEXT NOT NULL,
                prev_hash TEXT NOT NULL,
                entry_hash TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_dist_audit_node_seq ON distributed_audit_chain(node_id, seq DESC)",
            "CREATE INDEX IF NOT EXISTS idx_dist_audit_type_seq ON distributed_audit_chain(event_type, seq DESC)",
        )
        for stmt in statements:
            conn.execute(stmt)
        conn.execute(
            "INSERT OR IGNORE INTO migration_history (version, description, applied_at) VALUES (?, ?, ?)",
            (6, "Add Gate 5 distributed authorization, lease, EmergencyStop & audit tables", now_iso),
        )

    def _apply_v7_migration_unlocked(self, conn: sqlite3.Connection, now_iso: str) -> None:
        """Apply v6 -> v7 schema migration atomically for Gate 6 remote execution tasks & idempotency."""
        statements = (
            """
            CREATE TABLE IF NOT EXISTS distributed_remote_tasks (
                task_id TEXT PRIMARY KEY,
                role TEXT NOT NULL CHECK(role IN ('HUB', 'WORKER')),
                hub_id TEXT NOT NULL,
                worker_node_id TEXT NOT NULL,
                operation_id TEXT NOT NULL,
                capability_id TEXT NOT NULL,
                capability_version TEXT NOT NULL DEFAULT '1.0.0',
                args_digest TEXT NOT NULL,
                idempotency_key TEXT NOT NULL DEFAULT '',
                state TEXT NOT NULL CHECK(
                    state IN (
                        'CREATED',
                        'RECEIVED',
                        'VALIDATING',
                        'AUTHORIZED',
                        'QUEUED',
                        'RUNNING',
                        'COMPLETED',
                        'FAILED',
                        'CANCEL_REQUESTED',
                        'CANCELLED',
                        'TIMED_OUT',
                        'UNKNOWN_OUTCOME',
                        'REJECTED'
                    )
                ),
                supports_cancellation INTEGER NOT NULL DEFAULT 0 CHECK(supports_cancellation IN (0, 1)),
                is_idempotent INTEGER NOT NULL DEFAULT 1 CHECK(is_idempotent IN (0, 1)),
                has_external_effects INTEGER NOT NULL DEFAULT 0 CHECK(has_external_effects IN (0, 1)),
                created_at TEXT NOT NULL,
                started_at TEXT,
                completed_at TEXT,
                updated_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                duration_seconds REAL NOT NULL DEFAULT 0.0,
                result_digest TEXT NOT NULL DEFAULT '',
                receipt_json TEXT NOT NULL DEFAULT '{}',
                error_code TEXT NOT NULL DEFAULT '',
                sanitized_error TEXT NOT NULL DEFAULT '',
                audit_event_id TEXT NOT NULL DEFAULT '',
                correlation_id TEXT NOT NULL DEFAULT '',
                needs_reconciliation INTEGER NOT NULL DEFAULT 0 CHECK(needs_reconciliation IN (0, 1))
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_remote_tasks_role_state ON distributed_remote_tasks(role, state, updated_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_remote_tasks_worker ON distributed_remote_tasks(worker_node_id, created_at DESC)",
            """
            CREATE TABLE IF NOT EXISTS distributed_task_idempotency (
                scope_key TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                task_id TEXT NOT NULL,
                operation_id TEXT NOT NULL,
                args_digest TEXT NOT NULL,
                final_state TEXT NOT NULL,
                receipt_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                PRIMARY KEY (scope_key, idempotency_key)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_remote_idem_exp ON distributed_task_idempotency(expires_at)",
        )
        for stmt in statements:
            conn.execute(stmt)
        conn.execute(
            "INSERT OR IGNORE INTO migration_history (version, description, applied_at) VALUES (?, ?, ?)",
            (7, "Add Gate 6 distributed_remote_tasks and distributed_task_idempotency tables", now_iso),
        )

    def _apply_v8_migration_unlocked(self, conn: sqlite3.Connection, now_iso: str) -> None:
        """Apply v7 -> v8 schema migration atomically for Gate 7 selective distributed synchronization."""
        statements = (
            """
            CREATE TABLE IF NOT EXISTS distributed_sync_policy (
                policy_id TEXT PRIMARY KEY,
                device_id TEXT NOT NULL UNIQUE,
                policy_version INTEGER NOT NULL DEFAULT 1 CHECK(policy_version >= 1),
                enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0, 1)),
                default_deny INTEGER NOT NULL DEFAULT 1 CHECK(default_deny IN (0, 1)),
                allowed_categories_json TEXT NOT NULL DEFAULT '[]',
                excluded_record_ids_json TEXT NOT NULL DEFAULT '[]',
                revoked INTEGER NOT NULL DEFAULT 0 CHECK(revoked IN (0, 1)),
                revocation_reason TEXT NOT NULL DEFAULT '',
                updated_by TEXT NOT NULL DEFAULT 'hub_user',
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS distributed_sync_records (
                record_id TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('HUB', 'WORKER')),
                category TEXT NOT NULL CHECK(
                    category IN (
                        'APPROVED_PREFERENCES',
                        'APPROVED_CONFIGURATION',
                        'REMINDER_METADATA',
                        'TASK_METADATA',
                        'APPROVED_MEMORY',
                        'SYNC_METADATA'
                    )
                ),
                source_device_id TEXT NOT NULL,
                version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
                base_version INTEGER NOT NULL DEFAULT 0 CHECK(base_version >= 0),
                schema_version INTEGER NOT NULL DEFAULT 1 CHECK(schema_version >= 1),
                change_seq INTEGER NOT NULL CHECK(change_seq >= 1),
                content_digest TEXT NOT NULL,
                sync_eligible INTEGER NOT NULL DEFAULT 0 CHECK(sync_eligible IN (0, 1)),
                consent_granted INTEGER NOT NULL DEFAULT 0 CHECK(consent_granted IN (0, 1)),
                local_only INTEGER NOT NULL DEFAULT 1 CHECK(local_only IN (0, 1)),
                local_dirty INTEGER NOT NULL DEFAULT 0 CHECK(local_dirty IN (0, 1)),
                deleted INTEGER NOT NULL DEFAULT 0 CHECK(deleted IN (0, 1)),
                revoked INTEGER NOT NULL DEFAULT 0 CHECK(revoked IN (0, 1)),
                payload_json TEXT NOT NULL DEFAULT '{}',
                integrity_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (role, record_id)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_sync_rec_seq ON distributed_sync_records(role, change_seq ASC)",
            "CREATE INDEX IF NOT EXISTS idx_sync_rec_cat ON distributed_sync_records(role, category, sync_eligible)",
            """
            CREATE TABLE IF NOT EXISTS distributed_sync_cursors (
                role TEXT NOT NULL CHECK(role IN ('HUB', 'WORKER')),
                peer_device_id TEXT NOT NULL,
                category TEXT NOT NULL,
                last_acked_seq INTEGER NOT NULL DEFAULT 0 CHECK(last_acked_seq >= 0),
                last_batch_id TEXT NOT NULL DEFAULT '',
                sync_state TEXT NOT NULL DEFAULT 'IDLE',
                retry_count INTEGER NOT NULL DEFAULT 0 CHECK(retry_count >= 0),
                last_error TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (role, peer_device_id, category)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS distributed_sync_acknowledgements (
                ack_id TEXT PRIMARY KEY,
                role TEXT NOT NULL CHECK(role IN ('HUB', 'WORKER')),
                batch_id TEXT NOT NULL,
                peer_device_id TEXT NOT NULL,
                cursor_seq INTEGER NOT NULL DEFAULT 0 CHECK(cursor_seq >= 0),
                record_ids_json TEXT NOT NULL DEFAULT '[]',
                applied_count INTEGER NOT NULL DEFAULT 0 CHECK(applied_count >= 0),
                rejected_count INTEGER NOT NULL DEFAULT 0 CHECK(rejected_count >= 0),
                conflict_count INTEGER NOT NULL DEFAULT 0 CHECK(conflict_count >= 0),
                acked_at TEXT NOT NULL,
                UNIQUE(role, batch_id, peer_device_id)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS distributed_sync_conflicts (
                conflict_id TEXT PRIMARY KEY,
                role TEXT NOT NULL CHECK(role IN ('HUB', 'WORKER')),
                record_id TEXT NOT NULL,
                category TEXT NOT NULL,
                conflict_reason TEXT NOT NULL,
                local_record_json TEXT NOT NULL DEFAULT '{}',
                remote_record_json TEXT NOT NULL DEFAULT '{}',
                resolution_strategy TEXT NOT NULL DEFAULT 'MANUAL_REVIEW',
                status TEXT NOT NULL CHECK(
                    status IN ('PENDING_USER_REVIEW', 'RESOLVED_HUB_WINS', 'RESOLVED_WORKER_WINS', 'DISMISSED')
                ),
                detected_at TEXT NOT NULL,
                resolved_at TEXT,
                resolved_by TEXT NOT NULL DEFAULT ''
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_sync_conf_status ON distributed_sync_conflicts(role, status, detected_at DESC)",
            """
            CREATE TABLE IF NOT EXISTS distributed_sync_history (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                role TEXT NOT NULL CHECK(role IN ('HUB', 'WORKER')),
                batch_id TEXT NOT NULL DEFAULT '',
                peer_device_id TEXT NOT NULL DEFAULT '',
                operation TEXT NOT NULL,
                status TEXT NOT NULL,
                details TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_sync_hist_peer ON distributed_sync_history(role, peer_device_id, seq DESC)",
        )
        for stmt in statements:
            conn.execute(stmt)
        conn.execute(
            "INSERT OR IGNORE INTO migration_history (version, description, applied_at) VALUES (?, ?, ?)",
            (8, "Add Gate 7 selective distributed synchronization tables", now_iso),
        )

    def _apply_v9_migration_unlocked(self, conn: sqlite3.Connection, now_iso: str) -> None:
        """Apply v8 -> v9 schema migration atomically for Gate 8 distributed scheduling tables."""
        statements = (
            """
            CREATE TABLE IF NOT EXISTS distributed_schedules (
                schedule_id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                hub_id TEXT NOT NULL,
                target_worker_id TEXT NOT NULL,
                capability_id TEXT NOT NULL,
                capability_version TEXT NOT NULL DEFAULT '1.0.0',
                arguments_json TEXT NOT NULL DEFAULT '{}',
                args_digest TEXT NOT NULL,
                resource TEXT NOT NULL DEFAULT '*',
                schedule_type TEXT NOT NULL CHECK(schedule_type IN ('ONE_TIME', 'RECURRING')),
                recurrence_json TEXT,
                timezone_name TEXT NOT NULL DEFAULT 'UTC',
                windows_timezone TEXT,
                scheduled_for_utc REAL NOT NULL,
                next_run_utc REAL,
                expires_at_utc REAL,
                execution_limit INTEGER,
                misfire_policy TEXT NOT NULL DEFAULT 'SKIP' CHECK(misfire_policy IN ('SKIP', 'RUN_ONCE', 'EXPIRE')),
                retry_policy_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL CHECK(
                    status IN (
                        'SCHEDULED', 'DUE', 'DISPATCHING', 'RUNNING',
                        'COMPLETED', 'FAILED', 'PAUSED', 'CANCELLED', 'EXPIRED', 'UNKNOWN_OUTCOME'
                    )
                ),
                requires_approval INTEGER NOT NULL DEFAULT 0 CHECK(requires_approval IN (0, 1)),
                declared_risk TEXT NOT NULL DEFAULT 'LOW',
                requested_by TEXT NOT NULL DEFAULT 'hub_user',
                requested_by_ai INTEGER NOT NULL DEFAULT 0 CHECK(requested_by_ai IN (0, 1)),
                version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
                execution_count INTEGER NOT NULL DEFAULT 0 CHECK(execution_count >= 0),
                missed_count INTEGER NOT NULL DEFAULT 0 CHECK(missed_count >= 0),
                failure_count INTEGER NOT NULL DEFAULT 0 CHECK(failure_count >= 0),
                last_run_utc REAL,
                last_occurrence_id TEXT,
                last_remote_task_id TEXT,
                last_error TEXT,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_dist_sched_due ON distributed_schedules(status, next_run_utc)",
            "CREATE INDEX IF NOT EXISTS idx_dist_sched_worker ON distributed_schedules(target_worker_id, status)",
            """
            CREATE TABLE IF NOT EXISTS distributed_schedule_occurrences (
                occurrence_id TEXT PRIMARY KEY,
                schedule_id TEXT NOT NULL REFERENCES distributed_schedules(schedule_id) ON DELETE CASCADE,
                schedule_version INTEGER NOT NULL DEFAULT 1,
                hub_id TEXT NOT NULL,
                target_worker_id TEXT NOT NULL,
                capability_id TEXT NOT NULL,
                arguments_json TEXT NOT NULL DEFAULT '{}',
                args_digest TEXT NOT NULL,
                idempotency_key TEXT NOT NULL UNIQUE,
                scheduled_for_utc REAL NOT NULL,
                scheduled_local_iso TEXT NOT NULL,
                timezone_name TEXT NOT NULL DEFAULT 'UTC',
                status TEXT NOT NULL CHECK(
                    status IN (
                        'NOT_DISPATCHED', 'DISPATCH_PENDING', 'RECEIPT_RECEIVED',
                        'RUNNING', 'COMPLETED', 'FAILED', 'CANCELLED',
                        'EXPIRED', 'SKIPPED', 'UNKNOWN_OUTCOME'
                    )
                ),
                attempt_count INTEGER NOT NULL DEFAULT 0 CHECK(attempt_count >= 0),
                max_retries INTEGER NOT NULL DEFAULT 2 CHECK(max_retries >= 0),
                is_misfire INTEGER NOT NULL DEFAULT 0 CHECK(is_misfire IN (0, 1)),
                misfire_policy_applied TEXT NOT NULL DEFAULT '',
                remote_task_id TEXT,
                operation_id TEXT,
                approval_token_id TEXT,
                dispatched_at_utc REAL,
                receipt_received_at_utc REAL,
                completed_at_utc REAL,
                error_code TEXT NOT NULL DEFAULT '',
                error_message TEXT NOT NULL DEFAULT '',
                outcome_summary TEXT NOT NULL DEFAULT '',
                needs_reconciliation INTEGER NOT NULL DEFAULT 0 CHECK(needs_reconciliation IN (0, 1)),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_dist_occ_sched ON distributed_schedule_occurrences(schedule_id, scheduled_for_utc DESC)",
            "CREATE INDEX IF NOT EXISTS idx_dist_occ_reconcile ON distributed_schedule_occurrences(needs_reconciliation, status)",
            """
            CREATE TABLE IF NOT EXISTS distributed_schedule_dispatch_attempts (
                attempt_id TEXT PRIMARY KEY,
                occurrence_id TEXT NOT NULL REFERENCES distributed_schedule_occurrences(occurrence_id) ON DELETE CASCADE,
                schedule_id TEXT NOT NULL REFERENCES distributed_schedules(schedule_id) ON DELETE CASCADE,
                attempt_no INTEGER NOT NULL CHECK(attempt_no >= 1),
                remote_task_id TEXT NOT NULL,
                target_worker_id TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                status TEXT NOT NULL,
                error_code TEXT NOT NULL DEFAULT '',
                error_message TEXT NOT NULL DEFAULT '',
                dispatched_at_utc TEXT NOT NULL,
                finished_at_utc TEXT
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_dist_attempt_occ ON distributed_schedule_dispatch_attempts(occurrence_id, attempt_no)",
            """
            CREATE TABLE IF NOT EXISTS distributed_schedule_history (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                schedule_id TEXT NOT NULL REFERENCES distributed_schedules(schedule_id) ON DELETE CASCADE,
                occurrence_id TEXT NOT NULL DEFAULT '',
                event_type TEXT NOT NULL,
                actor TEXT NOT NULL DEFAULT 'hub',
                outcome TEXT NOT NULL DEFAULT '',
                details TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_dist_sched_hist ON distributed_schedule_history(schedule_id, seq DESC)",
        )
        for stmt in statements:
            conn.execute(stmt)
        conn.execute(
            "INSERT OR IGNORE INTO migration_history (version, description, applied_at) VALUES (?, ?, ?)",
            (9, "Add Gate 8 distributed scheduling and multi-device coordination tables", now_iso),
        )

    @staticmethod
    def _sha256_file(path: Path) -> str:
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def backup_with_metadata(
        self,
        backup_dir: str | Path,
        *,
        app_version: str = "1.0.0",
        tag: str = "manual",
    ) -> Tuple[Path, Path]:
        """Create an online SQLite backup alongside a verifiable JSON metadata/checksum sidecar."""
        ts_slug = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safe_tag = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in tag)[:32] or "manual"
        bdir = Path(backup_dir)
        bdir.mkdir(parents=True, exist_ok=True)
        bak_path = bdir / f"jarvis_v{self.SCHEMA_VERSION}_{safe_tag}_{ts_slug}.db"
        self.backup_to(bak_path)
        sha = self._sha256_file(bak_path)
        meta = {
            "app_version": app_version,
            "schema_version": self.get_schema_version(),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "sha256": sha,
            "size_bytes": bak_path.stat().st_size,
            "tag": safe_tag,
        }
        meta_path = bak_path.with_suffix(".meta.json")
        meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")

        with self._lock:
            conn = self.get_connection()
            try:
                with conn:
                    conn.execute(
                        "INSERT INTO db_backup_meta (backup_path, schema_version, sha256, created_at) VALUES (?, ?, ?, ?)",
                        (str(bak_path), meta["schema_version"], sha, meta["created_at"]),
                    )
            finally:
                conn.close()
        return bak_path, meta_path

    def verify_integrity(self) -> tuple[bool, str]:
        """Run SQLite PRAGMA integrity_check safely without throwing."""
        try:
            conn = sqlite3.connect(str(self.db_path), timeout=5.0)
            try:
                rows = conn.execute("PRAGMA integrity_check;").fetchall()
                msgs = [str(r[0]) for r in rows] if rows else []
                ok = msgs == ["ok"]
                return ok, "; ".join(msgs) if msgs else "no integrity rows returned"
            finally:
                conn.close()
        except Exception as exc:
            return False, str(exc)

    def backup_to(self, dest_path: str | Path) -> Path:
        """Create a consistent SQLite online backup of this WAL database."""
        target = Path(dest_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            src_conn = self.get_connection()
            dst_conn = sqlite3.connect(str(target), timeout=15.0)
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()
        return target

    def restore_from(self, src_path: str | Path) -> None:
        """Validate source backup integrity and safely restore into active database."""
        source = Path(src_path)
        if not source.is_file():
            raise FileNotFoundError(f"Backup file does not exist: {source}")
        probe = sqlite3.connect(str(source), timeout=5.0)
        try:
            rows = probe.execute("PRAGMA integrity_check;").fetchall()
            if [str(r[0]) for r in rows] != ["ok"]:
                raise sqlite3.DatabaseError(f"Backup failed integrity check: {rows}")
        finally:
            probe.close()

        with self._lock:
            src_conn = sqlite3.connect(str(source), timeout=15.0)
            dst_conn = self.get_connection()
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()
