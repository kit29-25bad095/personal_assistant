"""Security gates and confirmation flows for sensitive actions."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Callable, Dict, Optional, Set

logger = logging.getLogger("jarvis.automation.permissions")

# Positive and negative confirmation lexicons in all 10 languages
AFFIRMATIVE_WORDS = {
    "yes", "y", "confirm", "proceed", "do it", "sure", "ok", "okay",
    "ஆம்", "சரி", "செய்", "கண்டிப்பா",               # Tamil
    "हाँ", "करो", "ठीक है", "सहमति",                 # Hindi
    "అవును", "సరే",                                 # Telugu
    "അതെ", "ശരി",                                   # Malayalam
    "ಹೌದು", "ಸರಿ",                                   # Kannada
    "はい", "了解", "実行して",                        # Japanese
    "ja", "bestätigen",                             # German
    "oui", "confirmer",                             # French
    "si", "sí", "confirmar",                        # Spanish
}

NEGATIVE_WORDS = {
    "no", "n", "cancel", "stop", "abort", "don't", "dont",
    "வேண்டாம்", "இல்லை", "நிறுத்து",                # Tamil
    "नहीं", "मत करो", "रुकिए",                       # Hindi
    "వద్దు", "కాదు",                                 # Telugu
    "വേണ്ട", "അല്ല",                                 # Malayalam
    "ಬೇಡ", "ಇಲ್ಲ",                                   # Kannada
    "いいえ", "やめて", "キャンセル",                  # Japanese
    "nein", "abbrechen",                            # German
    "non", "annuler",                               # French
    "no", "cancelar",                               # Spanish
}


@dataclass
class PendingConfirmationAction:
    """Action awaiting explicit user confirmation."""

    action_id: str
    action_type: str
    description: str
    command: str
    executor: Callable[[], str]
    created_at: float
    timeout_seconds: int = 60
    language: str = "en"

    def is_expired(self) -> bool:
        return (time.time() - self.created_at) > self.timeout_seconds


class SecurityGate:
    """Controls action authorization and confirms sensitive actions."""

    def __init__(
        self,
        allowed_apps: Optional[Set[str]] = None,
        require_confirmation: bool = True,
        timeout_seconds: int = 60,
    ) -> None:
        self.allowed_apps = allowed_apps or {
            "calc", "calculator", "notepad", "explorer", "chrome",
            "msedge", "edge", "code", "cmd", "powershell", "taskmgr", "mspaint"
        }
        self.require_confirmation = require_confirmation
        self.timeout_seconds = timeout_seconds
        self.pending_action: Optional[PendingConfirmationAction] = None

    def is_app_allowed(self, app_name: str) -> bool:
        """Check if application alias is present in the allowlist."""
        return app_name.strip().lower() in self.allowed_apps

    def register_pending_action(
        self,
        action_type: str,
        description: str,
        command: str,
        executor: Callable[[], str],
        language: str = "en",
    ) -> PendingConfirmationAction:
        """Register a sensitive action awaiting user confirmation."""
        action_id = f"act_{int(time.time() * 1000)}"
        action = PendingConfirmationAction(
            action_id=action_id,
            action_type=action_type,
            description=description,
            command=command,
            executor=executor,
            created_at=time.time(),
            timeout_seconds=self.timeout_seconds,
            language=language,
        )
        self.pending_action = action
        return action

    def evaluate_confirmation(self, user_text: str) -> Optional[tuple[bool, Optional[str]]]:
        """Evaluate if user text confirms or cancels the pending action.

        Returns: (True, result_text) if confirmed and executed
                 (False, None) if rejected
                 None if text is unrelated to confirmation
        """
        if not self.pending_action:
            return None

        if self.pending_action.is_expired():
            self.pending_action = None
            return None

        words = set(user_text.lower().strip().split())

        if words.intersection(AFFIRMATIVE_WORDS):
            action = self.pending_action
            self.pending_action = None
            try:
                result = action.executor()
                return (True, result)
            except Exception as exc:
                return (True, f"Execution error: {exc}")

        if words.intersection(NEGATIVE_WORDS):
            self.pending_action = None
            return (False, None)

        return None
