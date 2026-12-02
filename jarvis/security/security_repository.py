"""Tamper-evident hash-chained security audit repository persisted in SQLite WAL."""

from __future__ import annotations

import json
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from jarvis.memory.database import DatabaseManager
from jarvis.security.models import SecurityAuditRecord, utc_now_iso
from jarvis.security.secret_detection import redact_text

GENESIS_HASH = "0" * 64


class SecurityRepository:
    """Thread-safe SQLite storage maintaining SHA-256 hash-chained audit logs."""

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
                        CREATE TABLE IF NOT EXISTS security_schema_meta (
                            version INTEGER PRIMARY KEY,
                            updated_at TEXT NOT NULL
                        );

                        CREATE TABLE IF NOT EXISTS security_audit_chain (
                            seq INTEGER PRIMARY KEY AUTOINCREMENT,
                            event_id TEXT NOT NULL UNIQUE,
                            timestamp REAL NOT NULL,
                            session_id TEXT NOT NULL,
                            subject TEXT NOT NULL,
                            tool TEXT NOT NULL,
                            integration TEXT NOT NULL,
                            action TEXT NOT NULL,
                            resource TEXT NOT NULL,
                            risk_level TEXT NOT NULL,
                            policy_decision TEXT NOT NULL,
                            approval_ref TEXT NOT NULL,
                            execution_result TEXT NOT NULL,
                            failure_reason TEXT NOT NULL,
                            correlation_id TEXT NOT NULL,
                            prev_hash TEXT NOT NULL,
                            entry_hash TEXT NOT NULL
                        );

                        CREATE INDEX IF NOT EXISTS idx_sec_audit_decision
                            ON security_audit_chain(policy_decision, seq DESC);
                        CREATE INDEX IF NOT EXISTS idx_sec_audit_session
                            ON security_audit_chain(session_id, seq DESC);
                        """
                    )
                    conn.execute(
                        "INSERT OR REPLACE INTO security_schema_meta (version, updated_at) VALUES (?, ?)",
                        (self.SCHEMA_VERSION, utc_now_iso()),
                    )
            finally:
                conn.close()

    def append_audit(
        self,
        *,
        session_id: str,
        subject: str,
        tool: str,
        integration: str,
        action: str,
        resource: str,
        risk_level: str,
        policy_decision: str,
        approval_ref: str = "",
        execution_result: str = "EVALUATED",
        failure_reason: str = "",
        correlation_id: Optional[str] = None,
    ) -> SecurityAuditRecord:
        event_id = f"sec_{uuid.uuid4().hex[:12]}"
        ts = time.time()
        corr = correlation_id or f"scorr_{uuid.uuid4().hex[:10]}"
        safe_res = redact_text(resource)[:300]
        safe_reason = redact_text(failure_reason)[:400]

        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    last_row = conn.execute(
                        "SELECT entry_hash FROM security_audit_chain ORDER BY seq DESC LIMIT 1"
                    ).fetchone()
                    prev_hash = last_row["entry_hash"] if last_row else GENESIS_HASH
                    entry_hash = SecurityAuditRecord.compute_hash(
                        event_id=event_id,
                        timestamp=ts,
                        session_id=session_id,
                        subject=subject,
                        tool=tool,
                        integration=integration,
                        action=action,
                        resource=safe_res,
                        risk_level=risk_level,
                        policy_decision=policy_decision,
                        approval_ref=approval_ref,
                        execution_result=execution_result,
                        failure_reason=safe_reason,
                        correlation_id=corr,
                        prev_hash=prev_hash,
                    )
                    conn.execute(
                        """
                        INSERT INTO security_audit_chain (
                            event_id, timestamp, session_id, subject, tool, integration, action,
                            resource, risk_level, policy_decision, approval_ref, execution_result,
                            failure_reason, correlation_id, prev_hash, entry_hash
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            event_id,
                            ts,
                            session_id,
                            subject,
                            tool,
                            integration,
                            action,
                            safe_res,
                            risk_level,
                            policy_decision,
                            approval_ref,
                            execution_result,
                            safe_reason,
                            corr,
                            prev_hash,
                            entry_hash,
                        ),
                    )
                    return SecurityAuditRecord(
                        event_id=event_id,
                        timestamp=ts,
                        session_id=session_id,
                        subject=subject,
                        tool=tool,
                        integration=integration,
                        action=action,
                        resource=safe_res,
                        risk_level=risk_level,
                        policy_decision=policy_decision,
                        approval_ref=approval_ref,
                        execution_result=execution_result,
                        failure_reason=safe_reason,
                        correlation_id=corr,
                        prev_hash=prev_hash,
                        entry_hash=entry_hash,
                    )
            finally:
                conn.close()

    def list_audits(self, limit: int = 100, decision_filter: Optional[str] = None) -> List[Dict[str, Any]]:
        bounded = max(1, min(int(limit), 500))
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                if decision_filter:
                    rows = conn.execute(
                        "SELECT * FROM security_audit_chain WHERE policy_decision = ? ORDER BY seq DESC LIMIT ?",
                        (decision_filter, bounded),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM security_audit_chain ORDER BY seq DESC LIMIT ?",
                        (bounded,),
                    ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def verify_audit_chain(self) -> Tuple[bool, str]:
        """Recompute SHA-256 chain from genesis to detect modified, deleted, or injected audit rows."""
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                rows = conn.execute("SELECT * FROM security_audit_chain ORDER BY seq ASC").fetchall()
                expected_prev = GENESIS_HASH
                for r in rows:
                    if r["prev_hash"] != expected_prev:
                        return False, f"Chain break at seq={r['seq']} ({r['event_id']}): prev_hash mismatch."
                    computed = SecurityAuditRecord.compute_hash(
                        event_id=r["event_id"],
                        timestamp=float(r["timestamp"]),
                        session_id=r["session_id"],
                        subject=r["subject"],
                        tool=r["tool"],
                        integration=r["integration"],
                        action=r["action"],
                        resource=r["resource"],
                        risk_level=r["risk_level"],
                        policy_decision=r["policy_decision"],
                        approval_ref=r["approval_ref"],
                        execution_result=r["execution_result"],
                        failure_reason=r["failure_reason"],
                        correlation_id=r["correlation_id"],
                        prev_hash=r["prev_hash"],
                    )
                    if computed != r["entry_hash"]:
                        return False, f"Tampered payload at seq={r['seq']} ({r['event_id']}): entry_hash mismatch."
                    expected_prev = r["entry_hash"]
                return True, f"Verified intact SHA-256 audit chain ({len(rows)} entries)."
            finally:
                conn.close()

    def export_redacted_json(self, limit: int = 200) -> str:
        items = self.list_audits(limit=limit)
        ok, status_msg = self.verify_audit_chain()
        return json.dumps(
            {"chain_intact": ok, "chain_status": status_msg, "count": len(items), "events": items},
            indent=2,
            ensure_ascii=False,
        )
