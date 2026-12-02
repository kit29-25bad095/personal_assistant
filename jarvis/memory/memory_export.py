"""Bounded privacy-safe memory export and validated import utilities."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from jarvis.memory.exceptions import InvalidMemoryError, MemoryPolicyViolationError
from jarvis.memory.memory_extractor import MemoryExtractor
from jarvis.memory.memory_policy import MemoryPolicy
from jarvis.memory.memory_repository import StructuredMemoryRepository
from jarvis.memory.models import (
    MemoryCategory,
    MemoryStatus,
    PrivacyClassification,
    SourceType,
    utc_now_iso,
)


@dataclass
class ImportReport:
    """Result summary from importing structured memory payloads."""

    imported_count: int = 0
    skipped_duplicates: int = 0
    rejected_count: int = 0
    errors: List[str] = field(default_factory=list)


class MemoryPortabilityManager:
    """Handles bounded JSON export and policy-screened import of memory records."""

    EXPORT_SCHEMA_VERSION = 1

    def __init__(
        self,
        repository: StructuredMemoryRepository,
        policy: Optional[MemoryPolicy] = None,
        extractor: Optional[MemoryExtractor] = None,
    ) -> None:
        self.repository = repository
        self.policy = policy or MemoryPolicy()
        self.extractor = extractor or MemoryExtractor(self.policy)

    def export_json(
        self,
        *,
        include_restricted: bool = False,
        explicit_restricted_unlock: bool = False,
        project_id: Optional[str] = None,
        limit: int = 500,
    ) -> str:
        """Serialize bounded memory records to JSON while guarding restricted items."""
        if include_restricted and not explicit_restricted_unlock:
            raise MemoryPolicyViolationError(
                "Exporting RESTRICTED memories requires explicit unlock confirmation."
            )

        bounded_limit = max(1, min(limit, self.policy.config.max_export_records))
        records = self.repository.list_memories(
            project_id=project_id,
            include_restricted=include_restricted,
            limit=bounded_limit,
        )

        exported_items: List[Dict[str, Any]] = []
        for rec in records:
            item = rec.to_dict()
            # Double-scrub in case legacy text contains patterns
            item["title"] = self.policy.redact_secrets(item["title"])
            item["content"] = self.policy.redact_secrets(item["content"])
            exported_items.append(item)

        payload = {
            "schema_version": self.EXPORT_SCHEMA_VERSION,
            "exported_at": utc_now_iso(),
            "count": len(exported_items),
            "restricted_included": bool(include_restricted),
            "memories": exported_items,
        }
        self.repository.log_memory_audit(
            "memory_export",
            project_id or "ALL",
            "OK",
            f"exported={len(exported_items)} restricted={include_restricted}",
        )
        return json.dumps(payload, indent=2, ensure_ascii=False)

    def import_json(
        self,
        raw_json: str,
        *,
        explicit_restricted_consent: bool = False,
    ) -> ImportReport:
        """Import bounded JSON records through secret scanning and policy checks."""
        report = ImportReport()
        try:
            data = json.loads(raw_json or "{}")
        except json.JSONDecodeError as exc:
            raise InvalidMemoryError(f"Invalid memory JSON payload: {exc}") from exc

        items = data.get("memories") if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise InvalidMemoryError("Expected a JSON list or object with a 'memories' list.")

        if len(items) > self.policy.config.max_import_records:
            raise MemoryPolicyViolationError(
                f"Import batch ({len(items)}) exceeds maximum limit ({self.policy.config.max_import_records})."
            )

        for entry in items:
            if not isinstance(entry, dict):
                report.rejected_count += 1
                report.errors.append("Skipped non-object record.")
                continue

            content = str(entry.get("content") or "").strip()
            title = str(entry.get("title") or "").strip() or None
            project_id = str(entry.get("project_id") or "").strip() or None
            raw_cat = str(entry.get("category") or "").strip().upper()
            explicit_cat = None
            if raw_cat:
                try:
                    explicit_cat = MemoryCategory(raw_cat)
                except ValueError:
                    explicit_cat = None

            tags = entry.get("tags") if isinstance(entry.get("tags"), list) else None
            ext = self.extractor.extract_from_text(
                content,
                source="import",
                source_type=SourceType.IMPORTED_NOTE,
                source_ref=str(entry.get("source_ref") or f"import:{uuid.uuid4().hex[:8]}"),
                explicit_category=explicit_cat,
                explicit_title=title,
                explicit_project=project_id,
                explicit_tags=tags,
                explicit_restricted_consent=explicit_restricted_consent,
            )
            if not ext.accepted:
                report.rejected_count += 1
                report.errors.extend(ext.rejected_reasons)
                continue

            rec = ext.accepted[0].record
            if self.repository.find_by_hash(rec.content_hash):
                report.skipped_duplicates += 1
                continue

            try:
                self.policy.validate_memory_write(
                    category=rec.category,
                    title=rec.title,
                    content=rec.content,
                    source_type=rec.source_type,
                    privacy=rec.privacy,
                    explicit_restricted_consent=explicit_restricted_consent,
                    current_count=self.repository.count_memories(),
                )
                self.repository.create_memory(rec, change_reason="json_import")
                report.imported_count += 1
            except Exception as exc:
                report.rejected_count += 1
                report.errors.append(str(exc))

        self.repository.log_memory_audit(
            "memory_import",
            "BATCH",
            "OK",
            f"imported={report.imported_count}, skipped={report.skipped_duplicates}, rejected={report.rejected_count}",
        )
        return report
