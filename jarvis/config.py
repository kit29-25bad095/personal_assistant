"""Configuration management for JARVIS.

Loads environment variables from `.env` using python-dotenv, validates settings,
and provides typed dataclasses for assistant subroutines.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set

try:
    from dotenv import load_dotenv

    _DOTENV_AVAILABLE = True
except ImportError:
    _DOTENV_AVAILABLE = False


def _load_env_file(env_path: Optional[Path] = None) -> None:
    """Load environment variables from .env if python-dotenv is available."""
    if _DOTENV_AVAILABLE:
        if env_path is None:
            # Look in current working directory or project root
            cwd = Path.cwd()
            candidate = cwd / ".env"
            if candidate.exists():
                load_dotenv(dotenv_path=candidate, override=False)
            else:
                load_dotenv(override=False)
        else:
            load_dotenv(dotenv_path=env_path, override=False)


# Auto-load on module import
_load_env_file()


# ISO-639-1 language code mapping and descriptive metadata
SUPPORTED_LANGUAGES: Dict[str, Dict[str, str]] = {
    "en": {"name": "English", "native": "English", "script": "Latin"},
    "ta": {"name": "Tamil", "native": "தமிழ்", "script": "Tamil"},
    "hi": {"name": "Hindi", "native": "हिन्दी", "script": "Devanagari"},
    "te": {"name": "Telugu", "native": "తెలుగు", "script": "Telugu"},
    "ml": {"name": "Malayalam", "native": "മലയാളം", "script": "Malayalam"},
    "kn": {"name": "Kannada", "native": "ಕನ್ನಡ", "script": "Kannada"},
    "de": {"name": "German", "native": "Deutsch", "script": "Latin"},
    "fr": {"name": "French", "native": "Français", "script": "Latin"},
    "es": {"name": "Spanish", "native": "Español", "script": "Latin"},
    "ja": {"name": "Japanese", "native": "日本語", "script": "Japanese"},
}

# Whitelist of safe executable binaries or known Windows applications
DEFAULT_ALLOWED_APPS: Dict[str, List[str]] = {
    "calc": ["calc.exe"],
    "calculator": ["calc.exe"],
    "notepad": ["notepad.exe"],
    "explorer": ["explorer.exe"],
    "files": ["explorer.exe"],
    "chrome": ["chrome.exe"],
    "msedge": ["msedge.exe"],
    "edge": ["msedge.exe"],
    "browser": ["msedge.exe", "chrome.exe"],
    "code": ["code.cmd", "code.exe"],
    "vscode": ["code.cmd", "code.exe"],
    "terminal": ["wt.exe", "powershell.exe"],
    "powershell": ["powershell.exe"],
    "cmd": ["cmd.exe"],
    "mspaint": ["mspaint.exe"],
    "paint": ["mspaint.exe"],
    "taskmgr": ["taskmgr.exe"],
    "spotify": ["spotify.exe"],
}


@dataclass
class JarvisConfig:
    """Master configuration structure for JARVIS."""

    # Identity
    name: str = field(
        default_factory=lambda: os.getenv("JARVIS_NAME", "Jarvis")
    )
    wake_word: str = field(
        default_factory=lambda: os.getenv("JARVIS_WAKE_WORD", "Hey Jarvis")
    )
    default_language: str = field(
        default_factory=lambda: os.getenv("JARVIS_DEFAULT_LANGUAGE", "en")
    )
    fallback_language: str = field(
        default_factory=lambda: os.getenv("JARVIS_FALLBACK_LANGUAGE", "en")
    )

    # LLM Settings
    llm_provider: str = field(
        default_factory=lambda: os.getenv("JARVIS_LLM_PROVIDER", "ollama").lower()
    )
    ollama_base_url: str = field(
        default_factory=lambda: os.getenv(
            "OLLAMA_BASE_URL", "http://localhost:11434"
        )
    )
    ollama_model: str = field(
        default_factory=lambda: os.getenv("OLLAMA_MODEL", "llama3.2:latest")
    )
    openai_api_key: Optional[str] = field(
        default_factory=lambda: os.getenv("OPENAI_API_KEY") or None
    )
    openai_base_url: str = field(
        default_factory=lambda: os.getenv(
            "OPENAI_BASE_URL", "https://api.openai.com/v1"
        )
    )
    openai_model: str = field(
        default_factory=lambda: os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    )
    groq_api_key: Optional[str] = field(
        default_factory=lambda: os.getenv("GROQ_API_KEY") or None
    )
    groq_model: str = field(
        default_factory=lambda: os.getenv(
            "GROQ_MODEL", "llama-3.3-70b-versatile"
        )
    )

    # Speech Recognition (Faster-Whisper)
    whisper_model_size: str = field(
        default_factory=lambda: os.getenv("WHISPER_MODEL_SIZE", "base")
    )
    whisper_device: str = field(
        default_factory=lambda: os.getenv("WHISPER_DEVICE", "cpu")
    )
    whisper_compute_type: str = field(
        default_factory=lambda: os.getenv("WHISPER_COMPUTE_TYPE", "int8")
    )
    whisper_sample_rate: int = field(
        default_factory=lambda: int(os.getenv("WHISPER_SAMPLE_RATE", "16000"))
    )

    # Text-to-Speech (TTS)
    tts_engine: str = field(
        default_factory=lambda: os.getenv("JARVIS_TTS_ENGINE", "local").lower()
    )
    tts_rate: int = field(
        default_factory=lambda: int(os.getenv("JARVIS_TTS_RATE", "185"))
    )
    tts_volume: float = field(
        default_factory=lambda: float(os.getenv("JARVIS_TTS_VOLUME", "1.0"))
    )

    # Memory & Database
    db_path: Path = field(
        default_factory=lambda: Path(
            os.getenv("JARVIS_DB_PATH", "data/jarvis.db")
        )
    )
    memory_semantic_enabled: bool = field(
        default_factory=lambda: os.getenv("JARVIS_MEMORY_SEMANTIC_ENABLED", "true").lower()
        in ("1", "true", "yes", "on")
    )
    ollama_embedding_model: Optional[str] = field(
        default_factory=lambda: os.getenv("JARVIS_EMBEDDING_MODEL") or None
    )
    memory_temp_ttl_hours: int = field(
        default_factory=lambda: int(os.getenv("JARVIS_MEMORY_TEMP_TTL_HOURS", "24"))
    )
    memory_episodic_archive_days: int = field(
        default_factory=lambda: int(os.getenv("JARVIS_MEMORY_EPISODIC_ARCHIVE_DAYS", "90"))
    )
    memory_max_context_chars: int = field(
        default_factory=lambda: int(os.getenv("JARVIS_MEMORY_MAX_CONTEXT_CHARS", "2400"))
    )
    memory_max_context_items: int = field(
        default_factory=lambda: int(os.getenv("JARVIS_MEMORY_MAX_CONTEXT_ITEMS", "6"))
    )

    # Safety & Confirmation Safeguards
    require_confirmation: bool = field(
        default_factory=lambda: os.getenv(
            "JARVIS_REQUIRE_CONFIRMATION", "true"
        ).lower()
        in ("1", "true", "yes", "on")
    )
    confirmation_timeout_seconds: int = field(
        default_factory=lambda: int(
            os.getenv("JARVIS_CONFIRMATION_TIMEOUT_SECONDS", "60")
        )
    )
    allowed_apps_str: str = field(
        default_factory=lambda: os.getenv(
            "JARVIS_ALLOWED_APPS",
            "calc,calculator,notepad,explorer,chrome,msedge,code,powershell,cmd,spotify,taskmgr,mspaint",
        )
    )

    # Local n8n Automation & Reminders
    n8n_enabled: bool = field(
        default_factory=lambda: os.getenv("N8N_ENABLED", "false").lower()
        in ("1", "true", "yes", "on")
    )
    n8n_base_url: str = field(
        default_factory=lambda: os.getenv("N8N_BASE_URL", "http://localhost:5678").rstrip("/")
    )
    n8n_webhook_secret: Optional[str] = field(
        default_factory=lambda: os.getenv("N8N_WEBHOOK_SECRET") or None
    )
    n8n_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("N8N_TIMEOUT_SECONDS", "3.0"))
    )
    integrations_approved_dirs_str: str = field(
        default_factory=lambda: os.getenv("JARVIS_APPROVED_INTEGRATION_DIRS", "")
    )

    def __post_init__(self) -> None:
        """Resolve paths and ensure valid constraints."""
        # Ensure database directory parent exists
        if not self.db_path.is_absolute():
            self.db_path = Path.cwd() / self.db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def allowed_app_names(self) -> Set[str]:
        """Return the set of lowercased allowed application identifiers."""
        parts = [
            app.strip().lower()
            for app in self.allowed_apps_str.split(",")
            if app.strip()
        ]
        return set(parts)

    def is_cloud_llm_configured(self) -> bool:
        """Check if any cloud provider credentials are configured."""
        if self.llm_provider == "openai" and self.openai_api_key:
            return True
        if self.llm_provider == "groq" and self.groq_api_key:
            return True
        return False


def get_default_config() -> JarvisConfig:
    """Instantiate and return the default JarvisConfig."""
    return JarvisConfig()
