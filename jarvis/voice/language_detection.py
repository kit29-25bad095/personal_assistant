"""Dedicated Language Detection Service.

Combines Whisper transcription metadata, Unicode script frequency analysis,
Romanized code-switching lexicons, contextual continuity, and confidence scoring.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from jarvis.languages.registry import LanguageRegistry

logger = logging.getLogger("jarvis.voice.language_detection")

# Romanized code-switching keywords for South Asian and international languages
TANGILSH_WORDS = {
    "vanakkam", "enna", "epdi", "irukeenga", "irukeengala", "samacharam",
    "solunga", "solu", "nandri", "theriyuma", "pannunga", "pannu", "vaanga",
    "paapom", "romba", "nalla", "kekkudha", "inge", "ange", "eppo", "yaar",
    "seri", "aama", "illa", "thambi", "anna", "nanba"
}

HINGLISH_WORDS = {
    "namaste", "namaskar", "kaise", "kya", "haal", "hai", "aaj", "batao",
    "bolo", "dhanyavaad", "shukriya", "theek", "achha", "karo", "karna",
    "suno", "samjhe", "kaha", "kab", "kaun"
}

SPANISH_WORDS = {"hola", "buenos", "dias", "tardes", "noches", "gracias", "como", "estas", "amigo", "por", "favor"}
FRENCH_WORDS = {"bonjour", "merci", "salut", "comment", "allez", "vous", "sil", "te", "plait"}
GERMAN_WORDS = {"hallo", "guten", "morgen", "tag", "abend", "danke", "bitte", "wie", "gehts"}
JAPANESE_ROMAJI = {"konnichiwa", "ohayou", "arigatou", "hajimemashite", "tasukete", "kudasai", "nani", "sayonara"}


@dataclass
class DetectionResult:
    """Detailed outcome of language analysis."""

    language_code: str
    confidence: float
    is_uncertain: bool
    is_code_switched: bool
    secondary_language: Optional[str]
    method: str
    raw_detected: Optional[str] = None


class LanguageDetectionService:
    """Multi-signal Language and Code-Switching Detection Engine."""

    UNICODE_RANGES = [
        (0x0B80, 0x0BFF, "ta"),  # Tamil
        (0x0900, 0x097F, "hi"),  # Devanagari (Hindi)
        (0x0C00, 0x0C7F, "te"),  # Telugu
        (0x0D00, 0x0D7F, "ml"),  # Malayalam
        (0x0C80, 0x0CFF, "kn"),  # Kannada
        (0x3040, 0x309F, "ja"),  # Japanese Hiragana
        (0x30A0, 0x30FF, "ja"),  # Japanese Katakana
        (0x4E00, 0x9FFF, "ja"),  # Japanese Kanji / CJK
    ]

    def __init__(self, default_language: str = "en") -> None:
        self.default_language = default_language

    @classmethod
    def analyze_text(cls, text: str) -> Tuple[str, bool, Optional[str]]:
        """Legacy helper returning (dominant_lang, is_code_switched, secondary_lang)."""
        inst = cls()
        res = inst.analyze(text)
        return res.language_code, res.is_code_switched, res.secondary_language

    @classmethod
    def count_scripts(cls, text: str) -> Dict[str, int]:
        """Count characters across native non-Latin scripts and Latin."""
        counts: Dict[str, int] = {}
        for char in text:
            cp = ord(char)
            matched = False
            for start, end, lang in cls.UNICODE_RANGES:
                if start <= cp <= end:
                    counts[lang] = counts.get(lang, 0) + 1
                    matched = True
                    break
            if not matched and char.isalpha():
                counts["latin"] = counts.get("latin", 0) + 1
        return counts

    def analyze(
        self,
        text: str,
        whisper_lang: Optional[str] = None,
        whisper_prob: Optional[float] = None,
        context_lang: Optional[str] = None,
    ) -> DetectionResult:
        """Combine text, script, lexicon, and STT metadata into a unified detection result."""
        clean = (text or "").strip()
        if not clean:
            return DetectionResult(
                language_code=context_lang or self.default_language,
                confidence=0.0,
                is_uncertain=True,
                is_code_switched=False,
                secondary_language=None,
                method="empty_fallback",
            )

        counts = self.count_scripts(clean)
        total_chars = sum(counts.values()) or 1

        # 1. Check Native Script Dominance
        for lang in ("ta", "hi", "te", "ml", "kn", "ja"):
            if counts.get(lang, 0) > 0:
                script_ratio = counts[lang] / total_chars
                latin_ratio = counts.get("latin", 0) / total_chars
                is_cs = latin_ratio >= 0.2
                conf = min(0.99, max(0.65, script_ratio))
                return DetectionResult(
                    language_code=lang,
                    confidence=conf,
                    is_uncertain=False,
                    is_code_switched=is_cs,
                    secondary_language="en" if is_cs else None,
                    method="native_script_analysis",
                    raw_detected=lang,
                )

        # 2. Check Romanized Code-Switching Lexicons
        words = re.findall(r"\b[a-zA-Z]+\b", clean.lower())
        if words:
            tanglish = sum(1 for w in words if w in TANGILSH_WORDS)
            hinglish = sum(1 for w in words if w in HINGLISH_WORDS)
            spanish = sum(1 for w in words if w in SPANISH_WORDS)
            french = sum(1 for w in words if w in FRENCH_WORDS)
            german = sum(1 for w in words if w in GERMAN_WORDS)
            japanese = sum(1 for w in words if w in JAPANESE_ROMAJI)

            if tanglish > 0:
                return DetectionResult(
                    language_code="ta",
                    confidence=0.85,
                    is_uncertain=False,
                    is_code_switched=True,
                    secondary_language="en",
                    method="tanglish_lexicon",
                    raw_detected="ta",
                )
            if hinglish > 0:
                return DetectionResult(
                    language_code="hi",
                    confidence=0.85,
                    is_uncertain=False,
                    is_code_switched=True,
                    secondary_language="en",
                    method="hinglish_lexicon",
                    raw_detected="hi",
                )
            if spanish / len(words) >= 0.3:
                return DetectionResult(
                    language_code="es",
                    confidence=0.80,
                    is_uncertain=False,
                    is_code_switched=False,
                    secondary_language=None,
                    method="spanish_lexicon",
                    raw_detected="es",
                )
            if french / len(words) >= 0.3:
                return DetectionResult(
                    language_code="fr",
                    confidence=0.80,
                    is_uncertain=False,
                    is_code_switched=False,
                    secondary_language=None,
                    method="french_lexicon",
                    raw_detected="fr",
                )
            if german / len(words) >= 0.3:
                return DetectionResult(
                    language_code="de",
                    confidence=0.80,
                    is_uncertain=False,
                    is_code_switched=False,
                    secondary_language=None,
                    method="german_lexicon",
                    raw_detected="de",
                )
            if japanese > 0:
                return DetectionResult(
                    language_code="ja",
                    confidence=0.80,
                    is_uncertain=False,
                    is_code_switched=True,
                    secondary_language="en",
                    method="japanese_romaji_lexicon",
                    raw_detected="ja",
                )

        # 3. Whisper STT Metadata Signal
        if whisper_lang and whisper_lang in LanguageRegistry.supported_codes():
            prob = whisper_prob if whisper_prob is not None else 0.70
            if prob >= 0.50:
                return DetectionResult(
                    language_code=whisper_lang,
                    confidence=prob,
                    is_uncertain=False,
                    is_code_switched=False,
                    secondary_language=None,
                    method="whisper_metadata",
                    raw_detected=whisper_lang,
                )

        # 4. Contextual Signal or Uncertain English Fallback
        is_uncertain = len(words) <= 2 and not any(w in ("yes", "no", "ok", "stop", "help") for w in words)
        final_lang = context_lang if (context_lang and not is_uncertain) else "en"

        return DetectionResult(
            language_code=final_lang,
            confidence=0.45 if is_uncertain else 0.60,
            is_uncertain=is_uncertain,
            is_code_switched=False,
            secondary_language=None,
            method="context_or_default_fallback",
            raw_detected=whisper_lang,
        )
