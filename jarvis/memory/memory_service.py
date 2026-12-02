"""High-level Persistent Memory Service coordinating taxonomy, search, consolidation, retention, and T6-T8 links."""

from __future__ import annotations

import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from jarvis.memory.database import DatabaseManager
from jarvis.memory.exceptions import (
    InvalidMemoryError,
    MemoryNotFoundError,
    MemoryPolicyViolationError,
    SecretDetectedError,
)
from jarvis.memory.memory_classifier import MemoryClassifier
from jarvis.memory.memory_conflict_resolver import MemoryConflictResolver
from jarvis.memory.memory_consolidator import ConsolidationReport, MemoryConsolidator
from jarvis.memory.memory_embeddings import EmbeddingDiagnostics, LocalEmbeddingProvider
from jarvis.memory.memory_expiration import MemoryExpirationManager, RetentionSweepResult
from jarvis.memory.memory_export import ImportReport, MemoryPortabilityManager
from jarvis.memory.memory_extractor import MemoryExtractor
from jarvis.memory.memory_migration import MemoryMigrator
from jarvis.memory.memory_policy import MemoryPolicy, MemoryPolicyConfig
from jarvis.memory.memory_provenance import build_provenance_summary, compute_grounded_confidence
from jarvis.memory.memory_repository import StructuredMemoryRepository
from jarvis.memory.memory_retriever import MemoryRetriever
from jarvis.memory.models import (
    ConfirmationStatus,
    MemoryCategory,
    MemoryConflict,
    MemoryQuery,
    MemoryRecord,
    MemoryStats,
    MemoryStatus,
    MemoryVersion,
    PrivacyClassification,
    RetrievalDiagnostics,
    ScoredMemory,
    SourceType,
)
from jarvis.memory.repository import MemoryRepository

logger = logging.getLogger("jarvis.memory.service")


@dataclass
class RememberOutcome:
    """Outcome of storing a candidate or explicit memory."""

    stored: bool
    record: Optional[MemoryRecord] = None
    duplicate_of: Optional[MemoryRecord] = None
    conflict: Optional[MemoryConflict] = None
    rejected_reason: str = ""
    requires_confirmation: bool = False


