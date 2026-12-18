"""Hash-chained distributed security audit repository persisted in SQLite v6 & mirrored to T11."""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional, Tuple

from jarvis.distributed.identity.models import utc_now_iso
from jarvis.distributed.security.models import DistributedAuditRecord, GENESIS_DIST_AUDIT_HASH
from jarvis.memory.database import DatabaseManager
from jarvis.security.secret_detection import redact_text
from jarvis.security.security_repository import SecurityRepository


class DistributedAuditRepository:
    """Thread-safe tamper-evident distributed audit chain with automatic secret scrubbing.

    Limitation (explicitly documented per security review): A local SQLite SHA-256 hash chain
    provides tamper-evidence against accidental or partial row corruption, NOT cryptographic
    non-repudiation against a local administrator with full write access to both database and
    code.
    """

    def __init__(
        self,
        db: DatabaseManager,
        *,
        t11_repo: Optional[SecurityRepository] = None,
    ) -> None:
        self.db = db
        self.t11_repo = t11_repo or SecurityRepository(db)

    def append_event(
        self,
        *,
        hub_id: str,
        node_id: str = "",
        operation_id: str = "",
        event_type: str,
        decision: str,
        reason_code: str = "",
        details: str = "",
        correlation_id: Optional[str] = None,
        mirror_to_t11: bool = True,
    ) -> DistributedAuditRecord:
        event_id = f"daud_{uuid.uuid4().hex[:14]}"
        ts = utc_now_iso()
        corr = correlation_id or f"dcorr_{uuid.uuid4().hex[:10]}"
        safe_details = redact_text(str(details or ""))[:300]
        safe_reason = redact_text(str(reason_code or ""))[:96]
        safe_type = str(event_type or "unknown")[:64]

        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    last = conn.execute(
                        "SELECT entry_hash FROM distributed_audit_chain ORDER BY seq DESC LIMIT 1"
                    ).fetchone()
                    prev_hash = last["entry_hash"] if last else GENESIS_DIST_AUDIT_HASH
                    entry_hash = DistributedAuditRecord.compute_hash(
                        event_id=event_id,
                        timestamp_utc=ts,
                        hub_id=hub_id,
                        node_id=node_id,
                        operation_id=operation_id,
                        event_type=safe_type,
                        decision=decision,
                        reason_code=safe_reason,
                        details=safe_details,
                        correlation_id=corr,
                        prev_hash=prev_hash,
                    )
                    conn.execute(
                        """
                        INSERT INTO distributed_audit_chain (
                            event_id, timestamp_utc, hub_id, node_id, operation_id,
                            event_type, decision, reason_code, details, correlation_id,
                            prev_hash, entry_hash
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            event_id,
                            ts,
                            hub_id,
                            node_id,
                            operation_id,
                            safe_type,
                            decision,
                            safe_reason,
                            safe_details,
                            corr,
                            prev_hash,
                            entry_hash,
                        ),
                    )
            finally:
                conn.close()

        if mirror_to_t11 and self.t11_repo is not None:
            self.t11_repo.append_audit(
                session_id="default",
                subject=f"dist_node:{node_id or hub_id}",
                tool="distributed_security",
                integration=f"hub:{hub_id}",
                action=safe_type,
                resource=f"op://{operation_id}" if operation_id else f"node://{node_id or hub_id}",
                risk_level="HIGH" if "EMERGENCY_STOP" in safe_type.upper() or decision in ("DENY", "EMERGENCY_STOP") else "MEDIUM",
                policy_decision=decision,
                execution_result=safe_reason or decision,
                failure_reason=safe_details if decision != "ALLOW" else "",
                correlation_id=corr,
            )

        return DistributedAuditRecord(
            event_id=event_id,
            timestamp_utc=ts,
            hub_id=hub_id,
            node_id=node_id,
            operation_id=operation_id,
            event_type=safe_type,
            decision=decision,
            reason_code=safe_reason,
            details=safe_details,
            correlation_id=corr,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
        )

    def list_events(
        self,
        *,
        limit: int = 100,
        event_type: Optional[str] = None,
        node_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        bounded = max(1, min(int(limit), 500))
        clauses: List[str] = []
        params: List[Any] = []
        if event_type:
            clauses.append("event_type = ?")
            params.append(event_type)
        if node_id:
            clauses.append("node_id = ?")
            params.append(node_id)
        sql = "SELECT * FROM distributed_audit_chain"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY seq DESC LIMIT ?"
        params.append(bounded)

        with self.db._lock:
            conn = self.db.get_connection()
            try:
                rows = conn.execute(sql, tuple(params)).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def verify_audit_chain(self) -> Tuple[bool, str]:
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                rows = conn.execute("SELECT * FROM distributed_audit_chain ORDER BY seq ASC").fetchall()
                expected_prev = GENESIS_DIST_AUDIT_HASH
                for r in rows:
                    if r["prev_hash"] != expected_prev:
                        return False, f"Distributed audit chain break at seq={r['seq']} ({r['event_id']}): prev_hash mismatch."
                    computed = DistributedAuditRecord.compute_hash(
                        event_id=r["event_id"],
                        timestamp_utc=r["timestamp_utc"],
                        hub_id=r["hub_id"],
                        node_id=r["node_id"],
                        operation_id=r["operation_id"],
                        event_type=r["event_type"],
                        decision=r["decision"],
                        reason_code=r["reason_code"],
                        details=r["details"],
                        correlation_id=r["correlation_id"],
                        prev_hash=r["prev_hash"],
                    )
                    if computed != r["entry_hash"]:
                        return False, f"Distributed audit tampering at seq={r['seq']} ({r['event_id']}): entry_hash mismatch."
                    expected_prev = r["entry_hash"]
                return True, f"Verified intact distributed SHA-256 audit chain ({len(rows)} entries)."
            finally:
                conn.close()
