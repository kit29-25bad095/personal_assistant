"""Idempotent migration importing legacy notes into structured T9 memory records."""

from __future__ import annotations

import logging
from typing import Optional

from jarvis.memory.memory_extractor import MemoryExtractor
from jarvis.memory.memory_policy import MemoryPolicy
from jarvis.memory.memory_repository import StructuredMemoryRepository
from jarvis.memory.models import SourceType
from jarvis.memory.repository import MemoryRepository

logger = logging.getLogger("jarvis.memory.migration")


class MemoryMigrator:
    """Migrates legacy notes into structured memories cleanly without duplication."""

    def __init__(
        self,
        legacy_repo: MemoryRepository,
        structured_repo: StructuredMemoryRepository,
        extractor: Optional[MemoryExtractor] = None,
        policy: Optional[MemoryPolicy] = None,
    ) -> None:
        self.legacy_repo = legacy_repo
        self.structured_repo = structured_repo
        self.policy = policy or MemoryPolicy()
        self.extractor = extractor or MemoryExtractor(self.policy)

    def migrate_legacy_notes(self, limit: int = 200) -> int:
        """Idempotently import unmigrated legacy `notes` into structured `memories`."""
        imported = 0
        notes = self.legacy_repo.list_notes(limit=limit)
        for note in notes:
            ref = f"note:{note['id']}"
            if self.structured_repo.find_by_source_ref(ref) is not None:
                continue
            tags = [t.strip() for t in str(note.get("tags") or "").split(",") if t.strip()]
            ext = self.extractor.extract_from_text(
                str(note.get("content") or ""),
                source="legacy_notes",
                source_type=SourceType.IMPORTED_NOTE,
                source_ref=ref,
                explicit_title=str(note.get("title") or "").strip() or None,
                explicit_tags=tags or None,
            )
            if not ext.accepted:
                continue
            rec = ext.accepted[0].record
            if self.structured_repo.find_by_hash(rec.content_hash) is not None:
                continue
            try:
                self.policy.validate_memory_write(
                    category=rec.category,
                    title=rec.title,
                    content=rec.content,
                    source_type=rec.source_type,
                    privacy=rec.privacy,
                    current_count=self.structured_repo.count_memories(),
                )
                self.structured_repo.create_memory(rec, change_reason="legacy_note_migration")
                imported += 1
            except Exception as exc:
                logger.debug(f"Skipped legacy note #{note['id']} during migration: {exc}")
        return imported
