"""Centralized Language Registry for JARVIS.

Manages capabilities, display names, locale tags, speech recognition,
and TTS voice mapping for all 10 supported languages.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Dict, List, Optional

logger = logging.getLogger("jarvis.languages.registry")


@dataclass
class LanguageInfo:
    """Metadata and capability record for a supported language."""

    code: str                     # ISO-639-1 code (e.g. 'ta', 'en')
    display_name: str             # English name (e.g. 'Tamil')
    native_name: str              # Native script name (e.g. 'தமிழ்')
    locale: str                   # Locale identifier (e.g. 'ta-IN')
    script: str                   # Script name ('Tamil', 'Latin', 'Devanagari', etc.)
    stt_supported: bool = True    # Supported by Whisper STT
    preferred_local_model: str = "base"
    cloud_fallback_model: str = "whisper-large-v3"
    edge_tts_voice: str = ""      # Cloud neural voice ID
    local_voice_keywords: List[str] = field(default_factory=list)
    local_tts_available: bool = False
    cloud_tts_available: bool = True


class LanguageRegistry:
    """Master registry of all 10 target languages."""

    _REGISTRY: Dict[str, LanguageInfo] = {
        "en": LanguageInfo(
            code="en",
            display_name="English",
            native_name="English",
            locale="en-US",
            script="Latin",
            edge_tts_voice="en-US-ChristopherNeural",
            local_voice_keywords=["english", "david", "zira", "mark"],
        ),
        "ta": LanguageInfo(
            code="ta",
            display_name="Tamil",
            native_name="தமிழ்",
            locale="ta-IN",
            script="Tamil",
            edge_tts_voice="ta-IN-ValluvarNeural",
            local_voice_keywords=["tamil", "valluvar"],
        ),
        "hi": LanguageInfo(
            code="hi",
            display_name="Hindi",
            native_name="हिन्दी",
            locale="hi-IN",
            script="Devanagari",
            edge_tts_voice="hi-IN-MadhurNeural",
            local_voice_keywords=["hindi", "kalpana", "hemant"],
        ),
        "te": LanguageInfo(
            code="te",
            display_name="Telugu",
            native_name="తెలుగు",
            locale="te-IN",
            script="Telugu",
            edge_tts_voice="te-IN-MohanNeural",
            local_voice_keywords=["telugu"],
        ),
        "ml": LanguageInfo(
            code="ml",
            display_name="Malayalam",
            native_name="മലയാളം",
            locale="ml-IN",
            script="Malayalam",
            edge_tts_voice="ml-IN-MidhunNeural",
            local_voice_keywords=["malayalam"],
        ),
        "kn": LanguageInfo(
            code="kn",
            display_name="Kannada",
            native_name="ಕನ್ನಡ",
            locale="kn-IN",
            script="Kannada",
            edge_tts_voice="kn-IN-GaganNeural",
            local_voice_keywords=["kannada"],
        ),
        "de": LanguageInfo(
            code="de",
            display_name="German",
            native_name="Deutsch",
            locale="de-DE",
            script="Latin",
            edge_tts_voice="de-DE-ConradNeural",
            local_voice_keywords=["german", "deutsch", "hedda", "stefan"],
        ),
        "fr": LanguageInfo(
            code="fr",
            display_name="French",
            native_name="Français",
            locale="fr-FR",
            script="Latin",
            edge_tts_voice="fr-FR-HenriNeural",
            local_voice_keywords=["french", "francais", "paul", "julie"],
        ),
        "es": LanguageInfo(
            code="es",
            display_name="Spanish",
            native_name="Español",
            locale="es-ES",
            script="Latin",
            edge_tts_voice="es-ES-AlvaroNeural",
            local_voice_keywords=["spanish", "espanol", "helena", "alvaro"],
        ),
        "ja": LanguageInfo(
            code="ja",
            display_name="Japanese",
            native_name="日本語",
            locale="ja-JP",
            script="Japanese",
            edge_tts_voice="ja-JP-KeitaNeural",
            local_voice_keywords=["japanese", "haruka", "ichiro"],
        ),
    }

    @classmethod
    def get(cls, code: str) -> Optional[LanguageInfo]:
        """Fetch language metadata by code."""
        return cls._REGISTRY.get(code.lower().strip())

    @classmethod
    def get_or_fallback(cls, code: str, fallback: str = "en") -> LanguageInfo:
        """Fetch language metadata or return fallback."""
        return cls._REGISTRY.get(code.lower().strip()) or cls._REGISTRY[fallback]

    @classmethod
    def list_all(cls) -> List[LanguageInfo]:
        """Return all supported languages."""
        return list(cls._REGISTRY.values())

    @classmethod
    def supported_codes(cls) -> List[str]:
        """Return list of supported ISO codes."""
        return list(cls._REGISTRY.keys())

    @classmethod
    def probe_local_tts_capabilities(cls) -> None:
        """Scan installed local Windows SAPI / pyttsx3 voices and mark availability."""
        try:
            import pyttsx3
            engine = pyttsx3.init()
            installed_voices = engine.getProperty("voices") or []
            installed_names = [v.name.lower() for v in installed_voices]

            for code, lang in cls._REGISTRY.items():
                match = any(
                    any(kw in voice_name for kw in lang.local_voice_keywords)
                    for voice_name in installed_names
                )
                lang.local_tts_available = match
        except Exception as exc:
            logger.debug(f"Local TTS capability probe error: {exc}")
