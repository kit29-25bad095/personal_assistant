"""J.A.R.V.I.S. Multilingual Personal AI Desktop Assistant.

Advanced hybrid local/cloud AI assistant with Faster-Whisper multilingual STT,
PySide6 futuristic Arc Reactor HUD, SQLite persistent memory, and safe Windows automation.
"""

from jarvis.config import JarvisConfig, get_default_config
from jarvis.core.assistant import JarvisAssistant, AssistantResult
from jarvis.languages.registry import LanguageRegistry, LanguageInfo

__version__ = "1.0.0"
__all__ = [
    "JarvisConfig",
    "get_default_config",
    "JarvisAssistant",
    "AssistantResult",
    "LanguageRegistry",
    "LanguageInfo",
]
