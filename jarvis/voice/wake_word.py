"""Wake-word detection engine and state coordinator."""

from __future__ import annotations

import logging
import re
from typing import Tuple

logger = logging.getLogger("jarvis.voice.wake_word")


class WakeWordService:
    """Manages wake-word parsing, state, and speech feedback prevention."""

    PATTERNS = [
        re.compile(r"\b(?:hey\s+|hi\s+|ok\s+|hello\s+)?jarvis\b", re.IGNORECASE),
        re.compile(r"ஜார்விஸ்", re.IGNORECASE),          # Tamil: Jarvis
        re.compile(r"ஹே\s*ஜார்விஸ்", re.IGNORECASE),      # Tamil: Hey Jarvis
        re.compile(r"जार्विस", re.IGNORECASE),            # Hindi: Jarvis
        re.compile(r"ジャーヴィス", re.IGNORECASE),        # Japanese: Jarvis
        re.compile(r"జార్విస్", re.IGNORECASE),          # Telugu: Jarvis
        re.compile(r"ജാർവിസ്", re.IGNORECASE),          # Malayalam: Jarvis
        re.compile(r"ಜಾರ್ವಿಸ್", re.IGNORECASE),          # Kannada: Jarvis
    ]

    def __init__(self, phrase: str = "Hey Jarvis") -> None:
        self.phrase = phrase
        self.is_listening = True

    @classmethod
    def check_wake_word(cls, text: str, is_speaking: bool = False) -> Tuple[bool, str]:
        """Check text for wake word, suppressing self-speech feedback."""
        if not text or is_speaking:
            return False, text or ""

        clean = text.strip()
        for pattern in cls.PATTERNS:
            match = pattern.search(clean)
            if match:
                remainder = clean[: match.start()] + clean[match.end() :]
                cleaned = re.sub(r"^[\s,\.:;!?\-]+|[\s,\.:;!?\-]+$", "", remainder).strip()
                return True, cleaned

        return False, clean
