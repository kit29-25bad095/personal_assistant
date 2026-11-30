"""Base LLM Provider abstraction and standard data models."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class LLMResponse:
    """Standardized result returned by reasoning engines."""

    text: str
    provider_name: str
    model_name: str
    success: bool
    latency_seconds: float = 0.0
    error_message: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


class BaseLLMProvider(ABC):
    """Abstract interface for all local and cloud AI providers."""

    @abstractmethod
    def generate(
        self,
        prompt: str,
        system_prompt: str,
        history: List[Dict[str, str]],
        target_language: str = "en",
    ) -> LLMResponse:
        """Generate response text given prompt and conversation context."""
        pass

    @abstractmethod
    def is_available(self) -> bool:
        """Check if provider is online, configured, and reachable."""
        pass
