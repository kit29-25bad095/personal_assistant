"""Language policies and response routing logic."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

from jarvis.languages.registry import LanguageRegistry

logger = logging.getLogger("jarvis.languages.policies")


@dataclass
class LanguagePolicyResult:
    """Outcome of language policy evaluation."""

    response_language: str
    is_fallback: bool
    reason: str
    user_override_applied: bool


class LanguagePolicyManager:
    """Enforces consistent, predictable language selection."""

    def __init__(self, default_fallback: str = "en") -> None:
        self.default_fallback = default_fallback
        self.preferred_override: Optional[str] = None
        self.last_used_language: str = default_fallback

    def set_preferred_language(self, code: Optional[str]) -> None:
        """User manual override of response language."""
        if code and code.lower() in LanguageRegistry.supported_codes():
            self.preferred_override = code.lower()
        else:
            self.preferred_override = None

    def determine_response_language(
        self,
        detected_language: str,
        confidence: float,
        is_code_switched: bool = False,
        secondary_language: Optional[str] = None,
    ) -> LanguagePolicyResult:
        """Determine what language JARVIS should use for its response."""
        # 1. Explicit User Preference Override
        if self.preferred_override:
            return LanguagePolicyResult(
                response_language=self.preferred_override,
                is_fallback=False,
                reason="User configured preferred language override.",
                user_override_applied=True,
            )

        # 2. Confident Spoken Detection
        if confidence >= 0.5 and detected_language in LanguageRegistry.supported_codes():
            self.last_used_language = detected_language
            return LanguagePolicyResult(
                response_language=detected_language,
                is_fallback=False,
                reason=f"Matched detected speech language ({detected_language}) with confidence {confidence:.2f}.",
                user_override_applied=False,
            )

        # 3. Code-switching fallback
        if is_code_switched and detected_language in LanguageRegistry.supported_codes():
            self.last_used_language = detected_language
            return LanguagePolicyResult(
                response_language=detected_language,
                is_fallback=False,
                reason=f"Code-switching detected; adhering to dominant native language '{detected_language}'.",
                user_override_applied=False,
            )

        # 4. Contextual Continuity (use previous language if recent)
        if self.last_used_language in LanguageRegistry.supported_codes():
            return LanguagePolicyResult(
                response_language=self.last_used_language,
                is_fallback=True,
                reason=f"Low detection confidence ({confidence:.2f}); continuing in last active language ({self.last_used_language}).",
                user_override_applied=False,
            )

        # 5. Configured Default Fallback
        return LanguagePolicyResult(
            response_language=self.default_fallback,
            is_fallback=True,
            reason="Uncertain language detection; reverting to configured default fallback.",
            user_override_applied=False,
        )
