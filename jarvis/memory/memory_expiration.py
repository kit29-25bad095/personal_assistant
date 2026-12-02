"""Category-aware memory expiration and retention enforcement."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from jarvis.memory.memory_policy import MemoryPolicyConfig
from jarvis.memory.memory_repository import StructuredMemoryRepository
from jarvis.memory.models import (
    ConfirmationStatus,
    MemoryCategory,
    MemoryStatus,
)


@dataclass
class RetentionSweepResult:
    """Audit summary returned by retention enforcement."""

    expired_count: int = 0
    archived_count: int = 0
    embeddings_pruned: int = 0
    preserved_confirmed: int = 0


class MemoryExpirationManager:
    """Enforces TTL expiration on temporary memories and safe archival rules per category."""

    def __init__(
        self,
        repository: StructuredMemoryRepository,
        policy_config: Optional[MemoryPolicyConfig] = None,
    ) -> None:
        self.repository = repository
        self.config = policy_config or MemoryPolicyConfig()

    def run_retention_sweep(self, now: Optional[datetime] = None) -> RetentionSweepResult:
        """Process expired temporary records and age out stale unconfirmed episodes."""
        now_dt = now or datetime.now(timezone.utc)
        res = RetentionSweepResult()

        candidates = self.repository.list_memories(
            statuses=[MemoryStatus.ACTIVE, MemoryStatus.CANDIDATE],
            include_restricted=True,
            limit=500,
        )

        episodic_cutoff = now_dt - timedelta(days=max(1, self.config.episodic_archive_days))

        for rec in candidates:
            # 1. Explicit expiration timestamp check (Temporary or time-boxed entries)
            if rec.expires_at:
                try:
                    exp_dt = datetime.fromisoformat(rec.expires_at)
                    if exp_dt.tzinfo is None:
                        exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                    if exp_dt <= now_dt:
                        rec.status = MemoryStatus.EXPIRED
                        self.repository.update_memory(
                            rec, create_version_snapshot=False, change_reason="ttl_expired"
                        )
                        if self.repository.delete_embedding(rec.memory_id):
                            res.embeddings_pruned += 1
                        res.expired_count += 1
                        continue
                except ValueError:
                    pass

            # 2. Never delete/expire long-term confirmed memories simply for age
            if rec.confirmation_status == ConfirmationStatus.CONFIRMED and rec.category in (
                MemoryCategory.PROFILE,
                MemoryCategory.PREFERENCE,
                MemoryCategory.PROJECT,
                MemoryCategory.PROCEDURAL,
            ):
                res.preserved_confirmed += 1
                continue

            # 3. Episodic aging -> ARCHIVED (preserves history safely without polluting active context)
            if rec.category == MemoryCategory.EPISODIC and not rec.is_confirmed():
                try:
                    upd_dt = datetime.fromisoformat(rec.updated_at)
                    if upd_dt.tzinfo is None:
                        upd_dt = upd_dt.replace(tzinfo=timezone.utc)
                    if upd_dt <= episodic_cutoff:
                        rec.status = MemoryStatus.ARCHIVED
                        self.repository.update_memory(
                            rec, create_version_snapshot=False, change_reason="episodic_archive_policy"
                        )
                        res.archived_count += 1
                except ValueError:
                    pass

        if res.expired_count or res.archived_count:
            self.repository.log_memory_audit(
                "retention_sweep",
                "SYSTEM",
                "OK",
                f"expired={res.expired_count}, archived={res.archived_count}, embeddings_pruned={res.embeddings_pruned}",
            )
        return res
