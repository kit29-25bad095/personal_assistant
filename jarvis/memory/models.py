"""Typed data models and enumerations for Phase T9 Persistent Memory Evolution."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional


class MemoryCategory(str, Enum):
    """Typed memory taxonomy."""

    PROFILE = "PROFILE"
    PREFERENCE = "PREFERENCE"
    PROJECT = "PROJECT"
    EPISODIC = "EPISODIC"
    TASK = "TASK"
    PROCEDURAL = "PROCEDURAL"
    TEMPORARY = "TEMPORARY"
    RESTRICTED = "RESTRICTED"


class SourceType(str, Enum):
    """Traceable origin classifying evidence authority."""

    EXPLICIT_USER_STATEMENT = "EXPLICIT_USER_STATEMENT"
    USER_CONFIRMED = "USER_CONFIRMED"
    IMPORTED_NOTE = "IMPORTED_NOTE"
    TASK_RESULT = "TASK_RESULT"
    SYSTEM_EVENT = "SYSTEM_EVENT"
    AI_INFERENCE = "AI_INFERENCE"
    AI_SUMMARY = "AI_SUMMARY"
    USER_APPROVED_WORKFLOW = "USER_APPROVED_WORKFLOW"


class PrivacyClassification(str, Enum):
    """Data governance sensitivity tiers."""

    PUBLIC_INTERNAL = "PUBLIC_INTERNAL"
    PERSONAL = "PERSONAL"
    SENSITIVE_RESTRICTED = "SENSITIVE_RESTRICTED"


class MemoryStatus(str, Enum):
    """Lifecycle states for structured memories."""

    CANDIDATE = "CANDIDATE"
    ACTIVE = "ACTIVE"
    CONFLICTED = "CONFLICTED"
    ARCHIVED = "ARCHIVED"
    EXPIRED = "EXPIRED"
    REJECTED = "REJECTED"
    SUPERSEDED = "SUPERSEDED"


class ConfirmationStatus(str, Enum):
    """User verification state."""

    UNCONFIRMED = "UNCONFIRMED"
    CONFIRMED = "CONFIRMED"
    REJECTED = "REJECTED"


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def compute_content_hash(category: str, project_id: str, title: str, content: str) -> str:
    """Generate a stable normalized SHA-256 hash for exact deduplication."""
    norm = "|".join(
        [
            (category or "").strip().upper(),
            (project_id or "").strip().lower(),
            " ".join((title or "").strip().lower().split()),
            " ".join((content or "").strip().lower().split()),
        ]
    )
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


@dataclass
class MemoryRecord:
    """Authoritative structured memory record persisted in SQLite."""

    memory_id: str
    category: MemoryCategory
    title: str
    content: str
    source: str = "user"
    source_type: SourceType = SourceType.EXPLICIT_USER_STATEMENT
    source_ref: str = ""
    project_id: str = ""
    entity: str = ""
    structured_data: Dict[str, Any] = field(default_factory=dict)
    confidence: float = 0.85
    importance: float = 0.5
    status: MemoryStatus = MemoryStatus.ACTIVE
    privacy: PrivacyClassification = PrivacyClassification.PERSONAL
    confirmation_status: ConfirmationStatus = ConfirmationStatus.UNCONFIRMED
    provenance_summary: str = ""
    version: int = 1
    previous_version_id: Optional[str] = None
    related_memory_ids: List[str] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)
    retrieval_metadata: Dict[str, Any] = field(default_factory=dict)
    embedding_ref: Optional[str] = None
    content_hash: str = ""
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    accessed_at: Optional[str] = None
    expires_at: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.content_hash:
            self.content_hash = compute_content_hash(
                self.category.value, self.project_id, self.title, self.content
            )

    def is_confirmed(self) -> bool:
        return self.confirmation_status == ConfirmationStatus.CONFIRMED

    def is_inferred(self) -> bool:
        return self.source_type in (SourceType.AI_INFERENCE, SourceType.AI_SUMMARY)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "category": self.category.value,
            "title": self.title,
            "content": self.content,
            "source": self.source,
            "source_type": self.source_type.value,
            "source_ref": self.source_ref,
            "project_id": self.project_id,
            "entity": self.entity,
            "structured_data": dict(self.structured_data),
            "confidence": round(float(self.confidence), 4),
            "importance": round(float(self.importance), 4),
            "status": self.status.value,
            "privacy": self.privacy.value,
            "confirmation_status": self.confirmation_status.value,
            "provenance_summary": self.provenance_summary,
            "version": self.version,
            "previous_version_id": self.previous_version_id,
            "related_memory_ids": list(self.related_memory_ids),
            "tags": list(self.tags),
            "retrieval_metadata": dict(self.retrieval_metadata),
            "embedding_ref": self.embedding_ref,
            "content_hash": self.content_hash,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "accessed_at": self.accessed_at,
            "expires_at": self.expires_at,
        }


@dataclass
class MemoryVersion:
    """Immutable historical snapshot of a memory version."""

    version_id: str
    memory_id: str
    version: int
    title: str
    content: str
    structured_data: Dict[str, Any] = field(default_factory=dict)
    source_type: SourceType = SourceType.EXPLICIT_USER_STATEMENT
    source_ref: str = ""
    confidence: float = 0.85
    confirmation_status: ConfirmationStatus = ConfirmationStatus.UNCONFIRMED
    change_reason: str = ""
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version_id": self.version_id,
            "memory_id": self.memory_id,
            "version": self.version,
            "title": self.title,
            "content": self.content,
            "structured_data": dict(self.structured_data),
            "source_type": self.source_type.value,
            "source_ref": self.source_ref,
            "confidence": round(float(self.confidence), 4),
            "confirmation_status": self.confirmation_status.value,
            "change_reason": self.change_reason,
            "created_at": self.created_at,
        }


@dataclass
class MemoryConflict:
    """Conflict tracking record when a new candidate contradicts an active/confirmed record."""

    conflict_id: str
    existing_memory_id: str
    candidate_title: str
    candidate_content: str
    candidate_source_type: SourceType
    candidate_source_ref: str = ""
    candidate_confidence: float = 0.5
    reason: str = ""
    status: str = "OPEN"  # OPEN, RESOLVED_KEEP_EXISTING, RESOLVED_ACCEPT_CANDIDATE, RESOLVED_KEEP_BOTH
    resolution_notes: str = ""
    created_at: str = field(default_factory=utc_now_iso)
    resolved_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "conflict_id": self.conflict_id,
            "existing_memory_id": self.existing_memory_id,
            "candidate_title": self.candidate_title,
            "candidate_content": self.candidate_content,
            "candidate_source_type": self.candidate_source_type.value,
            "candidate_source_ref": self.candidate_source_ref,
            "candidate_confidence": round(float(self.candidate_confidence), 4),
            "reason": self.reason,
            "status": self.status,
            "resolution_notes": self.resolution_notes,
            "created_at": self.created_at,
            "resolved_at": self.resolved_at,
        }


@dataclass
class MemoryQuery:
    """Bounded contextual search query specification."""

    text: str = ""
    categories: Optional[List[MemoryCategory]] = None
    project_id: Optional[str] = None
    tags: Optional[List[str]] = None
    statuses: Optional[List[MemoryStatus]] = None
    include_restricted: bool = False
    include_expired: bool = False
    include_archived: bool = False
    min_confidence: float = 0.0
    since_iso: Optional[str] = None
    until_iso: Optional[str] = None
    top_k: int = 10
    max_chars: int = 2400
    use_semantic: bool = True


@dataclass
class ScoredMemory:
    """Memory record enriched with deterministic retrieval scoring breakdown."""

    record: MemoryRecord
    total_score: float
    lexical_score: float = 0.0
    semantic_score: float = 0.0
    recency_score: float = 0.0
    confidence_score: float = 0.0
    importance_score: float = 0.0
    project_boost: float = 0.0
    match_reasons: List[str] = field(default_factory=list)


@dataclass
class RetrievalDiagnostics:
    """Observability metrics describing a single memory retrieval pass."""

    query_text: str
    total_candidates: int = 0
    returned_count: int = 0
    fts_used: bool = False
    semantic_used: bool = False
    semantic_fallback_reason: str = ""
    filtered_restricted_count: int = 0
    truncated_by_budget: bool = False
    context_chars_used: int = 0


@dataclass
class MemoryStats:
    """Summary inventory and storage health statistics."""

    total_memories: int = 0
    active_memories: int = 0
    candidate_memories: int = 0
    archived_memories: int = 0
    expired_memories: int = 0
    conflicted_memories: int = 0
    restricted_memories: int = 0
    open_conflicts: int = 0
    embedded_count: int = 0
    by_category: Dict[str, int] = field(default_factory=dict)
    by_source_type: Dict[str, int] = field(default_factory=dict)
    fts_available: bool = True
    semantic_available: bool = False
    semantic_model: str = ""
    semantic_status_message: str = ""
