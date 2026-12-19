"""Deterministic version & source-aware sync conflict detection & non-destructive resolution (Gate 7)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Optional

from jarvis.distributed.sync.sync_models import (
    SUPPORTED_SYNC_RECORD_SCHEMA_VERSION,
    SyncConflict,
    SyncConflictStatus,
    SyncConflictStrategy,
    SyncRecord,
    SyncRecordCategory,
)


class ConflictAction(str):
    APPLY_INSERT = "APPLY_INSERT"
    APPLY_UPDATE = "APPLY_UPDATE"
    DUPLICATE_NOOP = "DUPLICATE_NOOP"
    CONFLICT_PRESERVED = "CONFLICT_PRESERVED"
    REJECT_STALE = "REJECT_STALE"
    REJECT_UNSUPPORTED_SCHEMA = "REJECT_UNSUPPORTED_SCHEMA"


@dataclass(frozen=True)
class ConflictDecision:
    action: str
    reason: str
    conflict: Optional[SyncConflict] = None
    winner_record: Optional[SyncRecord] = None


class SyncConflictResolver:
    """Deterministic conflict detector that never silently overwrites conflicting user data."""

    def evaluate(
        self,
        *,
        local_record: Optional[SyncRecord],
        incoming: SyncRecord,
        local_dirty: bool = False,
        strategy: SyncConflictStrategy = SyncConflictStrategy.PRESERVE_FOR_REVIEW,
    ) -> ConflictDecision:
        if int(incoming.schema_version) != SUPPORTED_SYNC_RECORD_SCHEMA_VERSION:
            conflict = SyncConflict(
                conflict_id=f"sconf_{uuid.uuid4().hex[:12]}",
                record_id=incoming.record_id,
                category=incoming.category,
                conflict_reason=f"Unsupported schema_version {incoming.schema_version}.",
                local_record=local_record.to_wire_dict() if local_record else None,
                remote_record=incoming.to_wire_dict(),
                resolution_strategy=SyncConflictStrategy.PRESERVE_FOR_REVIEW,
                status=SyncConflictStatus.PENDING_USER_REVIEW,
            )
            return ConflictDecision(
                action=ConflictAction.REJECT_UNSUPPORTED_SCHEMA,
                reason=conflict.conflict_reason,
                conflict=conflict,
            )

        if local_record is None:
            return ConflictDecision(
                action=ConflictAction.APPLY_INSERT,
                reason="New synchronized record inserted cleanly.",
                winner_record=incoming,
            )

        # 1. Exact duplicate detection (same version + same content digest)
        if incoming.version == local_record.version and incoming.content_digest == local_record.content_digest:
            return ConflictDecision(
                action=ConflictAction.DUPLICATE_NOOP,
                reason="Duplicate synchronized record version and digest ignored safely.",
            )

        # 2. Same version with divergent payload/digest -> deterministic conflict!
        if incoming.version == local_record.version and incoming.content_digest != local_record.content_digest:
            reason = (
                f"Concurrent modification on same version v{incoming.version} "
                f"(local digest {local_record.content_digest[:10]} != incoming {incoming.content_digest[:10]})."
            )
            return self._resolve_or_preserve(
                local_record=local_record,
                incoming=incoming,
                reason=reason,
                strategy=strategy,
            )

        # 3. Stale or out-of-order version received (incoming.version < local.version)
        if incoming.version < local_record.version:
            if local_dirty:
                return self._resolve_or_preserve(
                    local_record=local_record,
                    incoming=incoming,
                    reason=f"Out-of-order/stale incoming v{incoming.version} conflicts with modified local v{local_record.version}.",
                    strategy=strategy,
                )
            return ConflictDecision(
                action=ConflictAction.REJECT_STALE,
                reason=f"Stale version v{incoming.version} < local v{local_record.version} ignored.",
            )

        # 4. Higher incoming version while local device also has unacknowledged dirty modifications
        if incoming.version > local_record.version and local_dirty and incoming.base_version < local_record.version:
            return self._resolve_or_preserve(
                local_record=local_record,
                incoming=incoming,
                reason=(
                    f"Concurrent offline edit detected: local dirty v{local_record.version} vs "
                    f"incoming v{incoming.version} (base_version={incoming.base_version})."
                ),
                strategy=strategy,
            )

        # 5. Clean monotonic update
        return ConflictDecision(
            action=ConflictAction.APPLY_UPDATE,
            reason=f"Version v{local_record.version} -> v{incoming.version} applied deterministically.",
            winner_record=incoming,
        )

    @staticmethod
    def _resolve_or_preserve(
        *,
        local_record: SyncRecord,
        incoming: SyncRecord,
        reason: str,
        strategy: SyncConflictStrategy,
    ) -> ConflictDecision:
        if (
            strategy == SyncConflictStrategy.HUB_AUTHORITATIVE
            and incoming.category in (SyncRecordCategory.SYNC_METADATA, SyncRecordCategory.APPROVED_CONFIGURATION)
        ):
            conflict = SyncConflict(
                conflict_id=f"sconf_{uuid.uuid4().hex[:12]}",
                record_id=incoming.record_id,
                category=incoming.category,
                conflict_reason=reason,
                local_record=local_record.to_wire_dict(),
                remote_record=incoming.to_wire_dict(),
                resolution_strategy=strategy,
                status=SyncConflictStatus.RESOLVED_HUB_WINS,
                resolved_by="policy:HUB_AUTHORITATIVE",
            )
            return ConflictDecision(
                action=ConflictAction.APPLY_UPDATE,
                reason=reason + " Resolved deterministically via HUB_AUTHORITATIVE policy.",
                conflict=conflict,
                winner_record=incoming,
            )

        conflict = SyncConflict(
            conflict_id=f"sconf_{uuid.uuid4().hex[:12]}",
            record_id=incoming.record_id,
            category=incoming.category,
            conflict_reason=reason,
            local_record=local_record.to_wire_dict(),
            remote_record=incoming.to_wire_dict(),
            resolution_strategy=SyncConflictStrategy.PRESERVE_FOR_REVIEW,
            status=SyncConflictStatus.PENDING_USER_REVIEW,
        )
        return ConflictDecision(
            action=ConflictAction.CONFLICT_PRESERVED,
            reason=reason,
            conflict=conflict,
        )
