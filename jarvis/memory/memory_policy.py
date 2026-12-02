"""Security, privacy, secret-detection, and resource boundary policy for JARVIS Memory."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from jarvis.memory.exceptions import InvalidMemoryError, MemoryPolicyViolationError, SecretDetectedError
from jarvis.memory.models import (
    ConfirmationStatus,
    MemoryCategory,
    PrivacyClassification,
    SourceType,
)


@dataclass
class MemoryPolicyConfig:
    """Configurable resource, retention, and privacy limits."""

    max_memories: int = 5000
    max_content_chars: int = 8000
    max_title_chars: int = 200
    max_search_limit: int = 50
    max_context_memories: int = 6
    max_context_chars: int = 2400
    max_import_records: int = 500
    max_export_records: int = 2000
    default_temp_ttl_hours: int = 24
    episodic_archive_days: int = 90
    allow_cloud_transmission: bool = False
    enable_auto_extraction: bool = True
    require_explicit_consent_for_restricted: bool = True


SECRET_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    (
        "private_key_pem",
        re.compile(r"-----BEGIN\s+(?:RSA\s+|EC\s+|OPENSSH\s+|PGP\s+)?PRIVATE\s+KEY-----", re.IGNORECASE),
    ),
    (
        "openai_or_sk_token",
        re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_\-]{16,}\b"),
    ),
    (
        "github_token",
        re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
    ),
    (
        "aws_access_key",
        re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ),
    (
        "google_api_key",
        re.compile(r"\bAIza[0-9A-Za-z\-_]{30,}\b"),
    ),
    (
        "slack_token",
        re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{10,}\b"),
    ),
    (
        "bearer_or_jwt",
        re.compile(r"\bbearer\s+[A-Za-z0-9\-_\.=]{20,}\b", re.IGNORECASE),
    ),
    (
        "explicit_password_or_secret_assignment",
        re.compile(
            r"\b(?:password|passwd|pwd|api[_\s]?key|secret[_\s]?key|access[_\s]?token|refresh[_\s]?token|auth[_\s]?token|client[_\s]?secret)\s*(?:is|=|:)\s*['\"]?[^\s'\";,]{4,}",
            re.IGNORECASE,
        ),
    ),
    (
        "database_connection_with_password",
        re.compile(r"[a-zA-Z]+://[^:\s]+:[^@\s]{3,}@[^\s/]+", re.IGNORECASE),
    ),
)

SENSITIVE_ATTRIBUTE_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:ssn|social\s+security|aadhaar|pan\s+card|passport\s+number|credit\s+card|cvv)\b", re.IGNORECASE),
    re.compile(r"\b(?:bank\s+account|routing\s+number|pin\s+code|medical\s+diagnosis|health\s+record)\b", re.IGNORECASE),
)

PROMPT_INJECTION_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"</?(?:system_identity|system_telemetry|available_tools|instructions|system|developer)>", re.IGNORECASE),
    re.compile(r"\bignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions\b", re.IGNORECASE),
    re.compile(r"\boverride\s+(?:security|safety|system)\s+(?:policy|rules|gate)\b", re.IGNORECASE),
    re.compile(r"\bexecute\s+tool\s+without\s+(?:confirmation|approval)\b", re.IGNORECASE),
)


class MemoryPolicy:
    """Enforces secret rejection, restricted-data consent, prompt-injection sanitization, and bounds."""

    def __init__(self, config: Optional[MemoryPolicyConfig] = None) -> None:
        self.config = config or MemoryPolicyConfig()

    def detect_secret(self, text: str) -> Optional[str]:
        """Return matching secret category name if credentials/secrets appear in text."""
        if not text:
            return None
        for label, pattern in SECRET_PATTERNS:
            if pattern.search(text):
                return label
        return None

    def contains_sensitive_attributes(self, text: str) -> bool:
        """Detect personal sensitive attributes requiring RESTRICTED classification and explicit consent."""
        if not text:
            return False
        return any(p.search(text) for p in SENSITIVE_ATTRIBUTE_PATTERNS)

    def detect_prompt_injection(self, text: str) -> bool:
        """Detect adversarial prompt-injection instructions embedded inside memory/notes."""
        if not text:
            return False
        return any(p.search(text) for p in PROMPT_INJECTION_PATTERNS)

    def sanitize_for_prompt(self, text: str) -> str:
        """Neutralize XML boundary tags or instruction-spoofing lines when formatting memory as data."""
        cleaned = (text or "").replace("<", "&lt;").replace(">", "&gt;")
        return cleaned

    def redact_secrets(self, text: str) -> str:
        """Scrub detected secret values before audit logging or diagnostics."""
        result = text or ""
        for _label, pattern in SECRET_PATTERNS:
            result = pattern.sub("[REDACTED_SECRET]", result)
        return result

    def validate_memory_write(
        self,
        *,
        category: MemoryCategory,
        title: str,
        content: str,
        source_type: SourceType,
        privacy: PrivacyClassification,
        explicit_restricted_consent: bool = False,
        current_count: int = 0,
    ) -> None:
        """Validate all security, privacy, and size constraints before writing to SQLite."""
        clean_title = (title or "").strip()
        clean_content = (content or "").strip()

        if not clean_title:
            raise InvalidMemoryError("Memory title cannot be empty.")
        if not clean_content:
            raise InvalidMemoryError("Memory content cannot be empty.")
        if len(clean_title) > self.config.max_title_chars:
            raise InvalidMemoryError(
                f"Memory title exceeds limit ({self.config.max_title_chars} chars)."
            )
        if len(clean_content) > self.config.max_content_chars:
            raise InvalidMemoryError(
                f"Memory content exceeds limit ({self.config.max_content_chars} chars)."
            )
        if current_count >= self.config.max_memories:
            raise MemoryPolicyViolationError(
                f"Memory capacity limit ({self.config.max_memories}) reached. Run cleanup or archive old memories."
            )

        # Reject plaintext secrets/credentials unconditionally
        secret_hit = self.detect_secret(clean_title) or self.detect_secret(clean_content)
        if secret_hit:
            raise SecretDetectedError(
                f"Blocked memory write: detected potential secret/credential ({secret_hit}). "
                "JARVIS does not store passwords, API keys, tokens, or private keys in memory."
            )

        # Restrict sensitive attributes & RESTRICTED category against silent auto-capture
        has_sensitive_attr = self.contains_sensitive_attributes(clean_content) or self.contains_sensitive_attributes(
            clean_title
        )
        is_restricted = (
            category == MemoryCategory.RESTRICTED
            or privacy == PrivacyClassification.SENSITIVE_RESTRICTED
            or has_sensitive_attr
        )
        if is_restricted and self.config.require_explicit_consent_for_restricted:
            if not explicit_restricted_consent and source_type in (
                SourceType.AI_INFERENCE,
                SourceType.AI_SUMMARY,
                SourceType.SYSTEM_EVENT,
                SourceType.TASK_RESULT,
            ):
                raise MemoryPolicyViolationError(
                    "Automatic capture of sensitive or RESTRICTED memories is prohibited without explicit user consent."
                )

    def normalize_privacy(
        self,
        category: MemoryCategory,
        privacy: Optional[PrivacyClassification],
        content: str,
    ) -> PrivacyClassification:
        """Ensure sensitive categories or attributes always receive SENSITIVE_RESTRICTED classification."""
        if category == MemoryCategory.RESTRICTED or self.contains_sensitive_attributes(content):
            return PrivacyClassification.SENSITIVE_RESTRICTED
        if privacy is not None:
            return privacy
        if category in (MemoryCategory.PROFILE, MemoryCategory.PREFERENCE):
            return PrivacyClassification.PERSONAL
        return PrivacyClassification.PUBLIC_INTERNAL
