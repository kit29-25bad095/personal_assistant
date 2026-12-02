"""Memory provenance and evidence-grounded confidence calculation."""

from __future__ import annotations

from typing import Dict

from jarvis.memory.models import ConfirmationStatus, MemoryRecord, SourceType

# Deterministic baseline confidence anchored to evidence provenance.
SOURCE_CONFIDENCE_BASELINE: Dict[SourceType, float] = {
    SourceType.USER_CONFIRMED: 0.98,
    SourceType.USER_APPROVED_WORKFLOW: 0.95,
    SourceType.EXPLICIT_USER_STATEMENT: 0.90,
    SourceType.SYSTEM_EVENT: 0.88,
    SourceType.TASK_RESULT: 0.86,
    SourceType.IMPORTED_NOTE: 0.78,
    SourceType.AI_SUMMARY: 0.62,
    SourceType.AI_INFERENCE: 0.48,
}

# Maximum confidence ceiling before explicit user confirmation is granted.
UNCONFIRMED_MAX_CONFIDENCE: Dict[SourceType, float] = {
    SourceType.AI_INFERENCE: 0.55,
    SourceType.AI_SUMMARY: 0.68,
    SourceType.IMPORTED_NOTE: 0.82,
    SourceType.TASK_RESULT: 0.90,
    SourceType.SYSTEM_EVENT: 0.92,
    SourceType.EXPLICIT_USER_STATEMENT: 0.92,
    SourceType.USER_APPROVED_WORKFLOW: 0.96,
    SourceType.USER_CONFIRMED: 1.00,
}


def compute_grounded_confidence(
    source_type: SourceType,
    confirmation_status: ConfirmationStatus = ConfirmationStatus.UNCONFIRMED,
    corroboration_count: int = 0,
    requested_confidence: float | None = None,
) -> float:
    """Compute bounded confidence anchored in provenance rather than arbitrary LLM scores."""
    base = SOURCE_CONFIDENCE_BASELINE.get(source_type, 0.50)

    if confirmation_status == ConfirmationStatus.CONFIRMED:
        return 0.98
    if confirmation_status == ConfirmationStatus.REJECTED:
        return 0.05

    bonus = min(0.06, max(0, corroboration_count) * 0.02)
    score = base + bonus

    if requested_confidence is not None:
        # AI cannot unilaterally inflate an inference into confirmed truth.
        bounded_req = max(0.10, min(1.0, float(requested_confidence)))
        score = min(score, bounded_req) if bounded_req < score else score

    ceiling = UNCONFIRMED_MAX_CONFIDENCE.get(source_type, 0.85)
    return round(max(0.05, min(ceiling, score)), 4)


def format_provenance_badge(record: MemoryRecord) -> str:
    """Return an explicit machine/human-readable provenance tag distinguishing facts vs. inferences."""
    if record.confirmation_status == ConfirmationStatus.CONFIRMED:
        return f"CONFIRMED ({record.source_type.value})"
    if record.source_type == SourceType.EXPLICIT_USER_STATEMENT:
        return "USER-STATED"
    if record.source_type == SourceType.USER_APPROVED_WORKFLOW:
        return "APPROVED WORKFLOW"
    if record.source_type in (SourceType.SYSTEM_EVENT, SourceType.TASK_RESULT):
        return f"OBSERVED ({record.source_type.value})"
    if record.source_type == SourceType.IMPORTED_NOTE:
        return "IMPORTED NOTE"
    if record.source_type == SourceType.AI_SUMMARY:
        return "AI SUMMARY (UNCONFIRMED)"
    return "AI INFERENCE (UNCONFIRMED)"


def build_provenance_summary(
    source: str,
    source_type: SourceType,
    source_ref: str = "",
    confirmation_status: ConfirmationStatus = ConfirmationStatus.UNCONFIRMED,
) -> str:
    """Construct concise audit provenance text."""
    ref_part = f" ref={source_ref}" if source_ref else ""
    return (
        f"origin={source or 'jarvis'} type={source_type.value} "
        f"verification={confirmation_status.value}{ref_part}"
    )
