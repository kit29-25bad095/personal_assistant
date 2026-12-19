"""Thread-safe, transactional SQLite DeviceRegistry with T11 fail-closed auditing."""

from __future__ import annotations

import json
import sqlite3
import threading
from typing import Any, List, Optional, Sequence, Tuple

from jarvis.distributed.exceptions import (
    DeviceNotFoundError,
    DeviceRevokedError,
    DuplicateDeviceError,
    InvalidDeviceIdentityError,
    RegistryCapacityExceededError,
    UnauthorizedTrustTransitionError,
)
from jarvis.distributed.identity.lifecycle import (
    ALLOWED_INITIAL_TRUST_STATES,
    validate_trust_transition,
)
from jarvis.distributed.identity.models import (
    DeviceCapability,
    DeviceCompatibility,
    DeviceConnectionState,
    DeviceCredentialMetadata,
    DeviceIdentity,
    DeviceMetadata,
    DeviceRegistrationState,
    DeviceRevocationInfo,
    DeviceTrustState,
    NodeRole,
    compute_capabilities_hash,
    is_valid_device_uuid,
    utc_now_iso,
    validate_capabilities,
)
from jarvis.integrations.credential_store import DistributedCredentialStore
from jarvis.memory.database import DatabaseManager
from jarvis.security.secret_detection import redact_text
from jarvis.security.security_repository import SecurityRepository


