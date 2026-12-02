"""Safe, policy-governed memory extraction with deterministic validation."""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from jarvis.memory.exceptions import MemoryPolicyViolationError, SecretDetectedError
from jarvis.memory.memory_classifier import MemoryClassifier
from jarvis.memory.memory_policy import MemoryPolicy
from jarvis.memory.memory_provenance import build_provenance_summary, compute_grounded_confidence
from jarvis.memory.models import (
    ConfirmationStatus,
    MemoryCategory,
    MemoryRecord,
    MemoryStatus,
    PrivacyClassification,
    SourceType,
    utc_now_iso,
)

logger = logging.getLogger("jarvis.memory.extractor")


@dataclass
class ExtractionCandidate:
    """Proposed structured memory awaiting duplicate/conflict/policy evaluation."""

    record: MemoryRecord
    requires_confirmation: bool = False
    warnings: List[str] = field(default_factory=list)


@dataclass
class ExtractionResult:
    """Bounded result from inspecting text/events for extractable memories."""

    accepted: List[ExtractionCandidate] = field(default_factory=list)
    rejected_reasons: List[str] = field(default_factory=list)
    used_local_llm: bool = False


class MemoryExtractor:
    """Extracts candidate memories while strictly preventing secret/sensitive leaks and tool bypass."""

    def __init__(
        self,
        policy: Optional[MemoryPolicy] = None,
        classifier: Optional[MemoryClassifier] = None,
        local_llm_fn: Optional[Callable[[str], Optional[str]]] = None,
    ) -> None:
        self.policy = policy or MemoryPolicy()
        self.classifier = classifier or MemoryClassifier(self.policy)
        self._local_llm_fn = local_llm_fn

    def extract_from_text(
        self,
        text: str,
        *,
        source: str = "user",
        source_type: SourceType = SourceType.EXPLICIT_USER_STATEMENT,
        source_ref: str = "",
        explicit_category: Optional[MemoryCategory] = None,
        explicit_title: Optional[str] = None,
        explicit_project: Optional[str] = None,
        explicit_tags: Optional[List[str]] = None,
        explicit_restricted_consent: bool = False,
        confirm: bool = False,
        ttl_hours: Optional[int] = None,
        use_llm: bool = False,
    ) -> ExtractionResult:
        """Extract one validated candidate memory or reject unsafe/secret input."""
        clean = (text or "").strip()
        res = ExtractionResult()

        if not clean:
            res.rejected_reasons.append("Empty memory input ignored.")
            return res

        # 1. Secret check before any LLM call or persistence
        secret_type = self.policy.detect_secret(clean)
        if secret_type:
            res.rejected_reasons.append(f"Secret detected ({secret_type}); storage blocked.")
            return res

        # 2. Optional local-AI enrichment with strict JSON schema validation (cannot execute tools)
        llm_fields: Dict[str, Any] = {}
        if use_llm and self._local_llm_fn is not None:
            llm_fields = self._safe_llm_extract(clean)
            res.used_local_llm = bool(llm_fields)

        # 3. Deterministic classification
        cls = self.classifier.classify(
            clean,
            explicit_category=explicit_category,
            explicit_title=explicit_title or llm_fields.get("title"),
            explicit_project=explicit_project or llm_fields.get("project_id"),
            explicit_tags=explicit_tags or llm_fields.get("tags"),
        )

        # 4. Enforce privacy and consent gates
        is_sensitive_attr = self.policy.contains_sensitive_attributes(clean)
        is_restricted = (
            cls.category == MemoryCategory.RESTRICTED
            or cls.privacy == PrivacyClassification.SENSITIVE_RESTRICTED
            or is_sensitive_attr
        )
        if is_restricted and not explicit_restricted_consent:
            if source_type in (SourceType.AI_INFERENCE, SourceType.AI_SUMMARY):
                res.rejected_reasons.append(
                    "Silent AI capture of sensitive/restricted attributes is prohibited."
                )
                return res

        # 5. Confirmation status and grounded confidence
        if source_type in (SourceType.AI_INFERENCE, SourceType.AI_SUMMARY):
            conf_status = ConfirmationStatus.UNCONFIRMED
            status = MemoryStatus.CANDIDATE
            req_confirm = True
        elif confirm or source_type in (SourceType.USER_CONFIRMED, SourceType.USER_APPROVED_WORKFLOW):
            conf_status = ConfirmationStatus.CONFIRMED
            status = MemoryStatus.ACTIVE
            req_confirm = is_restricted and not explicit_restricted_consent
        else:
            conf_status = ConfirmationStatus.UNCONFIRMED
            status = MemoryStatus.ACTIVE
            req_confirm = is_restricted and not explicit_restricted_consent

        if is_restricted and not explicit_restricted_consent:
            status = MemoryStatus.CANDIDATE
            req_confirm = True

        confidence = compute_grounded_confidence(
            source_type=source_type,
            confirmation_status=conf_status,
        )

        expires_at: Optional[str] = None
        effective_ttl = ttl_hours if ttl_hours is not None else cls.temp_ttl_hours
        if effective_ttl is not None and effective_ttl > 0:
            expires_at = (datetime.now(timezone.utc) + timedelta(hours=effective_ttl)).isoformat()

        record = MemoryRecord(
            memory_id=f"mem_{uuid.uuid4().hex[:12]}",
            category=cls.category,
            title=cls.title,
            content=clean,
            source=source,
            source_type=source_type,
            source_ref=source_ref,
            project_id=cls.project_id,
            entity=cls.entity,
            structured_data=cls.structured_data,
            confidence=confidence,
            importance=cls.importance,
            status=status,
            privacy=cls.privacy,
            confirmation_status=conf_status,
            provenance_summary=build_provenance_summary(source, source_type, source_ref, conf_status),
            tags=cls.tags,
            expires_at=expires_at,
        )

        warnings: List[str] = []
        if self.policy.detect_prompt_injection(clean):
            warnings.append("Prompt-injection pattern detected in stored content; will be sandboxed as data.")

        res.accepted.append(
            ExtractionCandidate(
                record=record,
                requires_confirmation=req_confirm,
                warnings=warnings,
            )
        )
        return res

    def _safe_llm_extract(self, text: str) -> Dict[str, Any]:
        """Parse bounded JSON metadata from optional local LLM, ignoring unsafe fields."""
        if self._local_llm_fn is None:
            return {}
        try:
            prompt = (
                "Extract JSON metadata ONLY (keys: title, project_id, tags) from the text below. "
                "Do not invent facts or include secrets:\n"
                f"{text[:800]}"
            )
            raw = self._local_llm_fn(prompt) or ""
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if not match:
                return {}
            parsed = json.loads(match.group(0))
            if not isinstance(parsed, dict):
                return {}
            out: Dict[str, Any] = {}
            if isinstance(parsed.get("title"), str) and parsed["title"].strip():
                t = parsed["title"].strip()[:120]
                if not self.policy.detect_secret(t):
                    out["title"] = t
            if isinstance(parsed.get("project_id"), str) and parsed["project_id"].strip():
                p = re.sub(r"[^a-zA-Z0-9_\-]", "", parsed["project_id"].strip().lower())[:40]
                if p:
                    out["project_id"] = p
            if isinstance(parsed.get("tags"), list):
                out["tags"] = [
                    str(x).strip().lower()[:32]
                    for x in parsed["tags"][:8]
                    if isinstance(x, str) and not self.policy.detect_secret(x)
                ]
            return out
        except Exception as exc:
            logger.debug(f"Optional LLM memory extraction skipped cleanly: {exc}")
            return {}