class MemoryService:
    """Facade owning structured memory operations, privacy policies, embeddings, and background maintenance."""

    def __init__(
        self,
        db: Optional[DatabaseManager] = None,
        legacy_memory: Optional[MemoryRepository] = None,
        policy_config: Optional[MemoryPolicyConfig] = None,
        ollama_base_url: str = "http://localhost:11434",
        embedding_model: Optional[str] = None,
        semantic_enabled: bool = True,
        custom_embed_fn: Optional[Callable[[str], Optional[List[float]]]] = None,
        local_llm_fn: Optional[Callable[[str], Optional[str]]] = None,
    ) -> None:
        self.db = db or DatabaseManager()
        self.legacy_memory = legacy_memory or MemoryRepository(self.db)
        self.policy = MemoryPolicy(policy_config)
        self.repository = StructuredMemoryRepository(self.db)
        self.embeddings = LocalEmbeddingProvider(
            base_url=ollama_base_url,
            model_name=embedding_model,
            enabled=semantic_enabled,
            custom_embed_fn=custom_embed_fn,
        )
        self.classifier = MemoryClassifier(self.policy)
        self.extractor = MemoryExtractor(self.policy, self.classifier, local_llm_fn=local_llm_fn)
        self.retriever = MemoryRetriever(self.repository, self.embeddings, self.policy)
        self.conflict_resolver = MemoryConflictResolver(self.repository)
        self.consolidator = MemoryConsolidator(self.repository)
        self.expiration = MemoryExpirationManager(self.repository, self.policy.config)
        self.portability = MemoryPortabilityManager(self.repository, self.policy, self.extractor)
        self.migrator = MemoryMigrator(
            self.legacy_memory, self.repository, self.extractor, self.policy
        )

        self._executor: Optional[ThreadPoolExecutor] = None
        self._started = False
        self._lock = threading.RLock()
        self._last_used_lock = threading.Lock()
        self._last_used_by_session: Dict[str, Tuple[List[ScoredMemory], RetrievalDiagnostics]] = {}

    # -------------------------------------------------------------------------
    # Lifecycle
    # -------------------------------------------------------------------------

    def start(self, run_initial_maintenance: bool = True) -> None:
        """Initialize bounded background worker and optionally run idempotent startup maintenance."""
        with self._lock:
            if self._started:
                return
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="JarvisMemory")
            self._started = True
        if run_initial_maintenance:
            try:
                self.expiration.run_retention_sweep()
                self.migrator.migrate_legacy_notes(limit=100)
            except Exception as exc:
                logger.warning(f"Startup memory maintenance warning: {exc}")

    def stop(self, timeout: float = 3.0) -> None:
        """Cleanly shut down bounded background worker and flush cache."""
        with self._lock:
            self._started = False
            executor = self._executor
            self._executor = None
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=False)
        self.embeddings.clear_cache()

    def schedule_background_consolidation(self, project_id: Optional[str] = None) -> bool:
        """Dispatch a bounded consolidation sweep onto the single-worker background pool."""
        with self._lock:
            if not self._started or self._executor is None:
                return False
            self._executor.submit(self._safe_background_sweep, project_id)
            return True

    def _safe_background_sweep(self, project_id: Optional[str] = None) -> None:
        try:
            self.expiration.run_retention_sweep()
            self.consolidator.run_consolidation(project_id=project_id)
        except Exception as exc:
            logger.warning(f"Background memory maintenance error (isolated): {exc}")

    # -------------------------------------------------------------------------
    # Create, Update, Confirm, Reject, Archive, Delete
    # -------------------------------------------------------------------------

    def remember(
        self,
        content: str,
        *,
        title: Optional[str] = None,
        category: Optional[MemoryCategory] = None,
        project_id: Optional[str] = None,
        tags: Optional[List[str]] = None,
        source: str = "user",
        source_type: SourceType = SourceType.EXPLICIT_USER_STATEMENT,
        source_ref: str = "",
        confirm: bool = False,
        explicit_restricted_consent: bool = False,
        ttl_hours: Optional[int] = None,
        use_llm: bool = False,
        allow_conflict_queue: bool = True,
    ) -> RememberOutcome:
        """Extract, validate, deduplicate, conflict-check, and store a memory."""
        ext = self.extractor.extract_from_text(
            content,
            source=source,
            source_type=source_type,
            source_ref=source_ref,
            explicit_category=category,
            explicit_title=title,
            explicit_project=project_id,
            explicit_tags=tags,
            explicit_restricted_consent=explicit_restricted_consent,
            confirm=confirm,
            ttl_hours=ttl_hours,
            use_llm=use_llm,
        )
        if not ext.accepted:
            reason = "; ".join(ext.rejected_reasons) or "Memory rejected by extraction policy."
            self.repository.log_memory_audit(
                "memory_rejected",
                "",
                "BLOCKED",
                self.policy.redact_secrets(reason),
            )
            return RememberOutcome(stored=False, rejected_reason=reason)

        candidate = ext.accepted[0]
        rec = candidate.record

        # Policy validation (secret check, lengths, capacity, restricted consent)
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
        except (SecretDetectedError, MemoryPolicyViolationError, InvalidMemoryError) as exc:
            self.repository.log_memory_audit(
                "memory_policy_blocked",
                rec.memory_id,
                "BLOCKED",
                self.policy.redact_secrets(str(exc)),
            )
            return RememberOutcome(stored=False, rejected_reason=str(exc))

        # Exact duplicate check
        dup = self.repository.find_by_hash(rec.content_hash)
        if dup is not None:
            if confirm and not dup.is_confirmed():
                dup = self.confirm_memory(dup.memory_id)
            return RememberOutcome(stored=False, duplicate_of=dup)

        # Conflict check (never silently overwrite confirmed or contradictory facts)
        if allow_conflict_queue:
            conflict = self.conflict_resolver.detect_conflict(rec)
            if conflict is not None:
                self.repository.create_conflict(conflict)
                self.repository.log_memory_audit(
                    "conflict_detected",
                    conflict.existing_memory_id,
                    "OPEN",
                    f"{conflict.conflict_id}: {conflict.reason}",
                )
                return RememberOutcome(
                    stored=False,
                    conflict=conflict,
                    requires_confirmation=True,
                )

        saved = self.repository.create_memory(rec, change_reason="remember")
        self._try_generate_embedding(saved)
        self.repository.log_memory_audit(
            "memory_created",
            saved.memory_id,
            "OK",
            f"category={saved.category.value} source={saved.source_type.value}",
        )
        return RememberOutcome(
            stored=True,
            record=saved,
            requires_confirmation=candidate.requires_confirmation,
        )

    def update_memory(
        self,
        memory_id: str,
        *,
        title: Optional[str] = None,
        content: Optional[str] = None,
        category: Optional[MemoryCategory] = None,
        project_id: Optional[str] = None,
        tags: Optional[List[str]] = None,
        confirm_override: bool = False,
        reason: str = "user_edit",
    ) -> MemoryRecord:
        """Edit an existing memory while preserving prior versions."""
        existing = self.repository.get_memory(memory_id)
        if not existing:
            raise MemoryNotFoundError(f"Memory '{memory_id}' not found.")

        new_title = title.strip() if title is not None else existing.title
        new_content = content.strip() if content is not None else existing.content
        new_cat = category if category is not None else existing.category

        self.policy.validate_memory_write(
            category=new_cat,
            title=new_title,
            content=new_content,
            source_type=SourceType.USER_CONFIRMED if confirm_override else existing.source_type,
            privacy=existing.privacy,
            explicit_restricted_consent=True,
            current_count=0,
        )

        existing.title = new_title
        existing.content = new_content
        existing.category = new_cat
        if project_id is not None:
            existing.project_id = project_id.strip().lower()
        if tags is not None:
            existing.tags = [t.strip().lower() for t in tags if t.strip()]

        if confirm_override:
            existing.source_type = SourceType.USER_CONFIRMED
            existing.confirmation_status = ConfirmationStatus.CONFIRMED
            existing.confidence = compute_grounded_confidence(
                SourceType.USER_CONFIRMED, ConfirmationStatus.CONFIRMED
            )
            existing.provenance_summary = build_provenance_summary(
                existing.source, existing.source_type, existing.source_ref, existing.confirmation_status
            )

        updated = self.repository.update_memory(existing, create_version_snapshot=True, change_reason=reason)
        self._try_generate_embedding(updated)
        self.repository.log_memory_audit("memory_updated", memory_id, "OK", reason)
        return updated

    def confirm_memory(self, memory_id: str) -> MemoryRecord:
        """Explicitly confirm a candidate or inferred memory, upgrading provenance and confidence."""
        rec = self.repository.get_memory(memory_id)
        if not rec:
            raise MemoryNotFoundError(f"Memory '{memory_id}' not found.")
        rec.confirmation_status = ConfirmationStatus.CONFIRMED
        rec.status = MemoryStatus.ACTIVE
        if rec.source_type in (SourceType.AI_INFERENCE, SourceType.AI_SUMMARY):
            rec.source_type = SourceType.USER_CONFIRMED
        rec.confidence = compute_grounded_confidence(rec.source_type, ConfirmationStatus.CONFIRMED)
        rec.provenance_summary = build_provenance_summary(
            rec.source, rec.source_type, rec.source_ref, rec.confirmation_status
        )
        updated = self.repository.update_memory(rec, create_version_snapshot=True, change_reason="user_confirmed")
        self.repository.log_memory_audit("memory_confirmed", memory_id, "OK")
        return updated

    def reject_memory(self, memory_id: str) -> MemoryRecord:
        """Reject a candidate/inferred memory so it is excluded from active context."""
        rec = self.repository.get_memory(memory_id)
        if not rec:
            raise MemoryNotFoundError(f"Memory '{memory_id}' not found.")
        rec.confirmation_status = ConfirmationStatus.REJECTED
        rec.status = MemoryStatus.REJECTED
        rec.confidence = compute_grounded_confidence(rec.source_type, ConfirmationStatus.REJECTED)
        updated = self.repository.update_memory(rec, create_version_snapshot=True, change_reason="user_rejected")
        self.repository.delete_embedding(memory_id)
        self.repository.log_memory_audit("memory_rejected", memory_id, "OK")
        return updated

    def archive_memory(self, memory_id: str) -> MemoryRecord:
        """Move a memory to ARCHIVED status without permanently deleting its audit record."""
        rec = self.repository.get_memory(memory_id)
        if not rec:
            raise MemoryNotFoundError(f"Memory '{memory_id}' not found.")
        rec.status = MemoryStatus.ARCHIVED
        updated = self.repository.update_memory(rec, create_version_snapshot=False, change_reason="archived")
        self.repository.log_memory_audit("memory_archived", memory_id, "OK")
        return updated

    def delete_memory(self, memory_id: str) -> bool:
        """Immediately delete a memory, its versions, FTS entry, and cached embedding vector."""
        deleted = self.repository.delete_memory(memory_id)
        if not deleted:
            raise MemoryNotFoundError(f"Memory '{memory_id}' not found.")
        self.repository.log_memory_audit("memory_deleted", memory_id, "OK", "Permanent immediate delete + embedding cleanup")
        return True

    # -------------------------------------------------------------------------
    # Retrieval & Inspection
    # -------------------------------------------------------------------------

    def get_memory(self, memory_id: str, touch_access: bool = True) -> MemoryRecord:
        rec = self.repository.get_memory(memory_id, touch_access=touch_access)
        if not rec:
            raise MemoryNotFoundError(f"Memory '{memory_id}' not found.")
        return rec

    def search(self, query: MemoryQuery) -> Tuple[List[ScoredMemory], RetrievalDiagnostics]:
        """Search structured memories using hybrid FTS5 + lexical + optional local embeddings."""
        results, diag = self.retriever.retrieve(query)
        for item in results:
            self.repository.get_memory(item.record.memory_id, touch_access=True)
        return results, diag

    def list_memories(
        self,
        *,
        category: Optional[MemoryCategory] = None,
        status: Optional[MemoryStatus] = None,
        project_id: Optional[str] = None,
        include_restricted: bool = False,
        limit: int = 100,
    ) -> List[MemoryRecord]:
        return self.repository.list_memories(
            categories=[category] if category else None,
            statuses=[status] if status else None,
            project_id=project_id,
            include_restricted=include_restricted,
            limit=limit,
        )

    def get_related_memories(self, memory_id: str, include_restricted: bool = False) -> List[MemoryRecord]:
        rec = self.get_memory(memory_id, touch_access=False)
        related: List[MemoryRecord] = []
        seen = {memory_id}
        for rid in rec.related_memory_ids:
            if rid in seen:
                continue
            r = self.repository.get_memory(rid)
            if r and (include_restricted or r.privacy != PrivacyClassification.SENSITIVE_RESTRICTED):
                related.append(r)
                seen.add(rid)
        if rec.project_id:
            for item in self.repository.list_memories(
                project_id=rec.project_id, include_restricted=include_restricted, limit=10
            ):
                if item.memory_id not in seen:
                    related.append(item)
                    seen.add(item.memory_id)
        return related[:12]

    def get_versions(self, memory_id: str) -> List[MemoryVersion]:
        return self.repository.get_versions(memory_id)

    def list_conflicts(self, status: Optional[str] = "OPEN", limit: int = 50) -> List[MemoryConflict]:
        return self.repository.list_conflicts(status=status, limit=limit)

    def resolve_conflict(self, conflict_id: str, decision: str, notes: str = "") -> MemoryRecord:
        return self.conflict_resolver.resolve_conflict(conflict_id, decision, notes=notes)

    def consolidate(self, project_id: Optional[str] = None) -> ConsolidationReport:
        return self.consolidator.run_consolidation(project_id=project_id)

    def run_retention_sweep(self) -> RetentionSweepResult:
        return self.expiration.run_retention_sweep()

    def export_memories(
        self,
        *,
        include_restricted: bool = False,
        explicit_restricted_unlock: bool = False,
        project_id: Optional[str] = None,
        limit: int = 500,
    ) -> str:
        return self.portability.export_json(
            include_restricted=include_restricted,
            explicit_restricted_unlock=explicit_restricted_unlock,
            project_id=project_id,
            limit=limit,
        )

    def import_memories(self, raw_json: str, *, explicit_restricted_consent: bool = False) -> ImportReport:
        return self.portability.import_json(
            raw_json, explicit_restricted_consent=explicit_restricted_consent
        )

    def get_statistics(self) -> MemoryStats:
        stats = self.repository.get_statistics()
        emb_diag = self.embeddings.probe_availability()
        stats.semantic_available = emb_diag.available
        stats.semantic_model = emb_diag.model_name
        stats.semantic_status_message = emb_diag.reason
        return stats

    def get_embedding_diagnostics(self) -> EmbeddingDiagnostics:
        return self.embeddings.probe_availability()

    def get_audit_logs(self, limit: int = 50) -> List[Dict[str, Any]]:
        return self.repository.get_memory_audit_events(limit=limit)

    # -------------------------------------------------------------------------
    # Context Usage Tracking ("Show the memories you used to answer")
    # -------------------------------------------------------------------------

    def record_context_usage(
        self,
        session_id: str,
        scored: List[ScoredMemory],
        diagnostics: RetrievalDiagnostics,
    ) -> None:
        with self._last_used_lock:
            self._last_used_by_session[session_id or "default"] = (list(scored), diagnostics)

    def get_last_used_memories(
        self, session_id: str = "default"
    ) -> Tuple[List[ScoredMemory], Optional[RetrievalDiagnostics]]:
        with self._last_used_lock:
            entry = self._last_used_by_session.get(session_id or "default")
            if not entry:
                return [], None
            return list(entry[0]), entry[1]

    # -------------------------------------------------------------------------
    # Embedding helper
    # -------------------------------------------------------------------------

    def _try_generate_embedding(self, record: MemoryRecord) -> bool:
        try:
            diag = self.embeddings.probe_availability()
            if not diag.available:
                return False
            vec = self.embeddings.embed_text(f"{record.title}\n{record.content}")
            if vec:
                self.repository.upsert_embedding(
                    record.memory_id, diag.model_name or "local", diag.embed_version, vec
                )
                return True
        except Exception as exc:
            logger.debug(f"Embedding generation skipped for {record.memory_id}: {exc}")
        return False

    # -------------------------------------------------------------------------
    # T6 Execution, T7 Scheduler & T8 Monitoring Reference Integration
    # -------------------------------------------------------------------------

    def attach_t6_execution(self, execution_events: Any) -> None:
        """Subscribe to T6 ExecutionEventEmitter to record concise task outcomes by reference."""
        if execution_events is None or not hasattr(execution_events, "add_listener"):
            return

        def _on_t6_event(event: Any) -> None:
            try:
                etype = getattr(getattr(event, "event_type", None), "value", str(getattr(event, "event_type", "")))
                if etype not in ("TASK_COMPLETED", "TASK_FAILED", "TASK_CANCELLED"):
                    return
                task_id = str(getattr(event, "task_id", "") or "")
                if not task_id:
                    return
                payload = getattr(event, "payload", {}) or {}
                summary = str(payload.get("summary") or payload.get("error") or payload.get("objective") or etype)
                title = f"Execution {etype}: {task_id}"
                content = f"Task {task_id} ended with {etype}. Summary: {summary[:240]}"
                self.record_task_reference(
                    task_id=task_id,
                    title=title,
                    content=content,
                    status_label=etype,
                    project_id=str(payload.get("project_id") or ""),
                )
            except Exception as exc:
                logger.debug(f"T6 memory listener isolated error: {exc}")

        execution_events.add_listener(_on_t6_event)

    def attach_t7_scheduler(self, schedule_events: Any) -> None:
        """Subscribe to T7 ScheduleEventEmitter to store schedule context references without duplication."""
        if schedule_events is None or not hasattr(schedule_events, "add_listener"):
            return

        def _on_t7_event(event: Any) -> None:
            try:
                etype = getattr(getattr(event, "event_type", None), "value", str(getattr(event, "event_type", "")))
                if etype not in ("SCHEDULE_CREATED", "EXECUTION_COMPLETED", "EXECUTION_FAILED", "OCCURRENCE_MISSED"):
                    return
                sched_id = str(getattr(event, "schedule_id", "") or "")
                if not sched_id:
                    return
                meta = getattr(event, "metadata", {}) or {}
                name = str(meta.get("name") or sched_id)
                outcome = str(getattr(event, "outcome", etype))
                ref = f"t7:{sched_id}"
                content = f"Scheduled task '{name}' ({sched_id}) recorded event {etype} ({outcome})."
                existing = self.repository.find_by_source_ref(ref)
                if existing is not None:
                    self.update_memory(existing.memory_id, content=content, reason=f"t7_event:{etype}")
                else:
                    self.remember(
                        content,
                        title=f"Schedule Reference: {name}",
                        category=MemoryCategory.TASK,
                        source="scheduler_t7",
                        source_type=SourceType.SYSTEM_EVENT,
                        source_ref=ref,
                        tags=["scheduler", "t7", etype.lower()],
                        allow_conflict_queue=False,
                    )
            except Exception as exc:
                logger.debug(f"T7 memory listener isolated error: {exc}")

        schedule_events.add_listener(_on_t7_event)

    def attach_t8_monitoring(self, monitor_events: Any) -> None:
        """Subscribe to T8 MonitorEventEmitter to store alert summaries by monitor/alert reference."""
        if monitor_events is None or not hasattr(monitor_events, "add_listener"):
            return

        def _on_t8_event(event: Any) -> None:
            try:
                etype = getattr(getattr(event, "event_type", None), "value", str(getattr(event, "event_type", "")))
                if etype not in ("ALERT_CREATED", "ALERT_RESOLVED"):
                    return
                mon_id = str(getattr(event, "monitor_id", "") or "")
                alt_id = str(getattr(event, "alert_id", "") or "")
                if not mon_id:
                    return
                meta = getattr(event, "metadata", {}) or {}
                outcome = str(getattr(event, "outcome", ""))
                ref = f"t8:{mon_id}/{alt_id or etype.lower()}"
                content = f"Monitoring event {etype} on monitor '{mon_id}' (alert={alt_id or 'n/a'}): {outcome or meta}"
                self.remember(
                    content[:600],
                    title=f"Monitoring {etype}: {mon_id}",
                    category=MemoryCategory.EPISODIC,
                    source="monitoring_t8",
                    source_type=SourceType.SYSTEM_EVENT,
                    source_ref=ref,
                    tags=["monitoring", "t8", etype.lower()],
                    allow_conflict_queue=False,
                )
            except Exception as exc:
                logger.debug(f"T8 memory listener isolated error: {exc}")

        monitor_events.add_listener(_on_t8_event)

    def record_task_reference(
        self,
        task_id: str,
        title: str,
        content: str,
        status_label: str = "",
        project_id: str = "",
    ) -> RememberOutcome:
        """Record a concise Task/Episodic reference linked to an authoritative T6 task."""
        ref = f"t6:{task_id}"
        existing = self.repository.find_by_source_ref(ref)
        if existing is not None:
            updated = self.update_memory(
                existing.memory_id,
                title=title,
                content=content,
                project_id=project_id or existing.project_id,
                reason=f"t6_update:{status_label or 'sync'}",
            )
            return RememberOutcome(stored=True, record=updated)

        return self.remember(
            content,
            title=title,
            category=MemoryCategory.TASK,
            project_id=project_id or None,
            source="execution_t6",
            source_type=SourceType.TASK_RESULT,
            source_ref=ref,
            tags=["execution", "t6", status_label.lower() if status_label else "task"],
            allow_conflict_queue=False,
        )
