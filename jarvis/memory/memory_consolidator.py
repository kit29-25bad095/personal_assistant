"""Bounded memory consolidation: deduplication, relation linking, and project summary derivation."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from jarvis.memory.memory_provenance import build_provenance_summary, compute_grounded_confidence
from jarvis.memory.memory_repository import StructuredMemoryRepository
from jarvis.memory.models import (
    ConfirmationStatus,
    MemoryCategory,
    MemoryRecord,
    MemoryStatus,
    PrivacyClassification,
    SourceType,
)


@dataclass
class ConsolidationReport:
    """Bounded audit output from a consolidation sweep."""

    scanned_count: int = 0
    duplicates_merged: int = 0
    relations_linked: int = 0
    project_summaries_updated: int = 0
    skipped_confirmed: int = 0
    details: List[str] = field(default_factory=list)


def _token_set(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9_]{3,}", (text or "").lower()))


class MemoryConsolidator:
    """Detects duplicates/overlaps and groups project memories without erasing confirmed facts."""

    def __init__(self, repository: StructuredMemoryRepository, max_batch: int = 200) -> None:
        self.repository = repository
        self.max_batch = max_batch

    def run_consolidation(self, project_id: Optional[str] = None) -> ConsolidationReport:
        """Execute one bounded consolidation sweep over active non-restricted memories."""
        report = ConsolidationReport()
        records = self.repository.list_memories(
            statuses=[MemoryStatus.ACTIVE, MemoryStatus.CANDIDATE],
            project_id=project_id,
            include_restricted=False,
            limit=self.max_batch,
        )
        report.scanned_count = len(records)

        seen_by_hash: Dict[str, MemoryRecord] = {}
        active_list: List[MemoryRecord] = []

        for rec in records:
            # 1. Exact duplicate cleanup (never delete confirmed records)
            if rec.content_hash in seen_by_hash:
                keeper = seen_by_hash[rec.content_hash]
                if rec.confirmation_status == ConfirmationStatus.CONFIRMED and not keeper.is_confirmed():
                    # Swap so confirmed record is retained
                    seen_by_hash[rec.content_hash] = rec
                    rec, keeper = keeper, rec
                if rec.confirmation_status == ConfirmationStatus.CONFIRMED:
                    report.skipped_confirmed += 1
                    continue
                rec.status = MemoryStatus.SUPERSEDED
                rec.retrieval_metadata["superseded_by"] = keeper.memory_id
                self.repository.update_memory(
                    rec, create_version_snapshot=True, change_reason=f"dedup_superseded_by:{keeper.memory_id}"
                )
                self.repository.delete_embedding(rec.memory_id)
                report.duplicates_merged += 1
                report.details.append(f"Superseded duplicate {rec.memory_id} -> {keeper.memory_id}")
            else:
                seen_by_hash[rec.content_hash] = rec
                active_list.append(rec)

        # 2. Link closely related memories (token overlap >= 0.45 within same project/category)
        n = len(active_list)
        tokens_cache = {r.memory_id: _token_set(f"{r.title} {r.content}") for r in active_list}
        for i in range(n):
            a = active_list[i]
            ta = tokens_cache[a.memory_id]
            if not ta:
                continue
            for j in range(i + 1, min(n, i + 40)):
                b = active_list[j]
                if a.category != b.category and (not a.project_id or a.project_id != b.project_id):
                    continue
                tb = tokens_cache[b.memory_id]
                if not tb:
                    continue
                overlap = len(ta & tb) / float(len(ta | tb))
                if overlap >= 0.45 and b.memory_id not in a.related_memory_ids:
                    a.related_memory_ids = (a.related_memory_ids + [b.memory_id])[:10]
                    b.related_memory_ids = (b.related_memory_ids + [a.memory_id])[:10]
                    self.repository.update_memory(a, create_version_snapshot=False)
                    self.repository.update_memory(b, create_version_snapshot=False)
                    report.relations_linked += 1

        # 3. Derive bounded unconfirmed AI summary per project if >= 3 non-summary project records exist
        by_project: Dict[str, List[MemoryRecord]] = {}
        for rec in active_list:
            if rec.project_id and rec.category == MemoryCategory.PROJECT and rec.source_type != SourceType.AI_SUMMARY:
                by_project.setdefault(rec.project_id.lower(), []).append(rec)

        for pid, proj_items in by_project.items():
            if len(proj_items) < 3:
                continue
            summary_ref = f"project_summary:{pid}"
            existing_sum = self.repository.find_by_source_ref(summary_ref)
            bullet_facts = [
                f"{item.title} [{item.source_type.value}]"
                for item in proj_items[:6]
            ]
            summary_text = (
                f"Consolidated project overview for '{pid}' derived from {len(proj_items)} stored records: "
                + "; ".join(bullet_facts)
            )
            if existing_sum is None:
                sum_rec = MemoryRecord(
                    memory_id=f"mem_{uuid.uuid4().hex[:12]}",
                    category=MemoryCategory.PROJECT,
                    title=f"Project '{pid}' Consolidated Summary",
                    content=summary_text,
                    source="memory_consolidator",
                    source_type=SourceType.AI_SUMMARY,
                    source_ref=summary_ref,
                    project_id=pid,
                    entity=pid,
                    confidence=compute_grounded_confidence(
                        SourceType.AI_SUMMARY, ConfirmationStatus.UNCONFIRMED
                    ),
                    importance=0.60,
                    status=MemoryStatus.ACTIVE,
                    privacy=PrivacyClassification.PUBLIC_INTERNAL,
                    confirmation_status=ConfirmationStatus.UNCONFIRMED,
                    provenance_summary=build_provenance_summary(
                        "memory_consolidator",
                        SourceType.AI_SUMMARY,
                        summary_ref,
                        ConfirmationStatus.UNCONFIRMED,
                    ),
                    related_memory_ids=[x.memory_id for x in proj_items[:6]],
                    tags=["project", pid, "summary"],
                )
                self.repository.create_memory(sum_rec, change_reason="project_consolidation_summary")
                report.project_summaries_updated += 1
            elif existing_sum.content != summary_text and not existing_sum.is_confirmed():
                existing_sum.content = summary_text
                existing_sum.related_memory_ids = [x.memory_id for x in proj_items[:6]]
                self.repository.update_memory(
                    existing_sum, create_version_snapshot=True, change_reason="project_summary_refresh"
                )
                report.project_summaries_updated += 1

        self.repository.log_memory_audit(
            "consolidation_sweep",
            project_id or "ALL",
            "OK",
            f"scanned={report.scanned_count}, merged={report.duplicates_merged}, linked={report.relations_linked}",
        )
        return report
