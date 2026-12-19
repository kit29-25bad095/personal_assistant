"""Configuration management for JARVIS.

Loads environment variables from `.env` using python-dotenv, validates settings,
and provides typed dataclasses for assistant subroutines.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urlparse

from jarvis.paths import AppPaths, VALID_ENVIRONMENTS, detect_environment, resolve_app_paths

try:
    from dotenv import load_dotenv

    _DOTENV_AVAILABLE = True
except ImportError:
    _DOTENV_AVAILABLE = False


def _load_env_file(env_path: Optional[Path] = None) -> None:
    """Load environment variables from production user config or local .env without overwriting OS env."""
    if _DOTENV_AVAILABLE:
        if env_path is not None:
            load_dotenv(dotenv_path=env_path, override=False)
            return

        env_mode = detect_environment()
        paths = resolve_app_paths(environment=env_mode)
        prod_env = paths.config_dir / ".env"
        cwd_env = Path.cwd() / ".env"
        if prod_env.exists():
            load_dotenv(dotenv_path=prod_env, override=False)
        elif cwd_env.exists():
            load_dotenv(dotenv_path=cwd_env, override=False)
        else:
            load_dotenv(override=False)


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


class ConfigValidationError(ValueError):
    """Raised when strict startup validation finds invalid production settings."""


@dataclass
class JarvisConfig:
    """Master configuration structure for JARVIS."""

    # Runtime Environment ('development', 'test', 'production')
    environment: str = field(
        default_factory=lambda: detect_environment()
    )
    data_dir: Optional[Path] = field(
        default_factory=lambda: Path(os.getenv("JARVIS_DATA_DIR")).expanduser().resolve()
        if os.getenv("JARVIS_DATA_DIR", "").strip()
        else None
    )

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
    db_path: Optional[Path] = field(
        default_factory=lambda: Path(os.getenv("JARVIS_DB_PATH"))
        if os.getenv("JARVIS_DB_PATH", "").strip()
        else None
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
    allow_unsafe_no_confirmation: bool = field(
        default_factory=lambda: os.getenv("JARVIS_ALLOW_UNSAFE_NO_CONFIRMATION", "false").lower()
        in ("1", "true", "yes", "on")
    )
    # Distributed Transport Settings (Phase T15 Gate 3 — disabled & loopback-only by default)
    distributed_transport_enabled: bool = field(
        default_factory=lambda: os.getenv("JARVIS_DISTRIBUTED_ENABLED", "false").lower()
        in ("1", "true", "yes", "on")
    )
    distributed_listen_host: str = field(
        default_factory=lambda: os.getenv("JARVIS_DISTRIBUTED_HOST", "127.0.0.1").strip()
    )
    distributed_listen_port: int = field(
        default_factory=lambda: int(os.getenv("JARVIS_DISTRIBUTED_PORT", "0"))
    )
    distributed_allow_lan: bool = field(
        default_factory=lambda: os.getenv("JARVIS_DISTRIBUTED_ALLOW_LAN", "false").lower()
        in ("1", "true", "yes", "on")
    )
    # Controlled Remote Worker Execution (Phase T15 Gate 6 — disabled by default)
    remote_execution_enabled: bool = field(
        default_factory=lambda: os.getenv("JARVIS_REMOTE_EXECUTION_ENABLED", "false").lower()
        in ("1", "true", "yes", "on")
    )
    remote_execution_allowed_workers_str: str = field(
        default_factory=lambda: os.getenv("JARVIS_REMOTE_ALLOWED_WORKERS", "")
    )
    remote_execution_enabled_capabilities_str: str = field(
        default_factory=lambda: os.getenv(
            "JARVIS_REMOTE_ENABLED_CAPABILITIES",
            "worker.get_status,worker.get_resource_snapshot",
        )
    )
    remote_execution_max_concurrent: int = field(
        default_factory=lambda: int(os.getenv("JARVIS_REMOTE_MAX_CONCURRENT", "2"))
    )
    remote_execution_max_queue_size: int = field(
        default_factory=lambda: int(os.getenv("JARVIS_REMOTE_MAX_QUEUE_SIZE", "8"))
    )
    remote_execution_default_timeout: float = field(
        default_factory=lambda: float(os.getenv("JARVIS_REMOTE_DEFAULT_TIMEOUT", "10.0"))
    )
    remote_execution_max_timeout: float = field(
        default_factory=lambda: float(os.getenv("JARVIS_REMOTE_MAX_TIMEOUT", "30.0"))
    )
    remote_execution_max_input_bytes: int = field(
        default_factory=lambda: int(os.getenv("JARVIS_REMOTE_MAX_INPUT_BYTES", "16384"))
    )
    remote_execution_max_output_bytes: int = field(
        default_factory=lambda: int(os.getenv("JARVIS_REMOTE_MAX_OUTPUT_BYTES", "32768"))
    )
    remote_execution_allowed_roots_str: str = field(
        default_factory=lambda: os.getenv("JARVIS_REMOTE_ALLOWED_ROOTS", "")
    )
    remote_execution_allowed_extensions_str: str = field(
        default_factory=lambda: os.getenv("JARVIS_REMOTE_ALLOWED_EXTENSIONS", ".txt,.md,.json,.log,.csv")
    )
    remote_execution_cancellation_grace: float = field(
        default_factory=lambda: float(os.getenv("JARVIS_REMOTE_CANCEL_GRACE", "2.0"))
    )
    remote_execution_history_retention: int = field(
        default_factory=lambda: int(os.getenv("JARVIS_REMOTE_HISTORY_RETENTION", "200"))
    )
    # Selective Distributed Synchronization (Phase T15 Gate 7 — disabled by default)
    distributed_sync_enabled: bool = field(
        default_factory=lambda: os.getenv("JARVIS_DISTRIBUTED_SYNC_ENABLED", "false").lower()
        in ("1", "true", "yes", "on")
    )
    distributed_sync_allowed_workers_str: str = field(
        default_factory=lambda: os.getenv("JARVIS_DISTRIBUTED_SYNC_WORKERS", "")
    )
    distributed_sync_allowed_categories_str: str = field(
        default_factory=lambda: os.getenv("JARVIS_DISTRIBUTED_SYNC_CATEGORIES", "")
    )
    distributed_sync_max_batch_size: int = field(
        default_factory=lambda: int(os.getenv("JARVIS_DISTRIBUTED_SYNC_MAX_BATCH", "20"))
    )
    distributed_sync_max_payload_bytes: int = field(
        default_factory=lambda: int(os.getenv("JARVIS_DISTRIBUTED_SYNC_MAX_PAYLOAD", "65536"))
    )
    distributed_sync_max_retries: int = field(
        default_factory=lambda: int(os.getenv("JARVIS_DISTRIBUTED_SYNC_MAX_RETRIES", "3"))
    )
    distributed_sync_backoff_base_seconds: float = field(
        default_factory=lambda: float(os.getenv("JARVIS_DISTRIBUTED_SYNC_BACKOFF", "0.25"))
    )
    # Distributed Scheduling & Coordination (Phase T15 Gate 8 — disabled by default)
    distributed_scheduling_enabled: bool = field(
        default_factory=lambda: os.getenv("JARVIS_DISTRIBUTED_SCHEDULING_ENABLED", "false").lower()
        in ("1", "true", "yes", "on")
    )
    distributed_scheduling_max_active: int = field(
        default_factory=lambda: int(os.getenv("JARVIS_DISTRIBUTED_SCHEDULING_MAX_ACTIVE", "64"))
    )
    distributed_scheduling_max_retries: int = field(
        default_factory=lambda: int(os.getenv("JARVIS_DISTRIBUTED_SCHEDULING_MAX_RETRIES", "2"))
    )
    distributed_scheduling_default_timeout: float = field(
        default_factory=lambda: float(os.getenv("JARVIS_DISTRIBUTED_SCHEDULING_TIMEOUT", "15.0"))
    )
    distributed_scheduling_require_online: bool = field(
        default_factory=lambda: os.getenv("JARVIS_DISTRIBUTED_SCHEDULING_REQUIRE_ONLINE", "true").lower()
        in ("1", "true", "yes", "on")
    )
    app_paths: AppPaths = field(init=False, repr=False)

    def __post_init__(self) -> None:
        """Resolve environment-separated paths safely and ensure required directories."""
        raw_env = (self.environment or "development").strip().lower()
        self.environment = raw_env if raw_env else "development"
        self.app_paths = resolve_app_paths(
            environment=self.environment,
            base_dir=self.data_dir,
            db_path=self.db_path,
        )
        self.db_path = self.app_paths.db_path
        self.data_dir = self.app_paths.base_dir
        self.app_paths.ensure_directories()

    def validate(self, *, strict: bool = False) -> List[str]:
        """Validate configuration safety, ranges, URLs, and production security defaults."""
        errors: List[str] = []

        if self.environment not in VALID_ENVIRONMENTS:
            errors.append(f"Invalid environment '{self.environment}'; expected one of {sorted(VALID_ENVIRONMENTS)}.")

        if self.llm_provider not in ("ollama", "openai", "groq", "mock"):
            errors.append(f"Unsupported llm_provider '{self.llm_provider}'.")

        if self.tts_engine not in ("local", "edge_tts", "mock"):
            errors.append(f"Unsupported tts_engine '{self.tts_engine}'.")

        if self.default_language not in SUPPORTED_LANGUAGES:
            errors.append(f"Unsupported default_language '{self.default_language}'.")

        if self.fallback_language not in SUPPORTED_LANGUAGES:
            errors.append(f"Unsupported fallback_language '{self.fallback_language}'.")

        if self.whisper_sample_rate < 8000 or self.whisper_sample_rate > 192000:
            errors.append(f"whisper_sample_rate ({self.whisper_sample_rate}) must be within 8000..192000.")

        if not (0.0 <= self.tts_volume <= 1.0):
            errors.append(f"tts_volume ({self.tts_volume}) must be between 0.0 and 1.0.")

        if self.tts_rate <= 0 or self.tts_rate > 600:
            errors.append(f"tts_rate ({self.tts_rate}) must be within 1..600.")

        if self.confirmation_timeout_seconds < 5:
            errors.append("confirmation_timeout_seconds must be >= 5 seconds.")

        if self.memory_temp_ttl_hours < 1:
            errors.append("memory_temp_ttl_hours must be >= 1.")

        if self.memory_episodic_archive_days < 1:
            errors.append("memory_episodic_archive_days must be >= 1.")

        if self.n8n_timeout_seconds <= 0:
            errors.append("n8n_timeout_seconds must be > 0.")

        for field_name, url_val in (
            ("ollama_base_url", self.ollama_base_url),
            ("openai_base_url", self.openai_base_url),
            ("n8n_base_url", self.n8n_base_url),
        ):
            parsed = urlparse(url_val)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                errors.append(f"Invalid URL for {field_name}: '{url_val}'.")

        if self.environment == "production" and not self.require_confirmation and not self.allow_unsafe_no_confirmation:
            errors.append(
                "Production security violation: require_confirmation cannot be disabled in production without explicit override."
            )

        if self.llm_provider == "openai" and not self.openai_api_key:
            errors.append("llm_provider='openai' selected without OPENAI_API_KEY configured.")

        if self.llm_provider == "groq" and not self.groq_api_key:
            errors.append("llm_provider='groq' selected without GROQ_API_KEY configured.")

        if self.distributed_listen_port < 0 or self.distributed_listen_port > 65535:
            errors.append("distributed_listen_port must be within 0..65535.")
        if self.distributed_transport_enabled:
            h = (self.distributed_listen_host or "").strip()
            if h in ("0.0.0.0", "::", ""):
                errors.append("distributed_listen_host cannot bind wildcard or empty address.")
            elif h not in ("127.0.0.1", "localhost", "::1") and not self.distributed_allow_lan:
                errors.append(
                    "Non-loopback distributed_listen_host requires explicit distributed_allow_lan=True."
                )

        if self.remote_execution_max_concurrent < 1 or self.remote_execution_max_concurrent > 8:
            errors.append("remote_execution_max_concurrent must be within 1..8.")
        if self.remote_execution_max_queue_size < 1 or self.remote_execution_max_queue_size > 64:
            errors.append("remote_execution_max_queue_size must be within 1..64.")
        if self.remote_execution_default_timeout <= 0 or self.remote_execution_default_timeout > self.remote_execution_max_timeout:
            errors.append("remote_execution_default_timeout must be > 0 and <= remote_execution_max_timeout.")
        if self.remote_execution_max_timeout <= 0 or self.remote_execution_max_timeout > 300.0:
            errors.append("remote_execution_max_timeout must be within (0, 300].")
        if self.remote_execution_max_input_bytes < 256 or self.remote_execution_max_input_bytes > 131_072:
            errors.append("remote_execution_max_input_bytes must be within 256..131072.")
        if self.remote_execution_max_output_bytes < 256 or self.remote_execution_max_output_bytes > 200_000:
            errors.append("remote_execution_max_output_bytes must be within 256..200000.")
        if self.remote_execution_cancellation_grace <= 0:
            errors.append("remote_execution_cancellation_grace must be > 0.")
        if self.remote_execution_history_retention < 10:
            errors.append("remote_execution_history_retention must be >= 10.")
        if self.distributed_sync_max_batch_size < 1 or self.distributed_sync_max_batch_size > 100:
            errors.append("distributed_sync_max_batch_size must be within 1..100.")
        if self.distributed_sync_max_payload_bytes < 512 or self.distributed_sync_max_payload_bytes > 200_000:
            errors.append("distributed_sync_max_payload_bytes must be within 512..200000.")
        if self.distributed_sync_max_retries < 0 or self.distributed_sync_max_retries > 10:
            errors.append("distributed_sync_max_retries must be within 0..10.")
        if self.distributed_sync_backoff_base_seconds <= 0:
            errors.append("distributed_sync_backoff_base_seconds must be > 0.")
        if self.distributed_scheduling_max_active < 1 or self.distributed_scheduling_max_active > 500:
            errors.append("distributed_scheduling_max_active must be within 1..500.")
        if self.distributed_scheduling_max_retries < 0 or self.distributed_scheduling_max_retries > 5:
            errors.append("distributed_scheduling_max_retries must be within 0..5.")
        if self.distributed_scheduling_default_timeout <= 0 or self.distributed_scheduling_default_timeout > 300.0:
            errors.append("distributed_scheduling_default_timeout must be within (0, 300].")

        if strict and errors:
            raise ConfigValidationError("; ".join(errors))
        return errors

    def to_redacted_dict(self) -> Dict[str, Any]:
        """Return configuration snapshot safe for diagnostics/logs without plaintext secrets."""
        return {
            "environment": self.environment,
            "name": self.name,
            "wake_word": self.wake_word,
            "default_language": self.default_language,
            "fallback_language": self.fallback_language,
            "llm_provider": self.llm_provider,
            "ollama_base_url": self.ollama_base_url,
            "ollama_model": self.ollama_model,
            "openai_api_key": "[REDACTED]" if self.openai_api_key else None,
            "openai_model": self.openai_model,
            "groq_api_key": "[REDACTED]" if self.groq_api_key else None,
            "groq_model": self.groq_model,
            "tts_engine": self.tts_engine,
            "whisper_model_size": self.whisper_model_size,
            "require_confirmation": self.require_confirmation,
            "confirmation_timeout_seconds": self.confirmation_timeout_seconds,
            "n8n_enabled": self.n8n_enabled,
            "n8n_webhook_secret": "[REDACTED]" if self.n8n_webhook_secret else None,
            "db_path": str(self.db_path),
            "data_dir": str(self.app_paths.base_dir),
            "logs_dir": str(self.app_paths.logs_dir),
            "backups_dir": str(self.app_paths.backups_dir),
            "distributed_transport_enabled": self.distributed_transport_enabled,
            "distributed_listen_host": self.distributed_listen_host,
            "remote_execution_enabled": self.remote_execution_enabled,
            "remote_execution_max_concurrent": self.remote_execution_max_concurrent,
            "remote_execution_max_queue_size": self.remote_execution_max_queue_size,
            "distributed_sync_enabled": self.distributed_sync_enabled,
            "distributed_scheduling_enabled": self.distributed_scheduling_enabled,
        }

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