class DeviceRegistry:
    """Persistent hub/worker identity registry backed by SQLite v4 and T11 SHA-256 audit chaining."""

    DEFAULT_MAX_REGISTERED_DEVICES = 16

    def __init__(
        self,
        db: Optional[DatabaseManager] = None,
        *,
        audit_repo: Optional[SecurityRepository] = None,
        authorization_service: Optional[Any] = None,
        max_registered_devices: int = DEFAULT_MAX_REGISTERED_DEVICES,
    ) -> None:
        self.db = db or DatabaseManager()
        self.authorization_service = authorization_service
        if audit_repo is not None:
            self.audit_repo = audit_repo
        elif authorization_service is not None and hasattr(authorization_service, "repository"):
            self.audit_repo = authorization_service.repository
        else:
            self.audit_repo = SecurityRepository(self.db)
        self.max_registered_devices = max(1, int(max_registered_devices))
        self._lock = threading.RLock()

    def _audit(
        self,
        *,
        actor: str,
        node_id: str,
        action: str,
        decision: str,
        execution_result: str,
        reason: str = "",
        risk_level: str = "MEDIUM",
        approval_ref: str = "",
        session_id: str = "default",
        correlation_id: Optional[str] = None,
    ) -> None:
        safe_actor = redact_text(actor or "system")[:64]
        safe_reason = redact_text(reason or "")[:300]
        self.audit_repo.append_audit(
            session_id=session_id,
            subject=f"distributed_actor:{safe_actor}",
            tool="device_registry",
            integration=f"distributed:{node_id}",
            action=action,
            resource=f"node://{node_id}",
            risk_level=risk_level,
            policy_decision=decision,
            approval_ref=approval_ref[:64],
            execution_result=execution_result,
            failure_reason=safe_reason,
            correlation_id=correlation_id,
        )

    @staticmethod
    def _require_valid_uuid(node_id: str) -> str:
        clean = (node_id or "").strip()
        if not is_valid_device_uuid(clean):
            raise InvalidDeviceIdentityError(
                f"Invalid device identifier '{node_id}'; expected canonical RFC 4122 UUIDv4."
            )
        return clean

    @staticmethod
    def _row_to_identity(row: sqlite3.Row, cap_rows: Sequence[sqlite3.Row]) -> DeviceIdentity:
        meta_extra = json.loads(row["metadata_json"] or "{}")
        metadata = DeviceMetadata(
            display_name=row["display_name"],
            hostname=row["hostname"],
            platform=row["platform"],
            arch=row["arch"],
            os_version=row["os_version"],
            region_tags=tuple(meta_extra.get("region_tags", ())),
            custom_labels=dict(meta_extra.get("custom_labels", {})),
        )
        compat = DeviceCompatibility(
            protocol_version=row["protocol_version"],
            min_protocol_version=row["min_protocol_version"],
            max_protocol_version=row["max_protocol_version"],
            app_version=row["app_version"],
            schema_version=int(row["schema_version"]),
        )
        capabilities = tuple(
            DeviceCapability(
                name=cr["capability_name"],
                version=cr["capability_version"],
                risk_tier=cr["risk_tier"],
                requires_local_approval=bool(cr["requires_local_approval"]),
                platform_constraints=json.loads(cr["platform_constraints_json"] or "{}"),
                description=cr["description"],
            )
            for cr in cap_rows
        )
        revoked = row["trust_state"] == DeviceTrustState.REVOKED.value or bool(row["revoked_at"])
        revocation = DeviceRevocationInfo(
            revoked=revoked,
            revoked_at=row["revoked_at"],
            revoked_by=row["revoked_by"] or "",
            reason=row["revocation_reason"] or "",
        )
        return DeviceIdentity(
            node_id=row["node_id"],
            role=NodeRole(row["role"]),
            metadata=metadata,
            compatibility=compat,
            capabilities=capabilities,
            registration_state=DeviceRegistrationState(row["registration_state"]),
            trust_state=DeviceTrustState(row["trust_state"]),
            connection_state=DeviceConnectionState(row["connection_state"]),
            revocation=revocation,
            registered_at=row["registered_at"],
            updated_at=row["updated_at"],
            last_seen_at=row["last_seen_at"],
        )

    def _fetch_device_unlocked(self, conn: sqlite3.Connection, node_id: str) -> Optional[DeviceIdentity]:
        row = conn.execute(
            "SELECT * FROM distributed_nodes WHERE node_id = ?",
            (node_id,),
        ).fetchone()
        if not row:
            return None
        cap_rows = conn.execute(
            "SELECT * FROM node_capabilities WHERE node_id = ? ORDER BY capability_name ASC",
            (node_id,),
        ).fetchall()
        return self._row_to_identity(row, cap_rows)

    def _insert_capabilities_unlocked(
        self,
        conn: sqlite3.Connection,
        node_id: str,
        capabilities: Sequence[DeviceCapability],
        now_iso: str,
    ) -> None:
        for cap in capabilities:
            conn.execute(
                """
                INSERT INTO node_capabilities (
                    node_id, capability_name, capability_version, risk_tier,
                    requires_local_approval, platform_constraints_json, description, declared_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    node_id,
                    cap.name,
                    cap.version,
                    cap.risk_tier,
                    1 if cap.requires_local_approval else 0,
                    json.dumps(cap.platform_constraints, sort_keys=True, ensure_ascii=False),
                    cap.description,
                    now_iso,
                ),
            )

    def register_device(
        self,
        identity: DeviceIdentity,
        *,
        actor: str = "hub_user",
        correlation_id: Optional[str] = None,
    ) -> DeviceIdentity:
        """Register a validated device identity strictly as UNTRUSTED or PAIRING_PENDING."""
        identity.validate()
        if identity.revocation.revoked:
            raise DeviceRevokedError("Cannot register a pre-revoked device identity.")
        if identity.trust_state not in ALLOWED_INITIAL_TRUST_STATES:
            self._audit(
                actor=actor,
                node_id=identity.node_id,
                action="device.register",
                decision="DENY",
                execution_result="BLOCKED",
                reason=f"Rejected initial trust state '{identity.trust_state.value}'.",
                risk_level="HIGH",
                correlation_id=correlation_id,
            )
            raise UnauthorizedTrustTransitionError(
                f"Automatic TRUSTED or privileged initial trust '{identity.trust_state.value}' is forbidden."
            )

        now = utc_now_iso()
        caps_hash = compute_capabilities_hash(identity.capabilities)
        initial_conn_state = (
            DeviceConnectionState.UNTRUSTED.value
            if identity.trust_state == DeviceTrustState.UNTRUSTED
            else DeviceConnectionState.OFFLINE.value
        )

        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute(
                    "SELECT trust_state FROM distributed_nodes WHERE node_id = ?",
                    (identity.node_id,),
                ).fetchone()
                if existing is not None:
                    conn.rollback()
                    if existing["trust_state"] == DeviceTrustState.REVOKED.value:
                        raise DeviceRevokedError(
                            f"Device '{identity.node_id}' is revoked and cannot re-register under the same ID."
                        )
                    raise DuplicateDeviceError(f"Device '{identity.node_id}' is already registered.")

                total_row = conn.execute("SELECT COUNT(*) AS cnt FROM distributed_nodes").fetchone()
                if total_row and int(total_row["cnt"]) >= self.max_registered_devices:
                    conn.rollback()
                    raise RegistryCapacityExceededError(
                        f"Maximum registered devices ceiling ({self.max_registered_devices}) reached."
                    )

                conn.execute(
                    """
                    INSERT INTO distributed_nodes (
                        node_id, display_name, role, hostname, platform, arch, os_version,
                        app_version, protocol_version, min_protocol_version, max_protocol_version,
                        schema_version, registration_state, trust_state, connection_state,
                        capabilities_hash, metadata_json, last_seen_at, registered_at, updated_at,
                        revoked_at, revoked_by, revocation_reason
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, '', '')
                    """,
                    (
                        identity.node_id,
                        identity.metadata.display_name.strip(),
                        identity.role.value,
                        identity.metadata.hostname.strip(),
                        identity.metadata.platform.strip(),
                        identity.metadata.arch.strip(),
                        identity.metadata.os_version.strip(),
                        identity.compatibility.app_version.strip(),
                        identity.compatibility.protocol_version.strip(),
                        identity.compatibility.min_protocol_version.strip(),
                        identity.compatibility.max_protocol_version.strip(),
                        int(identity.compatibility.schema_version),
                        DeviceRegistrationState.REGISTERED.value,
                        identity.trust_state.value,
                        initial_conn_state,
                        caps_hash,
                        json.dumps(identity.metadata.to_json_dict(), sort_keys=True, ensure_ascii=False),
                        identity.last_seen_at,
                        now,
                        now,
                    ),
                )
                self._insert_capabilities_unlocked(conn, identity.node_id, identity.capabilities, now)
                stored = self._fetch_device_unlocked(conn, identity.node_id)
                conn.commit()
            except sqlite3.IntegrityError as exc:
                conn.rollback()
                raise DuplicateDeviceError(f"Device '{identity.node_id}' already exists.") from exc
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()

        self._audit(
            actor=actor,
            node_id=identity.node_id,
            action="device.register",
            decision="ALLOW",
            execution_result="REGISTERED",
            reason=f"role={identity.role.value}, initial_trust={identity.trust_state.value}",
            risk_level="MEDIUM",
            correlation_id=correlation_id,
        )
        assert stored is not None
        return stored

    def get_device(self, node_id: str) -> Optional[DeviceIdentity]:
        clean_id = self._require_valid_uuid(node_id)
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                return self._fetch_device_unlocked(conn, clean_id)
            finally:
                conn.close()

    def list_devices(
        self,
        *,
        role: Optional[NodeRole] = None,
        trust_state: Optional[DeviceTrustState] = None,
        include_revoked: bool = True,
    ) -> List[DeviceIdentity]:
        clauses: List[str] = []
        params: List[Any] = []
        if role is not None:
            clauses.append("role = ?")
            params.append(role.value)
        if trust_state is not None:
            clauses.append("trust_state = ?")
            params.append(trust_state.value)
        if not include_revoked:
            clauses.append("trust_state != ?")
            params.append(DeviceTrustState.REVOKED.value)

        sql = "SELECT node_id FROM distributed_nodes"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY registered_at ASC"

        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                id_rows = conn.execute(sql, tuple(params)).fetchall()
                results: List[DeviceIdentity] = []
                for r in id_rows:
                    dev = self._fetch_device_unlocked(conn, r["node_id"])
                    if dev is not None:
                        results.append(dev)
                return results
            finally:
                conn.close()

    def update_metadata(
        self,
        node_id: str,
        metadata: DeviceMetadata,
        *,
        compatibility: Optional[DeviceCompatibility] = None,
        actor: str = "hub_user",
        correlation_id: Optional[str] = None,
    ) -> DeviceIdentity:
        """Update bounded device metadata without ever altering trust status."""
        clean_id = self._require_valid_uuid(node_id)
        metadata.validate()
        if compatibility is not None:
            compatibility.validate()
        now = utc_now_iso()

        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                current = self._fetch_device_unlocked(conn, clean_id)
                if current is None:
                    conn.rollback()
                    raise DeviceNotFoundError(f"Device '{clean_id}' is not registered.")
                if current.is_revoked:
                    conn.rollback()
                    raise DeviceRevokedError(f"Device '{clean_id}' is revoked; metadata update rejected.")

                compat = compatibility or current.compatibility
                conn.execute(
                    """
                    UPDATE distributed_nodes
                    SET display_name = ?, hostname = ?, platform = ?, arch = ?, os_version = ?,
                        app_version = ?, protocol_version = ?, min_protocol_version = ?,
                        max_protocol_version = ?, schema_version = ?, metadata_json = ?, updated_at = ?
                    WHERE node_id = ?
                    """,
                    (
                        metadata.display_name.strip(),
                        metadata.hostname.strip(),
                        metadata.platform.strip(),
                        metadata.arch.strip(),
                        metadata.os_version.strip(),
                        compat.app_version.strip(),
                        compat.protocol_version.strip(),
                        compat.min_protocol_version.strip(),
                        compat.max_protocol_version.strip(),
                        int(compat.schema_version),
                        json.dumps(metadata.to_json_dict(), sort_keys=True, ensure_ascii=False),
                        now,
                        clean_id,
                    ),
                )
                updated = self._fetch_device_unlocked(conn, clean_id)
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()

        self._audit(
            actor=actor,
            node_id=clean_id,
            action="device.update_metadata",
            decision="ALLOW",
            execution_result="UPDATED",
            reason="Metadata updated cleanly (trust unchanged).",
            risk_level="LOW",
            correlation_id=correlation_id,
        )
        assert updated is not None
        return updated

    def update_capabilities(
        self,
        node_id: str,
        capabilities: Sequence[DeviceCapability],
        *,
        actor: str = "hub_user",
        correlation_id: Optional[str] = None,
    ) -> DeviceIdentity:
        """Replace validated node capabilities without ever granting trust."""
        clean_id = self._require_valid_uuid(node_id)
        validated_caps = validate_capabilities(capabilities)
        caps_hash = compute_capabilities_hash(validated_caps)
        now = utc_now_iso()

        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                current = self._fetch_device_unlocked(conn, clean_id)
                if current is None:
                    conn.rollback()
                    raise DeviceNotFoundError(f"Device '{clean_id}' is not registered.")
                if current.is_revoked:
                    conn.rollback()
                    raise DeviceRevokedError(f"Device '{clean_id}' is revoked; capability update rejected.")

                conn.execute("DELETE FROM node_capabilities WHERE node_id = ?", (clean_id,))
                self._insert_capabilities_unlocked(conn, clean_id, validated_caps, now)
                conn.execute(
                    "UPDATE distributed_nodes SET capabilities_hash = ?, updated_at = ? WHERE node_id = ?",
                    (caps_hash, now, clean_id),
                )
                updated = self._fetch_device_unlocked(conn, clean_id)
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()

        self._audit(
            actor=actor,
            node_id=clean_id,
            action="device.update_capabilities",
            decision="ALLOW",
            execution_result="UPDATED",
            reason=f"capabilities_count={len(validated_caps)}",
            risk_level="LOW",
            correlation_id=correlation_id,
        )
        assert updated is not None
        return updated

    def update_trust_status(
        self,
        node_id: str,
        target_trust_state: DeviceTrustState,
        *,
        actor: str = "hub_user",
        reason: str = "",
        approved_by_workflow: bool = False,
        approval_ref: str = "",
        session_id: str = "default",
        correlation_id: Optional[str] = None,
    ) -> DeviceIdentity:
        """Execute an explicit, audited, fail-closed trust-state transition."""
        clean_id = self._require_valid_uuid(node_id)
        if target_trust_state == DeviceTrustState.REVOKED:
            return self.revoke_device(
                clean_id,
                actor=actor,
                reason=reason or "Trust transitioned to REVOKED",
                correlation_id=correlation_id,
            )

        denied_error: Optional[UnauthorizedTrustTransitionError] = None
        current_trust_label = ""
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                current = self._fetch_device_unlocked(conn, clean_id)
                if current is None:
                    conn.rollback()
                    raise DeviceNotFoundError(f"Device '{clean_id}' is not registered.")
                current_trust_label = current.trust_state.value

                try:
                    validate_trust_transition(
                        current.trust_state,
                        target_trust_state,
                        approved_by_workflow=approved_by_workflow,
                        approval_ref=approval_ref,
                        actor=actor,
                    )
                    if (
                        target_trust_state == DeviceTrustState.TRUSTED
                        and self.authorization_service is not None
                    ):
                        est = getattr(self.authorization_service.engine, "emergency_stop", None)
                        est_active = False
                        if est is not None:
                            for attr in ("is_stopped", "is_triggered"):
                                fn = getattr(est, attr, None)
                                if fn is not None:
                                    est_active = bool(fn()) if callable(fn) else bool(fn)
                                    break
                        if est_active:
                            raise UnauthorizedTrustTransitionError(
                                "Cannot grant TRUSTED state while EmergencyStop is active."
                            )
                except UnauthorizedTrustTransitionError as exc:
                    conn.rollback()
                    denied_error = exc
                else:
                    if target_trust_state == DeviceTrustState.UNTRUSTED:
                        next_conn = DeviceConnectionState.UNTRUSTED.value
                    elif target_trust_state == DeviceTrustState.INCOMPATIBLE:
                        next_conn = DeviceConnectionState.INCOMPATIBLE.value
                    elif target_trust_state == DeviceTrustState.DEGRADED:
                        next_conn = DeviceConnectionState.DEGRADED.value
                    else:
                        next_conn = current.connection_state.value
                        if next_conn == DeviceConnectionState.UNTRUSTED.value:
                            next_conn = DeviceConnectionState.OFFLINE.value

                    now = utc_now_iso()
                    conn.execute(
                        """
                        UPDATE distributed_nodes
                        SET trust_state = ?, connection_state = ?, updated_at = ?
                        WHERE node_id = ?
                        """,
                        (target_trust_state.value, next_conn, now, clean_id),
                    )
                    updated = self._fetch_device_unlocked(conn, clean_id)
                    conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()

        if denied_error is not None:
            self._audit(
                actor=actor,
                node_id=clean_id,
                action="device.trust_transition",
                decision="DENY",
                execution_result="BLOCKED",
                reason=str(denied_error),
                risk_level="HIGH",
                approval_ref=approval_ref,
                session_id=session_id,
                correlation_id=correlation_id,
            )
            raise denied_error

        self._audit(
            actor=actor,
            node_id=clean_id,
            action="device.trust_transition",
            decision="ALLOW",
            execution_result=target_trust_state.value,
            reason=f"{current_trust_label}->{target_trust_state.value}: {reason}".strip(),
            risk_level="HIGH" if target_trust_state == DeviceTrustState.TRUSTED else "MEDIUM",
            approval_ref=approval_ref,
            session_id=session_id,
            correlation_id=correlation_id,
        )
        assert updated is not None
        return updated

    def mark_connected(
        self,
        node_id: str,
        *,
        connection_state: DeviceConnectionState = DeviceConnectionState.ONLINE,
        reason: str = "Authenticated connection established",
        actor: str = "system",
        correlation_id: Optional[str] = None,
    ) -> DeviceIdentity:
        """Mark an existing TRUSTED, unrevoked device ONLINE or DEGRADED cleanly."""
        clean_id = self._require_valid_uuid(node_id)
        if connection_state not in (DeviceConnectionState.ONLINE, DeviceConnectionState.DEGRADED):
            raise UnauthorizedTrustTransitionError(
                f"mark_connected supports ONLINE/DEGRADED only, got '{connection_state.value}'."
            )
        now = utc_now_iso()
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                current = self._fetch_device_unlocked(conn, clean_id)
                if current is None:
                    conn.rollback()
                    raise DeviceNotFoundError(f"Device '{clean_id}' is not registered.")
                if current.is_revoked or current.trust_state != DeviceTrustState.TRUSTED:
                    conn.rollback()
                    raise UnauthorizedTrustTransitionError(
                        f"Cannot mark non-trusted/revoked device '{clean_id}' as {connection_state.value}."
                    )
                conn.execute(
                    "UPDATE distributed_nodes SET connection_state = ?, last_seen_at = ?, updated_at = ? WHERE node_id = ?",
                    (connection_state.value, now, now, clean_id),
                )
                updated = self._fetch_device_unlocked(conn, clean_id)
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()

        assert updated is not None
        return updated

    def mark_disconnected(
        self,
        node_id: str,
        *,
        reason: str = "Disconnected",
        actor: str = "system",
        correlation_id: Optional[str] = None,
    ) -> DeviceIdentity:
        """Mark an existing registered device OFFLINE (or retain REVOKED state)."""
        clean_id = self._require_valid_uuid(node_id)
        now = utc_now_iso()
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                current = self._fetch_device_unlocked(conn, clean_id)
                if current is None:
                    conn.rollback()
                    raise DeviceNotFoundError(f"Device '{clean_id}' is not registered.")
                next_conn = (
                    DeviceConnectionState.REVOKED.value
                    if current.is_revoked
                    else DeviceConnectionState.OFFLINE.value
                )
                conn.execute(
                    "UPDATE distributed_nodes SET connection_state = ?, updated_at = ? WHERE node_id = ?",
                    (next_conn, now, clean_id),
                )
                updated = self._fetch_device_unlocked(conn, clean_id)
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()

        self._audit(
            actor=actor,
            node_id=clean_id,
            action="device.disconnect",
            decision="ALLOW",
            execution_result=next_conn,
            reason=reason,
            risk_level="READ_ONLY",
            correlation_id=correlation_id,
        )
        assert updated is not None
        return updated

    def revoke_device(
        self,
        node_id: str,
        *,
        actor: str = "hub_user",
        reason: str = "Explicit revocation",
        credential_store: Optional[DistributedCredentialStore] = None,
        hub_id: str = "",
        correlation_id: Optional[str] = None,
    ) -> DeviceIdentity:
        """Permanently revoke a registered device and invalidate its credential metadata."""
        clean_id = self._require_valid_uuid(node_id)
        now = utc_now_iso()
        safe_actor = redact_text(actor or "hub_user")[:64]
        safe_reason = redact_text(reason or "Explicit revocation")[:300]

        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                current = self._fetch_device_unlocked(conn, clean_id)
                if current is None:
                    conn.rollback()
                    raise DeviceNotFoundError(f"Device '{clean_id}' is not registered.")

                conn.execute(
                    """
                    UPDATE distributed_nodes
                    SET trust_state = ?, connection_state = ?, updated_at = ?,
                        revoked_at = COALESCE(revoked_at, ?),
                        revoked_by = ?, revocation_reason = ?
                    WHERE node_id = ?
                    """,
                    (
                        DeviceTrustState.REVOKED.value,
                        DeviceConnectionState.REVOKED.value,
                        now,
                        now,
                        safe_actor,
                        safe_reason,
                        clean_id,
                    ),
                )
                conn.execute(
                    """
                    UPDATE node_credentials_metadata
                    SET revoked = 1, revoked_at = COALESCE(revoked_at, ?)
                    WHERE node_id = ?
                    """,
                    (now, clean_id),
                )
                updated = self._fetch_device_unlocked(conn, clean_id)
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()

        if credential_store is not None and (hub_id or "").strip():
            credential_store.clear_all_node_secrets(hub_id.strip(), clean_id)

        self._audit(
            actor=actor,
            node_id=clean_id,
            action="device.revoke",
            decision="ALLOW",
            execution_result="REVOKED",
            reason=safe_reason,
            risk_level="HIGH",
            correlation_id=correlation_id,
        )
        assert updated is not None
        return updated

    def remove_device(
        self,
        node_id: str,
        *,
        actor: str = "hub_user",
        reason: str = "Removed from registry",
        credential_store: Optional[DistributedCredentialStore] = None,
        hub_id: str = "",
        correlation_id: Optional[str] = None,
    ) -> bool:
        """Safely delete a device and cascade-clean its capabilities/credential metadata, keeping audit intact."""
        clean_id = self._require_valid_uuid(node_id)
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                existing = self._fetch_device_unlocked(conn, clean_id)
                if existing is None:
                    conn.rollback()
                    return False
                conn.execute("DELETE FROM distributed_nodes WHERE node_id = ?", (clean_id,))
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()

        if credential_store is not None and (hub_id or "").strip():
            credential_store.clear_all_node_secrets(hub_id.strip(), clean_id)

        self._audit(
            actor=actor,
            node_id=clean_id,
            action="device.remove",
            decision="ALLOW",
            execution_result="REMOVED",
            reason=reason,
            risk_level="HIGH",
            correlation_id=correlation_id,
        )
        return True

    def verify_registration(
        self,
        node_id: str,
        *,
        require_trusted: bool = False,
    ) -> Tuple[bool, str]:
        """Fail-closed registration verification suitable for handshake and authorization guards."""
        try:
            clean_id = self._require_valid_uuid(node_id)
        except InvalidDeviceIdentityError as exc:
            return False, str(exc)

        dev = self.get_device(clean_id)
        if dev is None:
            return False, f"Device '{clean_id}' is not registered."
        if dev.registration_state != DeviceRegistrationState.REGISTERED:
            return False, f"Device '{clean_id}' registration state is '{dev.registration_state.value}'."
        if dev.is_revoked:
            return False, f"Device '{clean_id}' is revoked."
        if dev.trust_state == DeviceTrustState.INCOMPATIBLE:
            return False, f"Device '{clean_id}' is protocol-incompatible."
        if require_trusted and dev.trust_state != DeviceTrustState.TRUSTED:
            return False, f"Device '{clean_id}' trust state is '{dev.trust_state.value}', not TRUSTED."
        return True, "OK"

    def record_credential_metadata(self, meta: DeviceCredentialMetadata) -> None:
        """Persist non-secret OS credential store target pointer metadata for Gate 3 handoff."""
        meta.validate()
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                dev = self._fetch_device_unlocked(conn, meta.node_id)
                if dev is None:
                    conn.rollback()
                    raise DeviceNotFoundError(f"Device '{meta.node_id}' is not registered.")
                if dev.is_revoked:
                    conn.rollback()
                    raise DeviceRevokedError(
                        f"Cannot attach credential metadata to revoked device '{meta.node_id}'."
                    )
                conn.execute(
                    """
                    INSERT OR REPLACE INTO node_credentials_metadata (
                        cred_id, node_id, credential_kind, credential_target,
                        backend_name, fingerprint_sha256, issued_at, expires_at, revoked, revoked_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        meta.cred_id,
                        meta.node_id,
                        meta.credential_kind,
                        meta.credential_target,
                        meta.backend_name,
                        meta.fingerprint_sha256,
                        meta.issued_at,
                        meta.expires_at,
                        1 if meta.revoked else 0,
                        meta.revoked_at,
                    ),
                )
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()

    def list_credential_metadata(
        self,
        node_id: str,
        *,
        include_revoked: bool = False,
    ) -> List[DeviceCredentialMetadata]:
        clean_id = self._require_valid_uuid(node_id)
        sql = "SELECT * FROM node_credentials_metadata WHERE node_id = ?"
        params: List[Any] = [clean_id]
        if not include_revoked:
            sql += " AND revoked = 0"
        sql += " ORDER BY issued_at ASC"
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                rows = conn.execute(sql, tuple(params)).fetchall()
                return [
                    DeviceCredentialMetadata(
                        cred_id=r["cred_id"],
                        node_id=r["node_id"],
                        credential_kind=r["credential_kind"],
                        credential_target=r["credential_target"],
                        backend_name=r["backend_name"],
                        fingerprint_sha256=r["fingerprint_sha256"],
                        issued_at=r["issued_at"],
                        expires_at=r["expires_at"],
                        revoked=bool(r["revoked"]),
                        revoked_at=r["revoked_at"],
                    )
                    for r in rows
                ]
            finally:
                conn.close()
