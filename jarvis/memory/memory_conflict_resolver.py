"""Conflict detection and resolution protecting confirmed memories from silent overwrites."""

from __future__ import annotations

import re
import uuid
from typing import Optional

from jarvis.memory.exceptions import InvalidMemoryError, MemoryNotFoundError
from jarvis.memory.memory_provenance import build_provenance_summary, compute_grounded_confidence
from jarvis.memory.memory_repository import StructuredMemoryRepository
from jarvis.memory.models import (
    ConfirmationStatus,
    MemoryConflict,
    MemoryRecord,
    MemoryStatus,
    SourceType,
)


def _norm_tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9_]+", (text or "").lower()))


def _digit_tokens(text: str) -> set[str]:
    return set(re.findall(r"\b\d+\b", text or ""))


class MemoryConflictResolver:
    """Detects factual/preference conflicts and resolves them transparently with versioning."""

    def __init__(self, repository: StructuredMemoryRepository) -> None:
        self.repository = repository

    def detect_conflict(self, candidate: MemoryRecord) -> Optional[MemoryConflict]:
        """Check whether candidate contradicts an existing active/confirmed memory."""
        if candidate.category.value in ("EPISODIC", "TEMPORARY"):
            # Chronological episodes are appended rather than treated as overriding conflicts
            return None

        existing_list = self.repository.list_memories(
            categories=[candidate.category],
            statuses=[MemoryStatus.ACTIVE, MemoryStatus.CONFLICTED],
            project_id=candidate.project_id or None,
            include_restricted=True,
            limit=100,
        )

        cand_pref_key = str(candidate.structured_data.get("preference_key", "")).strip().lower()
        cand_title_norm = " ".join(candidate.title.lower().split())
        cand_content_norm = " ".join(candidate.content.lower().split())

        for existing in existing_list:
            if existing.memory_id == candidate.memory_id:
                continue
            if existing.content_hash == candidate.content_hash:
                continue  # Exact duplicate handled separately

            existing_pref_key = str(existing.structured_data.get("preference_key", "")).strip().lower()
            existing_title_norm = " ".join(existing.title.lower().split())
            existing_content_norm = " ".join(existing.content.lower().split())

            reason = ""
            # 1. Preference key collision with different value
            if cand_pref_key and existing_pref_key and cand_pref_key == existing_pref_key:
                if existing_content_norm != cand_content_norm:
                    reason = f"Conflicting preference for '{cand_pref_key}'"

            # 2. Same normalized title/topic with diverging content
            elif cand_title_norm == existing_title_norm and existing_content_norm != cand_content_norm:
                reason = f"Same topic '{existing.title}' has different stored statement"

            # 3. High token overlap in title + diverging content on confirmed fact
            elif existing.confirmation_status == ConfirmationStatus.CONFIRMED:
                d1, d2 = _digit_tokens(existing.title), _digit_tokens(candidate.title)
                if d1 != d2:
                    continue
                t1, t2 = _norm_tokens(existing.title), _norm_tokens(candidate.title)
                if t1 and t2:
                    jaccard = len(t1 & t2) / float(len(t1 | t2))
                    if jaccard >= 0.70 and existing_content_norm != cand_content_norm:
                        reason = f"Contradicts confirmed memory '{existing.title}'"

            if reason:
                conflict = MemoryConflict(
                    conflict_id=f"mconf_{uuid.uuid4().hex[:12]}",
                    existing_memory_id=existing.memory_id,
                    candidate_title=candidate.title,
                    candidate_content=candidate.content,
                    candidate_source_type=candidate.source_type,
                    candidate_source_ref=candidate.source_ref,
                    candidate_confidence=candidate.confidence,
                    reason=reason,
                )
                return conflict

        return None

    def resolve_conflict(
        self,
        conflict_id: str,
        decision: str,
        notes: str = "",
    ) -> MemoryRecord:
        """Resolve an open conflict using user-approved strategy.

        Supported decisions: KEEP_EXISTING | ACCEPT_CANDIDATE | KEEP_BOTH
        """
        conflict = self.repository.get_conflict(conflict_id)
        if not conflict:
            raise MemoryNotFoundError(f"Conflict '{conflict_id}' not found.")
        if conflict.status != "OPEN":
            raise InvalidMemoryError(f"Conflict '{conflict_id}' is already resolved ({conflict.status}).")

        existing = self.repository.get_memory(conflict.existing_memory_id)
        if not existing:
            raise MemoryNotFoundError(f"Existing memory '{conflict.existing_memory_id}' not found.")

        norm_decision = decision.strip().upper()
        if norm_decision not in ("KEEP_EXISTING", "ACCEPT_CANDIDATE", "KEEP_BOTH"):
            raise InvalidMemoryError(
                f"Invalid conflict resolution decision '{decision}'. "
                "Use KEEP_EXISTING, ACCEPT_CANDIDATE, or KEEP_BOTH."
            )

        if norm_decision == "KEEP_EXISTING":
            self.repository.update_conflict_status(
                conflict_id, "RESOLVED_KEEP_EXISTING", notes or "Retained existing memory"
            )
            self.repository.log_memory_audit(
                "conflict_resolved", existing.memory_id, "OK", f"{conflict_id}: KEEP_EXISTING"
            )
            return existing

        if norm_decision == "ACCEPT_CANDIDATE":
            existing.title = conflict.candidate_title
            existing.content = conflict.candidate_content
            existing.source_type = SourceType.USER_CONFIRMED
            existing.source_ref = conflict.candidate_source_ref or existing.source_ref
            existing.confirmation_status = ConfirmationStatus.CONFIRMED
            existing.confidence = compute_grounded_confidence(
                SourceType.USER_CONFIRMED, ConfirmationStatus.CONFIRMED
            )
            existing.status = MemoryStatus.ACTIVE
            existing.provenance_summary = build_provenance_summary(
                existing.source, existing.source_type, existing.source_ref, existing.confirmation_status
            )
            updated = self.repository.update_memory(
                existing, create_version_snapshot=True, change_reason=f"conflict_accepted:{conflict_id}"
            )
            self.repository.update_conflict_status(
                conflict_id, "RESOLVED_ACCEPT_CANDIDATE", notes or "Accepted candidate memory as new version"
            )
            self.repository.log_memory_audit(
                "conflict_resolved", updated.memory_id, "OK", f"{conflict_id}: ACCEPT_CANDIDATE"
            )
            return updated

        # KEEP_BOTH: preserve existing and create a distinct linked memory
        new_rec = MemoryRecord(
            memory_id=f"mem_{uuid.uuid4().hex[:12]}",
            category=existing.category,
            title=conflict.candidate_title,
            content=conflict.candidate_content,
            source="user",
            source_type=SourceType.USER_CONFIRMED,
            source_ref=conflict.candidate_source_ref,
            project_id=existing.project_id,
            entity=existing.entity,
            confidence=compute_grounded_confidence(SourceType.USER_CONFIRMED, ConfirmationStatus.CONFIRMED),
            importance=existing.importance,
            status=MemoryStatus.ACTIVE,
            privacy=existing.privacy,
            confirmation_status=ConfirmationStatus.CONFIRMED,
            provenance_summary=build_provenance_summary(
                "user", SourceType.USER_CONFIRMED, conflict.candidate_source_ref, ConfirmationStatus.CONFIRMED
            ),
            related_memory_ids=[existing.memory_id],
            tags=list(existing.tags),
        )
        created = self.repository.create_memory(new_rec, change_reason=f"conflict_keep_both:{conflict_id}")
        if created.memory_id not in existing.related_memory_ids:
            existing.related_memory_ids.append(created.memory_id)
            self.repository.update_memory(existing, create_version_snapshot=False)
        self.repository.update_conflict_status(
            conflict_id, "RESOLVED_KEEP_BOTH", notes or "Preserved both memories with bidirectional link"
        )
        self.repository.log_memory_audit(
            "conflict_resolved", created.memory_id, "OK", f"{conflict_id}: KEEP_BOTH"
        )
        return created
