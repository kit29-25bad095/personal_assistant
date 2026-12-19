"""Privacy filter, T9 memory classification bridge & 13-point security validator (Gate 7)."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional, Set, Tuple

from jarvis.distributed.exceptions import SyncPrivacyViolationError
from jarvis.distributed.identity.models import DeviceTrustState
from jarvis.distributed.registry import DeviceRegistry
from jarvis.distributed.security.models import safe_compare_hex
from jarvis.distributed.security.worker_enforcement import WorkerSecurityBoundary
from jarvis.distributed.sync.sync_models import (
    SUPPORTED_SYNC_RECORD_SCHEMA_VERSION,
    SyncConfig,
    SyncEnvelope,
    SyncOperation,
    SyncRecord,
    SyncRecordCategory,
)
from jarvis.distributed.sync.sync_policy import SyncPolicyEngine
from jarvis.memory.memory_policy import MemoryPolicy
from jarvis.memory.models import (
    ConfirmationStatus,
    MemoryCategory,
    MemoryRecord,
    MemoryStatus,
    PrivacyClassification,
)
from jarvis.security.secret_detection import detect_secret_in_text

_FORBIDDEN_CONFIG_KEYS = frozenset(
    {
        "api_key",
        "openai_api_key",
        "groq_api_key",
        "n8n_webhook_secret",
        "password",
        "passwd",
        "secret",
        "private_key",
        "access_token",
        "refresh_token",
        "auth_token",
        "client_secret",
        "session_token",
        "ssh_key",
        "conversation_history",
        "conversations",
    }
)
_EXCLUDED_SYNC_TAGS = frozenset({"local_only", "private", "no_sync", "secret", "restricted"})
_EXEC_CODE_RE = re.compile(r"(?:\b(?:eval|exec|__import__)\s*\(|<\s*script\b|subprocess\.)", re.IGNORECASE)


class SyncSecurityValidator:
    """Enforces Gate 7 privacy exclusions, T9 classification alignment, and all 13 batch checks."""

    def __init__(self, *, memory_policy: Optional[MemoryPolicy] = None) -> None:
        self.memory_policy = memory_policy or MemoryPolicy()

    def validate_memory_for_sync(
        self,
        record: MemoryRecord,
        *,
        consent_granted: bool,
        local_only: bool = False,
    ) -> Tuple[bool, str]:
        """Verify T9 MemoryRecord is safe, confirmed, non-sensitive, and explicitly consented."""
        if local_only:
            return False, "Memory explicitly marked local_only."
        if not consent_granted:
            return False, "Memory lacks explicit per-record synchronization consent."
        if record.category in (MemoryCategory.RESTRICTED, MemoryCategory.TEMPORARY):
            return False, f"Memory category '{record.category.value}' cannot synchronize across devices."
        if record.privacy == PrivacyClassification.SENSITIVE_RESTRICTED:
            return False, "Memory privacy classification SENSITIVE_RESTRICTED cannot synchronize."
        if record.status != MemoryStatus.ACTIVE:
            return False, f"Only ACTIVE memory records can synchronize (found '{record.status.value}')."
        if record.confirmation_status != ConfirmationStatus.CONFIRMED:
            return False, f"Memory must be CONFIRMED before synchronization (found '{record.confirmation_status.value}')."
        tags_lower = {t.strip().lower() for t in record.tags}
        if tags_lower & _EXCLUDED_SYNC_TAGS:
            return False, "Memory carries a local-only or restricted tag and is excluded from synchronization."

        combined = f"{record.title}\n{record.content}\n{json.dumps(record.structured_data, default=str)}"
        if self.memory_policy.detect_secret(combined) or detect_secret_in_text(combined):
            return False, "Secret/credential pattern detected in memory record; synchronization blocked."
        if self.memory_policy.contains_sensitive_attributes(combined):
            return False, "Sensitive personal attribute detected in memory record; synchronization blocked."
        if self.memory_policy.detect_prompt_injection(combined):
            return False, "Prompt-injection content detected in memory record; synchronization blocked."
        return True, "ELIGIBLE"

    def memory_to_sync_record(
        self,
        record: MemoryRecord,
        *,
        source_device_id: str,
        consent_granted: bool,
        local_only: bool = False,
        base_version: int = 0,
    ) -> SyncRecord:
        ok, reason = self.validate_memory_for_sync(
            record,
            consent_granted=consent_granted,
            local_only=local_only,
        )
        if not ok:
            raise SyncPrivacyViolationError(reason)
        return SyncRecord(
            record_id=f"mem:{record.memory_id}",
            category=SyncRecordCategory.APPROVED_MEMORY,
            source_device_id=source_device_id,
            version=max(1, int(record.version)),
            base_version=max(0, int(base_version)),
            schema_version=SUPPORTED_SYNC_RECORD_SCHEMA_VERSION,
            created_at_utc=record.created_at,
            updated_at_utc=record.updated_at,
            payload={
                "memory_id": record.memory_id,
                "memory_category": record.category.value,
                "title": record.title,
                "content": record.content,
                "project_id": record.project_id,
                "privacy": record.privacy.value,
                "confirmation_status": record.confirmation_status.value,
                "content_hash": record.content_hash,
                "consent_state": "GRANTED",
            },
            sync_eligible=True,
            consent_granted=True,
            local_only=False,
        )

    def validate_record_privacy_and_eligibility(self, rec: SyncRecord) -> Tuple[bool, str]:
        if rec.local_only:
            return False, "SYNC_PRIVACY_LOCAL_ONLY"
        if not rec.sync_eligible or not rec.consent_granted:
            return False, "SYNC_CONSENT_MISSING"
        if int(rec.schema_version) != SUPPORTED_SYNC_RECORD_SCHEMA_VERSION:
            return False, "SYNC_UNSUPPORTED_SCHEMA"

        # Scan keys & values recursively across all categories for secrets, credentials, sensitive info & code
        def _scan(node: Any, key: str = "", depth: int = 0) -> Optional[str]:
            if depth > 6:
                return "SYNC_PAYLOAD_TOO_DEEP"
            k_low = key.strip().lower()
            if k_low in _FORBIDDEN_CONFIG_KEYS or any(
                frag in k_low for frag in ("password", "secret", "api_key", "private_key", "auth_token")
            ):
                return f"SYNC_FORBIDDEN_KEY:{key}"
            if isinstance(node, str):
                if self.memory_policy.detect_secret(node) or detect_secret_in_text(node):
                    return "SYNC_SECRET_DETECTED"
                if self.memory_policy.contains_sensitive_attributes(node):
                    return "SYNC_SENSITIVE_ATTRIBUTE"
                if self.memory_policy.detect_prompt_injection(node):
                    return "SYNC_PROMPT_INJECTION"
                if _EXEC_CODE_RE.search(node):
                    return "SYNC_EXECUTABLE_PAYLOAD_BLOCKED"
                return None
            if isinstance(node, list):
                for item in node[:128]:
                    hit = _scan(item, key, depth + 1)
                    if hit:
                        return hit
                return None
            if isinstance(node, dict):
                for ck, cv in node.items():
                    hit = _scan(cv, str(ck), depth + 1)
                    if hit:
                        return hit
                return None
            return None

        hit = _scan(rec.payload)
        if hit:
            return False, hit

        if rec.category == SyncRecordCategory.APPROVED_MEMORY and not rec.deleted and not rec.revoked:
            priv = str(rec.payload.get("privacy", ""))
            conf = str(rec.payload.get("confirmation_status", ""))
            mcat = str(rec.payload.get("memory_category", ""))
            if priv == PrivacyClassification.SENSITIVE_RESTRICTED.value or mcat in (
                MemoryCategory.RESTRICTED.value,
                MemoryCategory.TEMPORARY.value,
            ):
                return False, "SYNC_SENSITIVE_MEMORY_CLASSIFICATION"
            if conf != ConfirmationStatus.CONFIRMED.value:
                return False, "SYNC_UNCONFIRMED_MEMORY"

        return True, "OK"

    def validate_incoming_batch(
        self,
        envelope: SyncEnvelope,
        *,
        sender_node_id: str,
        hub_id: str,
        target_worker_node_id: str,
        boundary: WorkerSecurityBoundary,
        registry: Optional[DeviceRegistry],
        policy_engine: Optional[SyncPolicyEngine],
        config: SyncConfig,
        seen_batch_ids: Set[str],
        now: Optional[datetime] = None,
    ) -> Tuple[bool, str, str]:
        """Enforce all 13 Gate 7 mandatory security checks before applying any record."""
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

        if not config.enabled:
            return False, "SYNC_DISABLED", "Synchronization is disabled by worker configuration."

        # 1. Protocol version & expiry
        if envelope.protocol_version != "1.0":
            return False, "SYNC_PROTOCOL_VERSION", f"Unsupported sync protocol '{envelope.protocol_version}'."
        if envelope.is_expired(now=cur):
            return False, "SYNC_BATCH_EXPIRED", "Synchronization batch expired before processing."

        # 2 & 4. Authenticated Hub identity & target device binding
        if sender_node_id != hub_id or envelope.hub_id != hub_id or envelope.source_device_id != hub_id:
            return False, "INVALID_HUB_IDENTITY", "Untrusted Hub identity on synchronization batch."
        if envelope.target_device_id != target_worker_node_id:
            return False, "TARGET_DEVICE_MISMATCH", "Synchronization batch targets another device."

        # 3. Trusted device status
        if registry is not None:
            dev = registry.get_device(target_worker_node_id)
            if dev is None or dev.trust_state != DeviceTrustState.TRUSTED or dev.is_revoked:
                return False, "UNTRUSTED_OR_REVOKED_DEVICE", "Worker device is untrusted or revoked."

        # 10. Bounded batch & payload size limits
        if len(envelope.records) > config.max_batch_size:
            return (
                False,
                "SYNC_BATCH_SIZE_EXCEEDED",
                f"Batch record count ({len(envelope.records)}) exceeds max_batch_size ({config.max_batch_size}).",
            )
        wire_bytes = len(json.dumps(envelope.to_wire_dict(), default=str).encode("utf-8"))
        if wire_bytes > config.max_payload_bytes:
            return (
                False,
                "SYNC_PAYLOAD_SIZE_EXCEEDED",
                f"Batch payload ({wire_bytes} bytes) exceeds limit ({config.max_payload_bytes} bytes).",
            )

        # 11. Replay protection
        if envelope.batch_id in seen_batch_ids:
            return False, "SYNC_REPLAY_DETECTED", f"Duplicate synchronization batch_id '{envelope.batch_id}' rejected."

        # 12 & 13. EmergencyStop (must fail closed on STOPPED or UNKNOWN) + WorkerLease validity
        if boundary.emergency_stop_state != "CLEAR":
            return (
                False,
                "EMERGENCY_STOP_BLOCKED",
                f"EmergencyStop state is '{boundary.emergency_stop_state}'; synchronization halted.",
            )
        with boundary._lock:
            if boundary._lease is None or boundary._lease.revoked or boundary._lease.is_expired(now=cur):
                return False, "LEASE_MISSING_OR_EXPIRED", "Worker lacks an active Hub authorization lease."

        # 5. Centralized Hub SyncPolicy check (fail closed if unavailable or worker denied)
        if policy_engine is None:
            return False, "SYNC_POLICY_UNAVAILABLE", "Synchronization policy engine unavailable; failing closed."
        pol = policy_engine.get_policy(target_worker_node_id)
        if pol.revoked or not pol.enabled or envelope.category not in pol.allowed_categories:
            return (
                False,
                "SYNC_POLICY_DENIED",
                f"SyncPolicy denies category '{envelope.category.value}' for worker '{target_worker_node_id}'.",
            )
        if envelope.policy_version < pol.policy_version:
            return (
                False,
                "SYNC_STALE_POLICY_VERSION",
                f"Batch policy_version {envelope.policy_version} < authoritative {pol.policy_version}.",
            )
        if config.allowed_categories and envelope.category not in config.allowed_categories:
            return (
                False,
                "SYNC_CATEGORY_NOT_ENABLED",
                f"Worker SyncConfig does not allow category '{envelope.category.value}'.",
            )

        # Gate 5 approval token binding (node-bound & exact batch digest bound!)
        tok = envelope.approval_token
        if tok is None or boundary.hub_public_key is None:
            return False, "MISSING_SYNC_APPROVAL_TOKEN", "Gate 5 DistributedApprovalToken is required for sync."
        try:
            tok.verify_signature(boundary.hub_public_key)
        except Exception as exc:
            return False, "INVALID_SYNC_TOKEN_SIGNATURE", str(exc)
        if tok.is_expired(now=cur):
            return False, "SYNC_TOKEN_EXPIRED", "Synchronization approval token expired."
        if int(tok.emergency_stop_generation) <= boundary._last_stop_generation:
            return False, "TOKEN_INVALIDATED_BY_STOP", "Sync token predates EmergencyStop event."
        if tok.worker_node_id != target_worker_node_id or not safe_compare_hex(
            tok.worker_cert_fingerprint, boundary.worker_cert_fingerprint
        ):
            return False, "TOKEN_WORKER_MISMATCH", "Sync token is bound to another worker."
        if tok.approved_capability != f"sync.{envelope.category.value.lower()}":
            return False, "TOKEN_CATEGORY_MISMATCH", "Sync token capability does not match category."
        from jarvis.security.models import canonical_args_digest

        expected_digest = canonical_args_digest(envelope.batch_arguments_summary())
        if not safe_compare_hex(tok.args_digest, expected_digest):
            return False, "TOKEN_ARGS_TAMPERED", "Sync token digest does not match batch records."

        # 6-9. Validate each record's structure, category match, version & content digest
        for rec in envelope.records:
            rec.validate_structure()
            if rec.category != envelope.category:
                return False, "SYNC_CATEGORY_MISMATCH", f"Record '{rec.record_id}' category mismatch."

        return True, "AUTHORIZED", "Batch verified."
