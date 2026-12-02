"""Hybrid contextual memory retriever and deterministic relevance ranker."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from jarvis.memory.memory_embeddings import LocalEmbeddingProvider, cosine_similarity
from jarvis.memory.memory_policy import MemoryPolicy
from jarvis.memory.memory_repository import StructuredMemoryRepository
from jarvis.memory.models import (
    ConfirmationStatus,
    MemoryCategory,
    MemoryQuery,
    MemoryRecord,
    MemoryStatus,
    PrivacyClassification,
    RetrievalDiagnostics,
    ScoredMemory,
)

logger = logging.getLogger("jarvis.memory.retriever")


class MemoryRetriever:
    """Performs bounded hybrid retrieval (FTS5 + lexical + semantic + metadata filters)."""

    def __init__(
        self,
        repository: StructuredMemoryRepository,
        embeddings: Optional[LocalEmbeddingProvider] = None,
        policy: Optional[MemoryPolicy] = None,
    ) -> None:
        self.repository = repository
        self.embeddings = embeddings
        self.policy = policy or MemoryPolicy()

    def retrieve(self, query: MemoryQuery) -> Tuple[List[ScoredMemory], RetrievalDiagnostics]:
        """Execute bounded hybrid retrieval with graceful lexical fallback."""
        clean_text = (query.text or "").strip()
        top_k = max(1, min(int(query.top_k), self.policy.config.max_search_limit))
        max_chars = max(200, min(int(query.max_chars), 20000))

        statuses = query.statuses or [MemoryStatus.ACTIVE, MemoryStatus.CANDIDATE, MemoryStatus.CONFLICTED]
        if query.include_archived and MemoryStatus.ARCHIVED not in statuses:
            statuses = [*statuses, MemoryStatus.ARCHIVED]
        if query.include_expired and MemoryStatus.EXPIRED not in statuses:
            statuses = [*statuses, MemoryStatus.EXPIRED]

        # Pull bounded candidate pool respecting privacy and SQL filters
        pool = self.repository.list_memories(
            categories=query.categories,
            statuses=statuses,
            project_id=query.project_id,
            include_restricted=True,  # Count restricted filtering accurately below
            since_iso=query.since_iso,
            until_iso=query.until_iso,
            limit=250,
        )

        # Enforce privacy filter & track count
        filtered_restricted = 0
        now_dt = datetime.now(timezone.utc)
        eligible: List[MemoryRecord] = []
        for rec in pool:
            if not query.include_restricted and (
                rec.category == MemoryCategory.RESTRICTED
                or rec.privacy == PrivacyClassification.SENSITIVE_RESTRICTED
            ):
                filtered_restricted += 1
                continue
            if not query.include_expired and rec.expires_at:
                try:
                    exp_dt = datetime.fromisoformat(rec.expires_at)
                    if exp_dt.tzinfo is None:
                        exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                    if exp_dt <= now_dt:
                        continue
                except ValueError:
                    pass
            if rec.confidence < query.min_confidence:
                continue
            if query.tags:
                rec_tags = {t.lower() for t in rec.tags}
                if not any(t.strip().lower() in rec_tags for t in query.tags):
                    continue
            eligible.append(rec)

        diag = RetrievalDiagnostics(
            query_text=clean_text,
            total_candidates=len(eligible),
            filtered_restricted_count=filtered_restricted,
        )
        if not eligible:
            return [], diag

        # 1. Lexical FTS5 scores
        fts_scores: Dict[str, float] = {}
        if clean_text and self.repository.fts_available:
            fts_hits = self.repository.fts_search_ids(clean_text, limit=100)
            if fts_hits:
                diag.fts_used = True
                fts_scores = {mid: sc for mid, sc in fts_hits}

        # 2. Optional semantic embedding similarity
        query_vec: Optional[List[float]] = None
        emb_map: Dict[str, List[float]] = {}
        if clean_text and query.use_semantic and self.embeddings is not None:
            emb_diag = self.embeddings.probe_availability()
            if emb_diag.available:
                query_vec = self.embeddings.embed_text(clean_text)
                if query_vec:
                    emb_map = self.repository.get_embeddings_for_ids([r.memory_id for r in eligible])
                    if emb_map:
                        diag.semantic_used = True
                    else:
                        diag.semantic_fallback_reason = "No stored embeddings matched candidate pool; lexical ranking used."
                else:
                    diag.semantic_fallback_reason = "Query embedding generation returned empty; lexical fallback active."
            else:
                diag.semantic_fallback_reason = emb_diag.reason
        elif clean_text and not query.use_semantic:
            diag.semantic_fallback_reason = "Semantic search disabled for query."

        # 3. Deterministic hybrid scoring & ranking
        query_tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9_]{2,}", clean_text)]
        scored: List[ScoredMemory] = []

        for rec in eligible:
            lex = self._compute_lexical_score(rec, clean_text, query_tokens, fts_scores.get(rec.memory_id, 0.0))
            sem = 0.0
            if query_vec is not None and rec.memory_id in emb_map:
                sem = cosine_similarity(query_vec, emb_map[rec.memory_id])

            # If search query text is provided, require either lexical or meaningful semantic overlap
            if clean_text and lex <= 0.05 and sem < 0.35:
                continue

            recency = self._compute_recency_score(rec.updated_at, now_dt)
            conf = max(0.0, min(1.0, rec.confidence))
            imp = max(0.0, min(1.0, rec.importance))
            proj_boost = 0.12 if (query.project_id and rec.project_id.lower() == query.project_id.lower()) else 0.0
            confirm_boost = 0.08 if rec.confirmation_status == ConfirmationStatus.CONFIRMED else 0.0

            if clean_text:
                total = (
                    (0.45 * lex)
                    + (0.28 * sem if diag.semantic_used else 0.15 * lex)
                    + (0.12 * recency)
                    + (0.10 * conf)
                    + (0.05 * imp)
                    + proj_boost
                    + confirm_boost
                )
            else:
                # Browsing/filter-only query ranks by recency + importance + confidence
                total = (0.40 * recency) + (0.30 * conf) + (0.20 * imp) + proj_boost + confirm_boost

            reasons: List[str] = []
            if lex > 0.1:
                reasons.append("fts/lexical" if rec.memory_id in fts_scores else "keyword")
            if sem >= 0.35:
                reasons.append(f"semantic={sem:.2f}")
            if proj_boost > 0:
                reasons.append("project_match")
            if rec.confirmation_status == ConfirmationStatus.CONFIRMED:
                reasons.append("confirmed")

            scored.append(
                ScoredMemory(
                    record=rec,
                    total_score=round(total, 4),
                    lexical_score=round(lex, 4),
                    semantic_score=round(sem, 4),
                    recency_score=round(recency, 4),
                    confidence_score=round(conf, 4),
                    importance_score=round(imp, 4),
                    project_boost=round(proj_boost, 4),
                    match_reasons=reasons,
                )
            )

        scored.sort(key=lambda s: (s.total_score, s.record.updated_at), reverse=True)

        # 4. Enforce Top-K & Character Budget
        selected: List[ScoredMemory] = []
        used_chars = 0
        for item in scored:
            if len(selected) >= top_k:
                diag.truncated_by_budget = True
                break
            entry_len = len(item.record.title) + len(item.record.content) + 80
            if selected and (used_chars + entry_len) > max_chars:
                diag.truncated_by_budget = True
                continue
            selected.append(item)
            used_chars += entry_len

        diag.returned_count = len(selected)
        diag.context_chars_used = used_chars
        return selected, diag

    @staticmethod
    def _compute_lexical_score(
        rec: MemoryRecord, raw_query: str, query_tokens: List[str], fts_score: float
    ) -> float:
        if not raw_query:
            return 0.0
        haystack = f"{rec.title} {rec.content} {' '.join(rec.tags)} {rec.project_id}".lower()
        exact_phrase = 0.40 if raw_query.lower() in haystack else 0.0
        token_hits = 0.0
        if query_tokens:
            matched = sum(1 for tok in query_tokens if tok in haystack)
            token_hits = matched / float(len(query_tokens))
        return min(1.0, max(fts_score, exact_phrase + 0.65 * token_hits))

    @staticmethod
    def _compute_recency_score(updated_at_iso: str, now_dt: datetime) -> float:
        try:
            dt = datetime.fromisoformat(updated_at_iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            age_days = max(0.0, (now_dt - dt).total_seconds() / 86400.0)
            return max(0.1, 1.0 / (1.0 + (age_days / 14.0)))
        except Exception:
            return 0.5
